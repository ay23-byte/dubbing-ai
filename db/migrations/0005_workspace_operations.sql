-- =====================================================================================
-- 0005 — Transactional operations (workspaces, membership, invites, account deletion)
-- =====================================================================================
-- Multi-row invariants belong in one transaction, not in three round-trips from the API. Each
-- function below is SECURITY DEFINER with a pinned `search_path`, re-checks the caller's permission
-- itself (a function is not a licence to skip authorization), and writes its own audit row.
--
-- Callers: the API via `rpc()` with the **service role**, passing the caller's user id explicitly
-- where the function cannot see a JWT (service_role has no auth.uid()). Every function therefore
-- takes `p_actor uuid` and rejects it when it does not match an existing active profile.
-- =====================================================================================

-- ---------------------------------------------------------------- audit helper
create or replace function app.write_audit(
    p_actor uuid,
    p_workspace uuid,
    p_action text,
    p_target_type text default null,
    p_target_id text default null,
    p_outcome text default 'success',
    p_metadata jsonb default '{}'::jsonb,
    p_request_id text default null
)
returns void
language sql
security definer
set search_path = public, pg_temp
as $$
    insert into public.audit_logs
        (workspace_id, actor_id, action, target_type, target_id, outcome, metadata, request_id)
    values
        (p_workspace, p_actor, p_action, p_target_type, p_target_id, p_outcome, coalesce(p_metadata, '{}'::jsonb), p_request_id);
$$;

create or replace function app.require_active_profile(p_actor uuid)
returns uuid
language plpgsql
stable
security definer
set search_path = public, pg_temp
as $$
declare
    v_status text;
begin
    select status into v_status from public.profiles where id = p_actor;
    if v_status is null then
        raise exception 'unknown actor' using errcode = '42501';
    end if;
    if v_status <> 'active' then
        raise exception 'actor account is not active' using errcode = '42501';
    end if;
    return p_actor;
end;
$$;

-- ---------------------------------------------------------------- workspaces
create or replace function app.create_workspace(
    p_actor uuid,
    p_name text,
    p_slug text,
    p_request_id text default null
)
returns public.workspaces
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
    v_workspace public.workspaces;
begin
    perform app.require_active_profile(p_actor);

    insert into public.workspaces (name, slug, owner_id)
    values (p_name, p_slug, p_actor)
    returning * into v_workspace;

    insert into public.workspace_members (workspace_id, profile_id, role)
    values (v_workspace.id, p_actor, 'owner');

    -- A new workspace starts with a small, explicit grant so the ledger explains the balance.
    insert into public.credit_ledger (workspace_id, delta_minutes, reason, note, created_by)
    values (v_workspace.id, 15, 'signup_grant', 'workspace creation grant', p_actor);

    perform app.write_audit(p_actor, v_workspace.id, 'workspace.created', 'workspace', v_workspace.id::text,
                            'success', jsonb_build_object('name', p_name), p_request_id);

    return v_workspace;
end;
$$;

create or replace function app.rename_workspace(
    p_actor uuid,
    p_workspace uuid,
    p_name text,
    p_request_id text default null
)
returns public.workspaces
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
    v_workspace public.workspaces;
begin
    perform app.require_active_profile(p_actor);

    if not app.has_workspace_role_for(p_actor, p_workspace, array['owner', 'admin']::workspace_role[]) then
        perform app.write_audit(p_actor, p_workspace, 'workspace.rename', 'workspace', p_workspace::text, 'denied', '{}'::jsonb, p_request_id);
        raise exception 'insufficient role' using errcode = '42501';
    end if;

    update public.workspaces
       set name = p_name
     where id = p_workspace and deleted_at is null
    returning * into v_workspace;

    if v_workspace.id is null then
        raise exception 'workspace not found' using errcode = 'P0002';
    end if;

    perform app.write_audit(p_actor, p_workspace, 'workspace.renamed', 'workspace', p_workspace::text, 'success',
                            jsonb_build_object('name', p_name), p_request_id);
    return v_workspace;
end;
$$;

/** Role check for an explicit actor (the service role has no auth.uid()). */
create or replace function app.has_workspace_role_for(
    p_actor uuid,
    p_workspace uuid,
    allowed workspace_role[]
)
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
         where m.workspace_id = p_workspace
           and m.profile_id = p_actor
           and m.role = any (allowed)
           and w.deleted_at is null
    );
$$;

create or replace function app.list_workspaces(p_actor uuid)
returns table (
    id uuid,
    name text,
    slug text,
    role workspace_role,
    created_at timestamptz,
    credit_balance numeric
)
language sql
stable
security definer
set search_path = public, pg_temp
as $$
    select w.id, w.name, w.slug, m.role, w.created_at, app.workspace_credit_balance(w.id)
      from public.workspace_members m
      join public.workspaces w on w.id = m.workspace_id
     where m.profile_id = p_actor and w.deleted_at is null
     order by w.created_at;
$$;

-- ---------------------------------------------------------------- membership
create or replace function app.change_member_role(
    p_actor uuid,
    p_workspace uuid,
    p_profile uuid,
    p_role workspace_role,
    p_request_id text default null
)
returns public.workspace_members
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
    v_member public.workspace_members;
begin
    perform app.require_active_profile(p_actor);

    if not app.has_workspace_role_for(p_actor, p_workspace, array['owner', 'admin']::workspace_role[]) then
        perform app.write_audit(p_actor, p_workspace, 'member.role_change', 'profile', p_profile::text, 'denied', '{}'::jsonb, p_request_id);
        raise exception 'insufficient role' using errcode = '42501';
    end if;

    -- Ownership transfer is a separate, deliberate operation: it must never be an accident of a
    -- role edit, and `owner` must stay unique (enforced by workspace_members_single_owner).
    if p_role = 'owner' then
        raise exception 'ownership must be transferred explicitly, not assigned by role change' using errcode = '42501';
    end if;

    update public.workspace_members
       set role = p_role
     where workspace_id = p_workspace and profile_id = p_profile and role <> 'owner'
    returning * into v_member;

    if v_member.profile_id is null then
        raise exception 'member not found' using errcode = 'P0002';
    end if;

    perform app.write_audit(p_actor, p_workspace, 'member.role_changed', 'profile', p_profile::text, 'success',
                            jsonb_build_object('role', p_role), p_request_id);
    return v_member;
end;
$$;

create or replace function app.remove_member(
    p_actor uuid,
    p_workspace uuid,
    p_profile uuid,
    p_request_id text default null
)
returns boolean
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
    v_role workspace_role;
begin
    perform app.require_active_profile(p_actor);

    select role into v_role
      from public.workspace_members
     where workspace_id = p_workspace and profile_id = p_profile;

    if v_role is null then
        raise exception 'member not found' using errcode = 'P0002';
    end if;
    if v_role = 'owner' then
        raise exception 'the owner cannot be removed; transfer ownership or delete the workspace' using errcode = '42501';
    end if;
    -- An admin may remove others; anyone may remove themselves (leaving a workspace).
    if p_actor <> p_profile
       and not app.has_workspace_role_for(p_actor, p_workspace, array['owner', 'admin']::workspace_role[]) then
        raise exception 'insufficient role' using errcode = '42501';
    end if;

    delete from public.workspace_members where workspace_id = p_workspace and profile_id = p_profile;

    perform app.write_audit(p_actor, p_workspace, 'member.removed', 'profile', p_profile::text, 'success', '{}'::jsonb, p_request_id);
    return true;
end;
$$;

-- ---------------------------------------------------------------- invitations
create or replace function app.create_invite(
    p_actor uuid,
    p_workspace uuid,
    p_email text,
    p_role workspace_role,
    p_token_hash text,
    p_expires_at timestamptz,
    p_request_id text default null
)
returns public.workspace_invites
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
    v_invite public.workspace_invites;
begin
    perform app.require_active_profile(p_actor);

    if not app.has_workspace_role_for(p_actor, p_workspace, array['owner', 'admin']::workspace_role[]) then
        perform app.write_audit(p_actor, p_workspace, 'invite.created', 'invite', null, 'denied',
                                jsonb_build_object('email', lower(p_email)), p_request_id);
        raise exception 'insufficient role' using errcode = '42501';
    end if;
    if p_role = 'owner' then
        raise exception 'an invite cannot grant ownership' using errcode = '22023';
    end if;
    if p_expires_at <= now() then
        raise exception 'invite expiry must be in the future' using errcode = '22023';
    end if;

    -- Inviting an existing member is a no-op the caller should know about.
    if exists (
        select 1 from public.workspace_members m
          join public.profiles p on p.id = m.profile_id
         where m.workspace_id = p_workspace and lower(p.email) = lower(p_email)
    ) then
        raise exception 'that address is already a member' using errcode = '23505';
    end if;

    insert into public.workspace_invites (workspace_id, email, role, token_hash, expires_at, created_by)
    values (p_workspace, lower(p_email), p_role, p_token_hash, p_expires_at, p_actor)
    returning * into v_invite;

    perform app.write_audit(p_actor, p_workspace, 'invite.created', 'invite', v_invite.id::text, 'success',
                            jsonb_build_object('email', v_invite.email, 'role', p_role), p_request_id);
    return v_invite;
end;
$$;

/**
 * Accept an invite. The caller identity comes from the token (the API passes the authenticated
 * profile), and the invite must match that profile's e-mail, be unexpired, unrevoked and unused.
 * Returns the workspace id.
 */
create or replace function app.accept_invite(
    p_actor uuid,
    p_token_hash text,
    p_request_id text default null
)
returns uuid
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
    v_invite public.workspace_invites;
    v_email text;
begin
    perform app.require_active_profile(p_actor);

    select email into v_email from public.profiles where id = p_actor;

    select * into v_invite
      from public.workspace_invites
     where token_hash = p_token_hash
     for update;

    if v_invite.id is null then
        raise exception 'invite not found' using errcode = 'P0002';
    end if;
    if v_invite.accepted_at is not null then
        raise exception 'invite already used' using errcode = '22023';
    end if;
    if v_invite.revoked_at is not null then
        raise exception 'invite revoked' using errcode = '22023';
    end if;
    if v_invite.expires_at <= now() then
        raise exception 'invite expired' using errcode = '22023';
    end if;
    if lower(v_invite.email) <> lower(coalesce(v_email, '')) then
        perform app.write_audit(p_actor, v_invite.workspace_id, 'invite.accepted', 'invite', v_invite.id::text,
                                'denied', jsonb_build_object('reason', 'email_mismatch'), p_request_id);
        raise exception 'invite was issued to a different address' using errcode = '42501';
    end if;

    insert into public.workspace_members (workspace_id, profile_id, role, invited_by)
    values (v_invite.workspace_id, p_actor, v_invite.role, v_invite.created_by)
    on conflict (workspace_id, profile_id) do update set role = excluded.role;

    update public.workspace_invites
       set accepted_at = now(), accepted_by = p_actor
     where id = v_invite.id;

    perform app.write_audit(p_actor, v_invite.workspace_id, 'invite.accepted', 'invite', v_invite.id::text,
                            'success', jsonb_build_object('role', v_invite.role), p_request_id);
    return v_invite.workspace_id;
end;
$$;

create or replace function app.revoke_invite(
    p_actor uuid,
    p_workspace uuid,
    p_invite uuid,
    p_request_id text default null
)
returns boolean
language plpgsql
security definer
set search_path = public, pg_temp
as $$
begin
    perform app.require_active_profile(p_actor);

    if not app.has_workspace_role_for(p_actor, p_workspace, array['owner', 'admin']::workspace_role[]) then
        raise exception 'insufficient role' using errcode = '42501';
    end if;

    update public.workspace_invites
       set revoked_at = now()
     where id = p_invite and workspace_id = p_workspace and accepted_at is null and revoked_at is null;

    if not found then
        raise exception 'invite not found or already finalised' using errcode = 'P0002';
    end if;

    perform app.write_audit(p_actor, p_workspace, 'invite.revoked', 'invite', p_invite::text, 'success', '{}'::jsonb, p_request_id);
    return true;
end;
$$;

-- ---------------------------------------------------------------- account deletion
/**
 * Deletion workflow:
 *   1. the profile is marked `deletion_requested` (sessions are rejected immediately afterwards);
 *   2. memberships in other people's workspaces are revoked;
 *   3. workspaces the caller solely owns are soft-deleted (recoverable within the retention window);
 *   4. media rows are flagged for purge by the worker's retention job;
 *   5. an audit row records the request with counts.
 *
 * Physical deletion is deliberately asynchronous: a hard delete inside an HTTP request cannot remove
 * objects from storage, and pretending otherwise would leave orphans behind. `deleted_at` on the
 * profile is set by the retention job once storage is empty.
 */
create or replace function app.request_account_deletion(
    p_actor uuid,
    p_request_id text default null
)
returns table (workspaces_deleted integer, memberships_removed integer, media_flagged integer)
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
    v_deleted integer := 0;
    v_removed integer := 0;
    v_media integer := 0;
begin
    perform app.require_active_profile(p_actor);

    update public.profiles
       set status = 'deletion_requested', deletion_requested_at = now()
     where id = p_actor;

    -- Workspaces where the caller is the owner.
    with owned as (
        select w.id
          from public.workspaces w
         where w.owner_id = p_actor and w.deleted_at is null
    ), flagged as (
        update public.media_assets ma
           set deleted_at = now()
          from public.projects p
         where p.workspace_id in (select id from owned)
           and ma.project_id = p.id
           and ma.deleted_at is null
        returning ma.id
    ), soft_deleted as (
        update public.workspaces w
           set deleted_at = now()
          from owned o
         where w.id = o.id
        returning w.id
    )
    select (select count(*) from soft_deleted), (select count(*) from flagged) into v_deleted, v_media;

    -- Memberships elsewhere (never the owner row of a live workspace).
    with removed as (
        delete from public.workspace_members m
         where m.profile_id = p_actor and m.role <> 'owner'
        returning m.workspace_id
    )
    select count(*) into v_removed from removed;

    perform app.write_audit(p_actor, null, 'account.deletion_requested', 'profile', p_actor::text, 'success',
                            jsonb_build_object(
                                'workspaces_deleted', v_deleted,
                                'memberships_removed', v_removed,
                                'media_flagged', v_media
                            ), p_request_id);

    return query select v_deleted, v_removed, v_media;
end;
$$;

-- ---------------------------------------------------------------- grants
grant execute on function app.write_audit(uuid, uuid, text, text, text, text, jsonb, text) to authenticated;
grant execute on function app.create_workspace(uuid, text, text, text) to authenticated;
grant execute on function app.rename_workspace(uuid, uuid, text, text) to authenticated;
grant execute on function app.has_workspace_role_for(uuid, uuid, workspace_role[]) to authenticated;
grant execute on function app.list_workspaces(uuid) to authenticated;
grant execute on function app.change_member_role(uuid, uuid, uuid, workspace_role, text) to authenticated;
grant execute on function app.remove_member(uuid, uuid, uuid, text) to authenticated;
grant execute on function app.create_invite(uuid, uuid, text, workspace_role, text, timestamptz, text) to authenticated;
grant execute on function app.accept_invite(uuid, text, text) to authenticated;
grant execute on function app.revoke_invite(uuid, uuid, uuid, text) to authenticated;
grant execute on function app.request_account_deletion(uuid, text) to authenticated;
