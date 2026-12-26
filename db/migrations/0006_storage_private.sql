-- =====================================================================================
-- 0006 — Private media buckets and storage policies
-- =====================================================================================
-- Two buckets, both **private** (`public = false`): `media` for source audio and generated audio,
-- `artefacts` for subtitles, exports and consent recordings. Nothing is served anonymously; the API
-- issues short-lived signed URLs (default 5 minutes) after checking the caller's role on the
-- workspace that owns the object.
--
-- Object keys are `<workspace_id>/<project_id>/<kind>/<uuid>.<ext>`, and the storage policies below
-- parse the first path segment back into a workspace id. That single convention is what makes a
-- bucket safe to share between tenants: a key that does not begin with a uuid is unreachable by
-- clients, and a key that begins with someone else's workspace id fails the membership check.
--
-- On Supabase, `storage.buckets` / `storage.objects` exist. On a bare server the migrations create
-- the same two tables so the policies install and are testable (see tests/db/).
-- =====================================================================================

do $storage$
begin
    if not exists (select 1 from pg_namespace where nspname = 'storage') then
        create schema storage;

        create table storage.buckets (
            id                 text primary key,
            name               text not null,
            owner              uuid,
            public             boolean not null default false,
            file_size_limit    bigint,
            allowed_mime_types text[],
            created_at         timestamptz not null default now()
        );

        create table storage.objects (
            id         uuid primary key default gen_random_uuid(),
            bucket_id  text not null references storage.buckets (id),
            name       text not null,
            owner      uuid,
            metadata   jsonb,
            created_at timestamptz not null default now(),
            updated_at timestamptz not null default now(),
            unique (bucket_id, name)
        );

        grant usage on schema storage to authenticated, anon;
        grant select, insert, update, delete on storage.objects to authenticated;
        grant select on storage.buckets to authenticated;
    end if;
end
$storage$;

-- ---------------------------------------------------------------- buckets
-- 2 GiB per object, and only the media types the pipeline actually accepts. A bucket limit is
-- cheaper than trusting `Content-Type` from the client.
insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values
    ('media', 'media', false, 2147483648,
     array['audio/wav', 'audio/x-wav', 'audio/mpeg', 'audio/mp4', 'audio/flac', 'audio/ogg',
           'video/mp4', 'video/quicktime', 'video/webm']),
    ('artefacts', 'artefacts', false, 2147483648,
     array['application/json', 'text/plain', 'text/vtt', 'application/x-subrip',
           'application/zip', 'audio/wav', 'audio/mpeg', 'video/mp4'])
on conflict (id) do update
    set public = false,
        file_size_limit = excluded.file_size_limit,
        allowed_mime_types = excluded.allowed_mime_types;

-- Never leave a public bucket behind if an earlier iteration created one.
update storage.buckets set public = false where id in ('media', 'artefacts') and public;

-- ---------------------------------------------------------------- key parsing
/**
 * Workspace id for an object key, or null when the key does not follow the convention. Returning
 * null makes every policy below deny, so a malformed key can never be "public by accident".
 */
create or replace function app.object_workspace(object_name text)
returns uuid
language plpgsql
immutable
as $$
declare
    v_first text;
begin
    if object_name is null then
        return null;
    end if;
    v_first := split_part(object_name, '/', 1);
    if v_first ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' then
        return v_first::uuid;
    end if;
    return null;
end;
$$;

create or replace function app.can_read_object(object_name text)
returns boolean
language sql
stable
security definer
set search_path = public, pg_temp
as $$
    select coalesce(app.is_workspace_member(app.object_workspace(object_name)), false);
$$;

create or replace function app.can_write_object(object_name text)
returns boolean
language sql
stable
security definer
set search_path = public, pg_temp
as $$
    select coalesce(
        app.has_workspace_role(app.object_workspace(object_name),
                               array['owner', 'admin', 'editor']::workspace_role[]),
        false);
$$;

grant execute on function app.object_workspace(text), app.can_read_object(text), app.can_write_object(text)
    to authenticated;

-- ---------------------------------------------------------------- object policies
alter table storage.objects enable row level security;
alter table storage.buckets enable row level security;

drop policy if exists storage_objects_read_member on storage.objects;
create policy storage_objects_read_member on storage.objects
    for select to authenticated
    using (bucket_id in ('media', 'artefacts') and app.can_read_object(name));

drop policy if exists storage_objects_insert_editor on storage.objects;
create policy storage_objects_insert_editor on storage.objects
    for insert to authenticated
    with check (bucket_id in ('media', 'artefacts') and app.can_write_object(name));

drop policy if exists storage_objects_update_editor on storage.objects;
create policy storage_objects_update_editor on storage.objects
    for update to authenticated
    using (bucket_id in ('media', 'artefacts') and app.can_write_object(name))
    with check (bucket_id in ('media', 'artefacts') and app.can_write_object(name));

drop policy if exists storage_objects_delete_editor on storage.objects;
create policy storage_objects_delete_editor on storage.objects
    for delete to authenticated
    using (bucket_id in ('media', 'artefacts') and app.can_write_object(name));

-- Buckets are metadata: members may list them, but only the service role writes bucket settings.
drop policy if exists storage_buckets_read on storage.buckets;
create policy storage_buckets_read on storage.buckets
    for select to authenticated
    using (id in ('media', 'artefacts'));

comment on table storage.buckets is 'Private media/artefact buckets; no anonymous read policy exists.';
