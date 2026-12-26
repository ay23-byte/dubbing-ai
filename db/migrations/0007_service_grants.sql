-- =====================================================================================
-- 0007 — Privilege consolidation for the server role and a health view
-- =====================================================================================
-- The API talks to Postgres with `service_role` (Supabase) or the `app_service` login (bare server).
-- It bypasses RLS by design, because it applies tenancy in code and needs cross-tenant reads for
-- worker coordination — but it must not be able to *administer* the database. What it gets is:
--   * schema usage and DML on the tables it serves,
--   * EXECUTE on the reviewed operation functions,
--   * nothing on auth.* and no DDL.
--
-- `service_role` exists on Supabase; on a bare server `app_service` is created with LOGIN so a real
-- connection can be made. Both are handled defensively so this file is idempotent.
-- =====================================================================================

do $roles$
begin
    if not exists (select 1 from pg_roles where rolname = 'app_service') then
        create role app_service nologin;
    end if;
    if exists (select 1 from pg_roles where rolname = 'service_role') then
        execute 'grant authenticated to service_role';
    end if;
end
$roles$;

do $grants$
declare
    server_role text;
begin
    foreach server_role in array array['app_service', 'service_role']
    loop
        if exists (select 1 from pg_roles where rolname = server_role) then
            execute format('grant usage on schema public, app, storage to %I', server_role);
            execute format('grant select, insert, update, delete on all tables in schema public to %I', server_role);
            execute format('grant usage, select on all sequences in schema public to %I', server_role);

            -- Operation functions: the API's only way to touch multi-row invariants.
            execute format($f$grant execute on function
                app.create_workspace(uuid, text, text, text),
                app.rename_workspace(uuid, uuid, text, text),
                app.has_workspace_role_for(uuid, uuid, workspace_role[]),
                app.list_workspaces(uuid),
                app.change_member_role(uuid, uuid, uuid, workspace_role, text),
                app.remove_member(uuid, uuid, uuid, text),
                app.create_invite(uuid, uuid, text, workspace_role, text, timestamptz, text),
                app.accept_invite(uuid, text, text),
                app.revoke_invite(uuid, uuid, uuid, text),
                app.request_account_deletion(uuid, text),
                app.write_audit(uuid, uuid, text, text, text, text, jsonb, text),
                app.consume_rate_limit(text, integer, integer),
                app.workspace_credit_balance(uuid),
                app.require_active_profile(uuid)
                to %I$f$, server_role);
        end if;
    end loop;
end
$grants$;

-- Fairness: the server must not be able to rewrite history (audit_logs, credit_ledger) — the
-- append-only triggers already enforce that, so revoke the privilege as well for defence in depth.
do $revoke$
declare
    server_role text;
begin
    foreach server_role in array array['app_service', 'service_role']
    loop
        if exists (select 1 from pg_roles where rolname = server_role) then
            execute format('revoke update, delete on public.audit_logs, public.credit_ledger from %I', server_role);
        end if;
    end loop;
end
$revoke$;

-- ---------------------------------------------------------------- health view
/**
 * One row per check the readiness probe needs, evaluated as a plain SELECT so the API does not need
 * superuser to answer "is the schema installed and current?".
 */
create or replace view public.schema_health as
select
    (select count(*) from information_schema.tables
      where table_schema = 'public' and table_name in (
        'profiles', 'workspaces', 'workspace_members', 'workspace_invites', 'projects', 'media_assets',
        'dubbing_jobs', 'job_attempts', 'job_events', 'transcript_segments', 'translation_segments',
        'speakers', 'voices', 'voice_consents', 'audio_segments', 'subtitles', 'exports',
        'subscriptions', 'credit_ledger', 'usage_events', 'processed_webhooks', 'audit_logs'
      ))                                     as core_tables,
    (select count(*) from pg_policies
      where schemaname in ('public', 'storage'))  as rls_policies,
    (select count(*) from pg_class c
       join pg_namespace n on n.oid = c.relnamespace
      where n.nspname in ('public', 'storage') and c.relkind = 'r' and c.relrowsecurity) as rls_tables,
    (select count(*) from storage.buckets where id in ('media', 'artefacts') and public = false) as private_buckets;

comment on view public.schema_health is 'Readiness evidence: schema installed, RLS enabled, buckets private.';

grant select on public.schema_health to authenticated;
