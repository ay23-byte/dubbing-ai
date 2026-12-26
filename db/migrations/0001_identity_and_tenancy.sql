-- =====================================================================================
-- 0001 — Identity, tenancy and audit
-- =====================================================================================
-- Model
--   auth.users (Supabase) ──1:1── profiles
--   workspaces ──< workspace_members >── profiles        (role: owner|admin|editor|viewer)
--   workspaces ──< workspace_invites                     (hashed, expiring, single-use)
--   audit_logs                                           (append-only, per tenant)
--   rate_limit_counters                                  (atomic fixed-window counters)
--
-- Tenancy rule enforced here and everywhere downstream: a row is visible only to members of its
-- workspace, and writes additionally require a role that may perform them. Policies call
-- SECURITY DEFINER helpers so a policy never recurses through workspace_members' own policy.
--
-- The API uses the service role (bypasses RLS) but *always* filters by workspace and checks the
-- caller's role in code too. RLS is therefore defence in depth for any direct/anon/storage access,
-- not the only barrier.
-- =====================================================================================

-- gen_random_uuid() is core since PostgreSQL 13; pgcrypto is installed when available because
-- Supabase enables it by default and operators expect it, but its absence must not block install.
do $ext$
begin
    begin
        create extension if not exists pgcrypto;
    exception when others then
        raise notice 'pgcrypto unavailable; using built-in gen_random_uuid()';
    end;
end
$ext$;

-- Roles are referenced by name in policies so that Supabase's `authenticated` / `anon` roles are
-- used directly. They exist in Supabase; on a bare Postgres they are created for parity.
do $$
begin
    if not exists (select 1 from pg_roles where rolname = 'authenticated') then
        create role authenticated nologin;
    end if;
    if not exists (select 1 from pg_roles where rolname = 'anon') then
        create role anon nologin;
    end if;
end
$$;

-- ---------------------------------------------------------------- Supabase compatibility
-- On Supabase the `auth` schema, `auth.users` and `auth.uid()` already exist and this block is a
-- no-op. On a bare PostgreSQL server (CI, `npm run db:reset`, PGlite) the migrations create a
-- minimal, faithful stand-in so the whole schema installs from an empty database and tenant
-- isolation can be tested without a vendor account. The stub keeps the same shape the trigger and
-- the policies depend on: a uuid id, an email, and `raw_user_meta_data`.
do $bootstrap$
begin
    if not exists (select 1 from pg_namespace where nspname = 'auth') then
        create schema auth;

        create table auth.users (
            id                 uuid primary key default gen_random_uuid(),
            email              text,
            raw_user_meta_data jsonb not null default '{}'::jsonb,
            created_at         timestamptz not null default now()
        );

        -- Mirrors Supabase's auth.uid(): the caller's id, taken from the verified JWT claim that
        -- the connection has already been given. Empty/unset claim -> null -> no rows.
        create function auth.uid()
        returns uuid
        language sql
        stable
        as $fn$
            select nullif(current_setting('request.jwt.claim.sub', true), '')::uuid;
        $fn$;

        -- No table grants for client roles, matching Supabase: only the trigger (SECURITY DEFINER)
        -- and the auth service touch this table.
        grant usage on schema auth to authenticated, anon;
    end if;
end
$bootstrap$;

do $$
begin
    if not exists (select 1 from pg_type where typname = 'workspace_role') then
        create type workspace_role as enum ('owner', 'admin', 'editor', 'viewer');
    end if;
end
$$;

-- ---------------------------------------------------------------- helper schema
create schema if not exists app;


-- ---------------------------------------------------------------- profiles
create table if not exists profiles (
    id                   uuid primary key references auth.users (id) on delete cascade,
    email                text not null,
    display_name         text,
    avatar_url           text,
    locale               text not null default 'en',
    status               text not null default 'active'
                         check (status in ('active', 'deletion_requested', 'deleted')),
    deletion_requested_at timestamptz,
    deleted_at           timestamptz,
    created_at           timestamptz not null default now(),
    updated_at           timestamptz not null default now(),
    constraint profiles_display_name_length check (display_name is null or char_length(display_name) <= 80)
);

create unique index if not exists profiles_email_key on profiles (lower(email));

-- One profile per authenticated user, created by the platform when the user signs up. Kept as a
-- trigger so a direct sign-up (password, OAuth, magic link) can never leave a user without a profile.
create or replace function app.handle_new_user()
returns trigger
language plpgsql
security definer
set search_path = public, pg_temp
as $$
begin
    insert into public.profiles (id, email, display_name)
    values (
        new.id,
        coalesce(new.email, ''),
        coalesce(new.raw_user_meta_data ->> 'full_name', split_part(coalesce(new.email, ''), '@', 1))
    )
    on conflict (id) do update set email = excluded.email;
    return new;
end;
$$;

drop trigger if exists on_auth_user_created on auth.users;
create trigger on_auth_user_created
    after insert on auth.users
    for each row execute function app.handle_new_user();

-- ---------------------------------------------------------------- workspaces
create table if not exists workspaces (
    id          uuid primary key default gen_random_uuid(),
    name        text not null check (char_length(name) between 1 and 120),
    slug        text not null unique check (slug ~ '^[a-z0-9]([a-z0-9-]{1,60}[a-z0-9])$'),
    owner_id    uuid not null references profiles (id) on delete restrict,
    created_at  timestamptz not null default now(),
    updated_at  timestamptz not null default now(),
    deleted_at  timestamptz
);

create index if not exists workspaces_owner_idx on workspaces (owner_id) where deleted_at is null;

create table if not exists workspace_members (
    workspace_id uuid not null references workspaces (id) on delete cascade,
    profile_id   uuid not null references profiles (id) on delete cascade,
    role         workspace_role not null default 'editor',
    invited_by   uuid references profiles (id) on delete set null,
    created_at   timestamptz not null default now(),
    primary key (workspace_id, profile_id)
);

create index if not exists workspace_members_profile_idx on workspace_members (profile_id);
create index if not exists workspace_members_role_idx on workspace_members (workspace_id, role);

-- A workspace always has exactly one owner, and it is the workspaces.owner_id (single source of
-- truth). Guard the invariant with a partial unique index rather than trusting application code.
create unique index if not exists workspace_members_single_owner
    on workspace_members (workspace_id) where role = 'owner';

create table if not exists workspace_invites (
    id           uuid primary key default gen_random_uuid(),
    workspace_id uuid not null references workspaces (id) on delete cascade,
    email        text not null,
    role         workspace_role not null check (role <> 'owner'),
    token_hash   text not null unique,
    expires_at   timestamptz not null,
    accepted_at  timestamptz,
    accepted_by  uuid references profiles (id) on delete set null,
    revoked_at   timestamptz,
    created_by   uuid not null references profiles (id) on delete cascade,
    created_at   timestamptz not null default now(),
    constraint workspace_invites_expiry check (expires_at > created_at)
);

create unique index if not exists workspace_invites_pending_key
    on workspace_invites (workspace_id, lower(email)) where accepted_at is null and revoked_at is null;
create index if not exists workspace_invites_email_idx on workspace_invites (lower(email));

-- ---------------------------------------------------------------- helper functions
-- SECURITY DEFINER so policy evaluation never re-enters the policy on workspace_members.

create or replace function app.current_profile_id()
returns uuid
language sql
stable
security definer
set search_path = public, pg_temp
as $$
    select id from public.profiles where id = auth.uid() and status = 'active';
$$;

create or replace function app.role_in_workspace(target uuid)
returns workspace_role
language sql
stable
security definer
set search_path = public, pg_temp
as $$
    select m.role
      from public.workspace_members m
     where m.workspace_id = target
       and m.profile_id = auth.uid();
$$;

create or replace function app.is_workspace_member(target uuid)
returns boolean
language sql
stable
security definer
set search_path = public, pg_temp
as $$
    select exists (
        select 1
          from public.workspace_members m
          join public.workspaces w on w.id = m.workspace_id
         where m.workspace_id = target
           and m.profile_id = auth.uid()
           and w.deleted_at is null
    );
$$;

/** Role gate used by every write policy. `owner` implies `admin` implies `editor` implies `viewer`. */
create or replace function app.has_workspace_role(target uuid, allowed workspace_role[])
returns boolean
language sql
stable
security definer
set search_path = public, pg_temp
as $$
    select coalesce(app.role_in_workspace(target) = any (allowed), false);
$$;

/** Workspaces the caller belongs to. Used by list endpoints and by storage policies. */
create or replace function app.member_workspaces()
returns setof uuid
language sql
stable
security definer
set search_path = public, pg_temp
as $$
    select m.workspace_id
      from public.workspace_members m
      join public.workspaces w on w.id = m.workspace_id
     where m.profile_id = auth.uid() and w.deleted_at is null;
$$;

grant usage on schema app to authenticated, anon;
grant execute on function app.current_profile_id(), app.role_in_workspace(uuid), app.is_workspace_member(uuid),
    app.has_workspace_role(uuid, workspace_role[]), app.member_workspaces() to authenticated, anon;

-- ---------------------------------------------------------------- audit log
create table if not exists audit_logs (
    id           bigserial primary key,
    workspace_id uuid references workspaces (id) on delete set null,
    actor_id     uuid references profiles (id) on delete set null,
    action       text not null check (char_length(action) between 3 and 80),
    target_type  text,
    target_id    text,
    outcome      text not null default 'success' check (outcome in ('success', 'failure', 'denied')),
    metadata     jsonb not null default '{}'::jsonb,
    request_id   text,
    ip           inet,
    created_at   timestamptz not null default now()
);

create index if not exists audit_logs_workspace_idx on audit_logs (workspace_id, created_at desc);
create index if not exists audit_logs_actor_idx on audit_logs (actor_id, created_at desc);
create index if not exists audit_logs_action_idx on audit_logs (action, created_at desc);

-- Append-only: no UPDATE/DELETE policy exists for any role. Deletion happens only via workspace
-- cascade (retention) or a privileged operator, both of which bypass RLS by design.
create or replace function app.audit_logs_immutable()
returns trigger
language plpgsql
as $$
begin
    raise exception 'audit_logs is append-only' using errcode = '42501';
end;
$$;

drop trigger if exists audit_logs_no_update on audit_logs;
create trigger audit_logs_no_update
    before update or delete on audit_logs
    for each row execute function app.audit_logs_immutable();

-- ---------------------------------------------------------------- rate limiting
-- Fixed-window counters. The atomic upsert is what makes concurrent requests safe: the UPDATE ...
-- RETURNING count is the single source of truth for "have we exceeded the window yet".
create table if not exists rate_limit_counters (
    bucket       text not null,
    window_start timestamptz not null,
    count        integer not null default 0 check (count >= 0),
    primary key (bucket, window_start)
);
create index if not exists rate_limit_counters_window_idx on rate_limit_counters (window_start);

create or replace function app.consume_rate_limit(
    p_bucket text,
    p_window_seconds integer,
    p_limit integer
)
returns table (allowed boolean, remaining integer, reset_at timestamptz)
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
    v_window timestamptz;
    v_count integer;
begin
    if p_limit <= 0 or p_window_seconds <= 0 then
        raise exception 'invalid rate limit parameters' using errcode = '22023';
    end if;

    -- Align to the start of the current window so all callers share one counter row.
    v_window := to_timestamp(floor(extract(epoch from clock_timestamp()) / p_window_seconds) * p_window_seconds);

    insert into public.rate_limit_counters (bucket, window_start, count)
    values (p_bucket, v_window, 1)
    on conflict (bucket, window_start)
    do update set count = public.rate_limit_counters.count + 1
    returning count into v_count;

    return query
        select v_count <= p_limit,
               greatest(p_limit - v_count, 0),
               v_window + make_interval(secs => p_window_seconds);
end;
$$;

grant execute on function app.consume_rate_limit(text, integer, integer) to authenticated, anon;

-- ---------------------------------------------------------------- RLS: profiles
alter table profiles enable row level security;

drop policy if exists profiles_select_self on profiles;
create policy profiles_select_self on profiles
    for select to authenticated
    using (id = auth.uid());

drop policy if exists profiles_update_self on profiles;
create policy profiles_update_self on profiles
    for update to authenticated
    using (id = auth.uid())
    with check (id = auth.uid());

-- ---------------------------------------------------------------- RLS: workspaces
alter table workspaces enable row level security;

drop policy if exists workspaces_select_member on workspaces;
create policy workspaces_select_member on workspaces
    for select to authenticated
    using (app.is_workspace_member(id));

drop policy if exists workspaces_insert_self_owned on workspaces;
create policy workspaces_insert_self_owned on workspaces
    for insert to authenticated
    with check (owner_id = auth.uid());

drop policy if exists workspaces_update_admin on workspaces;
create policy workspaces_update_admin on workspaces
    for update to authenticated
    using (app.has_workspace_role(id, array['owner', 'admin']::workspace_role[]))
    with check (app.has_workspace_role(id, array['owner', 'admin']::workspace_role[]));

drop policy if exists workspaces_delete_owner on workspaces;
create policy workspaces_delete_owner on workspaces
    for delete to authenticated
    using (app.has_workspace_role(id, array['owner']::workspace_role[]));

-- ---------------------------------------------------------------- RLS: workspace_members
alter table workspace_members enable row level security;

drop policy if exists workspace_members_select_member on workspace_members;
create policy workspace_members_select_member on workspace_members
    for select to authenticated
    using (app.is_workspace_member(workspace_id) or profile_id = auth.uid());

-- A member may add themselves (accepting an invite path) or an admin may add anyone.
drop policy if exists workspace_members_insert on workspace_members;
create policy workspace_members_insert on workspace_members
    for insert to authenticated
    with check (
        app.has_workspace_role(workspace_id, array['owner', 'admin']::workspace_role[])
        or profile_id = auth.uid()
    );

-- Role changes require admin+, but nobody may promote anyone to owner (ownership transfer is a
-- deliberate function, not an UPDATE).
drop policy if exists workspace_members_update_admin on workspace_members;
create policy workspace_members_update_admin on workspace_members
    for update to authenticated
    using (app.has_workspace_role(workspace_id, array['owner', 'admin']::workspace_role[]))
    with check (
        app.has_workspace_role(workspace_id, array['owner', 'admin']::workspace_role[])
        and role <> 'owner'
    );

drop policy if exists workspace_members_delete_admin on workspace_members;
create policy workspace_members_delete_admin on workspace_members
    for delete to authenticated
    using (
        app.has_workspace_role(workspace_id, array['owner', 'admin']::workspace_role[])
        or profile_id = auth.uid()
    );

create or replace function app.keep_workspace_owner()
returns trigger
language plpgsql
as $$
begin
    if tg_op = 'DELETE' and old.role = 'owner' then
        raise exception 'the workspace owner membership cannot be removed directly' using errcode = '42501';
    end if;
    return coalesce(new, old);
end;
$$;

drop trigger if exists workspace_members_protect_owner on workspace_members;
create trigger workspace_members_protect_owner
    before delete on workspace_members
    for each row execute function app.keep_workspace_owner();

-- ---------------------------------------------------------------- RLS: workspace_invites
alter table workspace_invites enable row level security;

-- Invites are never readable by the invited email through RLS: acceptance goes through
-- app.accept_workspace_invite() with the token, so an address alone can never enumerate invites.
drop policy if exists workspace_invites_select_admin on workspace_invites;
create policy workspace_invites_select_admin on workspace_invites
    for select to authenticated
    using (app.has_workspace_role(workspace_id, array['owner', 'admin']::workspace_role[]));

drop policy if exists workspace_invites_insert_admin on workspace_invites;
create policy workspace_invites_insert_admin on workspace_invites
    for insert to authenticated
    with check (app.has_workspace_role(workspace_id, array['owner', 'admin']::workspace_role[]));

drop policy if exists workspace_invites_update_admin on workspace_invites;
create policy workspace_invites_update_admin on workspace_invites
    for update to authenticated
    using (app.has_workspace_role(workspace_id, array['owner', 'admin']::workspace_role[]))
    with check (app.has_workspace_role(workspace_id, array['owner', 'admin']::workspace_role[]));

-- ---------------------------------------------------------------- RLS: audit_logs
alter table audit_logs enable row level security;

-- Visible to admins/owners of the workspace; a user can read their own actions (account activity).
drop policy if exists audit_logs_select on audit_logs;
create policy audit_logs_select on audit_logs
    for select to authenticated
    using (
        actor_id = app.current_profile_id()
        or (workspace_id is not null and app.has_workspace_role(workspace_id, array['owner', 'admin']::workspace_role[]))
    );

-- Appends must be attributable to the caller; a client cannot forge another tenant's log entry.
drop policy if exists audit_logs_insert_self on audit_logs;
create policy audit_logs_insert_self on audit_logs
    for insert to authenticated
    with check (
        actor_id = app.current_profile_id()
        and (workspace_id is null or app.is_workspace_member(workspace_id))
    );

-- ---------------------------------------------------------------- RLS: rate_limit_counters
alter table rate_limit_counters enable row level security;
-- No policies: only the SECURITY DEFINER function touches these rows.

-- ---------------------------------------------------------------- grants
grant select, update on profiles to authenticated;
grant select, insert, update, delete on workspaces, workspace_members, workspace_invites to authenticated;
grant select, insert on audit_logs to authenticated;
grant usage, select on all sequences in schema public to authenticated;
