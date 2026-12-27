-- =====================================================================================
-- 0012 — Durable pipeline orchestration
-- =====================================================================================
-- Phase 08 turns the six-step "everything in one transaction of work" job from 0003 into a
-- resumable, checkpointed, cancellable pipeline with worker pools, heartbeats, backoff and a
-- dead-letter shelf.
--
-- Design notes that the schema enforces rather than documents:
--
--   * **One job per (workspace, idempotency key).** A retried HTTP request, a double-clicked button or
--     a replayed webhook cannot create a second job, because the unique index refuses it.
--   * **Every stage is a row.** `job_stages` is the checkpoint: a restarted worker reads it and resumes
--     from the first stage that is not `succeeded`, instead of re-running (and re-charging) the stages
--     that already finished.
--   * **A heartbeat is a promise.** `leased_until` says when the job becomes claimable again if the
--     worker dies; `heartbeat_at` says when the worker last proved it was alive. The reaper only
--     reclaims jobs whose lease expired *and* whose heartbeat is stale, so a busy worker is not robbed
--     mid-render.
--   * **Pausing is not cancelling.** `paused` keeps the checkpoints and the lease release; `cancelled`
--     keeps neither and must refund (the refund itself is idempotent through
--     `credit_ledger_job_once` from 0004).
--   * **Dead-letter is a state, not a log line.** A job that exhausted `max_attempts` moves to
--     `dead_letter` and leaves a row in `dead_letters` with the stage, the code and the last error, so
--     an operator can redrive it later without guessing what it was doing.
-- =====================================================================================

-- ---------------------------------------------------------------- dubbing_jobs: new states
alter table dubbing_jobs drop constraint if exists dubbing_jobs_status_check;
alter table dubbing_jobs
    add constraint dubbing_jobs_status_check
    check (status in ('queued', 'running', 'paused', 'succeeded', 'failed', 'cancelled', 'dead_letter'));

-- ---------------------------------------------------------------- dubbing_jobs: scheduling metadata
--: Client-supplied key that makes `POST /jobs` idempotent. Unique per workspace, nullable for legacy rows.
alter table dubbing_jobs add column if not exists idempotency_key text;
--: Which worker pool may run this job: `any` (default), `cpu`, or `gpu` (rendering, lip-sync, local models).
alter table dubbing_jobs add column if not exists pool text not null default 'any';
alter table dubbing_jobs drop constraint if exists dubbing_jobs_pool_check;
alter table dubbing_jobs
    add constraint dubbing_jobs_pool_check check (pool in ('any', 'cpu', 'gpu'));
--: Capabilities a worker must advertise to claim the job, e.g. `{ffmpeg, asr, tts}`.
alter table dubbing_jobs add column if not exists required_capabilities text[] not null default '{}';
--: Higher runs first among jobs that are otherwise equal (0 = normal).
alter table dubbing_jobs add column if not exists priority integer not null default 0;
--: Exponential backoff lands here; a claim is only allowed once this instant has passed.
alter table dubbing_jobs add column if not exists next_attempt_at timestamptz not null default now();
--: Last time the holding worker proved it was alive (see `worker_registry`).
alter table dubbing_jobs add column if not exists heartbeat_at timestamptz;
alter table dubbing_jobs add column if not exists cancel_requested_at timestamptz;
alter table dubbing_jobs add column if not exists pause_requested_at timestamptz;
alter table dubbing_jobs add column if not exists paused_at timestamptz;
alter table dubbing_jobs add column if not exists dead_letter_at timestamptz;
alter table dubbing_jobs add column if not exists stage_started_at timestamptz;
--: Machine-readable summary of the finished run: per-stage durations, CPU seconds, provider calls.
alter table dubbing_jobs add column if not exists metrics jsonb;

--: One job per idempotency key per workspace. This is what stops a duplicate request from duplicating work
--: *and* the charge that goes with it.
create unique index if not exists dubbing_jobs_idempotency_once
    on dubbing_jobs (workspace_id, idempotency_key)
    where idempotency_key is not null;

--: The claim query orders by priority then age; this index serves it and the `next_attempt_at` filter.
drop index if exists dubbing_jobs_claim_idx;
create index if not exists dubbing_jobs_claim_idx
    on dubbing_jobs (priority desc, next_attempt_at, created_at)
    where status = 'queued';
create index if not exists dubbing_jobs_running_idx
    on dubbing_jobs (leased_until)
    where status = 'running';
create index if not exists dubbing_jobs_workspace_status_idx on dubbing_jobs (workspace_id, status);

comment on column dubbing_jobs.pool is 'any | cpu | gpu — a worker only claims pools it advertises.';
comment on column dubbing_jobs.idempotency_key is 'Client key; unique per workspace, so a retried request cannot create a second job.';
comment on column dubbing_jobs.next_attempt_at is 'Earliest claim time; set by exponential backoff after a failure.';
comment on column dubbing_jobs.metrics is 'Per-stage durations, CPU seconds, provider calls and bytes written for the finished run.';

-- ---------------------------------------------------------------- job_stages: the checkpoint
create table if not exists job_stages (
    id             bigserial primary key,
    job_id         uuid not null references dubbing_jobs (id) on delete cascade,
    --: One of the twelve pipeline stages (`orchestrator/stages.py: STAGE_ORDER`) or `finalise`.
    stage          text not null,
    position       integer not null,
    status         text not null default 'pending'
                   check (status in ('pending', 'running', 'succeeded', 'failed', 'skipped', 'cancelled', 'unavailable')),
    attempt        integer not null default 0 check (attempt >= 0),
    progress       integer not null default 0 check (progress between 0 and 100),
    --: Outputs a resumed run needs instead of re-running the stage: object keys, digests, timings.
    output         jsonb,
    metrics        jsonb,
    error_code     text,
    error_message  text,
    started_at     timestamptz,
    finished_at    timestamptz,
    updated_at     timestamptz not null default now(),
    unique (job_id, stage)
);

create index if not exists job_stages_job_idx on job_stages (job_id, position);

--: A stage that claims success must say when it started and when it finished, or it is not a checkpoint.
alter table job_stages drop constraint if exists job_stages_success_needs_times;
alter table job_stages
    add constraint job_stages_success_needs_times
    check (status <> 'succeeded' or (started_at is not null and finished_at is not null and output is not null));

alter table job_stages drop constraint if exists job_stages_failure_needs_code;
alter table job_stages
    add constraint job_stages_failure_needs_code
    check (status not in ('failed', 'unavailable') or error_code is not null);

comment on table job_stages is 'One row per stage per job: the checkpoint a restarted worker resumes from.';

-- ---------------------------------------------------------------- worker_registry: heartbeats
create table if not exists worker_registry (
    worker_id      text primary key,
    pool           text not null default 'cpu' check (pool in ('cpu', 'gpu', 'any')),
    hostname       text not null default '',
    pid            integer,
    version        text,
    capabilities   text[] not null default '{}',
    concurrency    integer not null default 1 check (concurrency between 1 and 64),
    status         text not null default 'running' check (status in ('running', 'draining', 'dead')),
    started_at     timestamptz not null default now(),
    heartbeat_at   timestamptz not null default now(),
    stopped_at     timestamptz,
    jobs_completed integer not null default 0,
    jobs_failed    integer not null default 0,
    cpu_seconds    double precision not null default 0,
    last_error     text
);

create index if not exists worker_registry_heartbeat_idx on worker_registry (heartbeat_at desc);

comment on table worker_registry is 'Every running worker, its pool, capabilities and last heartbeat; a stale heartbeat makes its leases reclaimable.';

-- ---------------------------------------------------------------- dead_letters
create table if not exists dead_letters (
    id            bigserial primary key,
    job_id        uuid not null unique references dubbing_jobs (id) on delete cascade,
    stage         text not null,
    attempts      integer not null,
    error_code    text not null,
    error_message text,
    payload       jsonb,
    --: Set when an operator redrives the job; the row is kept as history.
    redriven_at   timestamptz,
    created_at    timestamptz not null default now()
);

create index if not exists dead_letters_created_idx on dead_letters (created_at desc);

comment on table dead_letters is 'Jobs that exhausted max_attempts, with the stage and code that killed them; redrive keeps the row.';

-- ---------------------------------------------------------------- RLS: engine-owned, service role only
alter table job_stages enable row level security;
alter table worker_registry enable row level security;
alter table dead_letters enable row level security;

-- ---------------------------------------------------------------- grants
do $grants$
declare
    server_role text;
begin
    foreach server_role in array array['app_service', 'service_role']
    loop
        if exists (select 1 from pg_roles where rolname = server_role) then
            execute format(
                'grant select, insert, update, delete on public.job_stages, public.worker_registry, public.dead_letters to %I',
                server_role
            );
            execute format('grant usage, select on all sequences in schema public to %I', server_role);
        end if;
    end loop;
end
$grants$;

-- ---------------------------------------------------------------- health view refresh
create or replace view public.schema_health as
select
    (select count(*) from information_schema.tables
      where table_schema = 'public' and table_name in (
        'profiles', 'workspaces', 'workspace_members', 'workspace_invites', 'projects', 'media_assets',
        'dubbing_jobs', 'job_attempts', 'job_events', 'transcript_segments', 'translation_segments',
        'speakers', 'voices', 'voice_consents', 'audio_segments', 'subtitles', 'exports',
        'subscriptions', 'credit_ledger', 'usage_events', 'processed_webhooks', 'audit_logs',
        'transcription_runs', 'transcript_edits', 'upload_sessions',
        'translation_runs', 'translation_edits', 'glossaries',
        'voice_runs', 'pronunciation_entries', 'synthesis_cache_entries',
        'job_stages', 'worker_registry', 'dead_letters'
      ))                                     as core_tables,
    (select count(*) from pg_policies
      where schemaname in ('public', 'storage'))  as rls_policies,
    (select count(*) from pg_class c
       join pg_namespace n on n.oid = c.relnamespace
      where n.nspname in ('public', 'storage') and c.relkind = 'r' and c.relrowsecurity) as rls_tables,
    (select count(*) from storage.buckets where id in ('media', 'artefacts') and public = false) as private_buckets;

grant select on public.schema_health to authenticated;
