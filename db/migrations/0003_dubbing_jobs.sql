-- =====================================================================================
-- 0003 — Dubbing jobs, attempts and the job audit trail
-- =====================================================================================
-- The queue is a table, so a worker crash never loses work and two workers never take the same job.
-- Correctness rests on three database features:
--   * `FOR UPDATE SKIP LOCKED` — the claim is atomic and contention-free;
--   * a lease (`leased_until`) — a job whose worker died becomes claimable again;
--   * `attempts` + `job_attempts` — retries are bounded and every attempt is recorded.
--
-- `correlation_id` mirrors the API request id so one support ticket maps to exactly one log chain
-- across the API and the worker (OPS-002).
--
-- Scope note: these tables are engine-owned. RLS is enabled with **no** policies, so anon and
-- authenticated roles see nothing; only the service role (API) and the worker's DSN can touch them.
-- =====================================================================================

create table if not exists dubbing_jobs (
    id             uuid primary key default gen_random_uuid(),
    workspace_id   uuid not null references workspaces (id) on delete cascade,
    project_id     bigint not null references projects (id) on delete cascade,
    created_by     uuid references profiles (id) on delete set null,
    kind           text not null default 'dub' check (kind in ('dub', 'redub', 'preview')),
    status         text not null default 'queued'
                   check (status in ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
    stage          text,
    progress       integer not null default 0 check (progress between 0 and 100),
    attempts       integer not null default 0 check (attempts >= 0),
    max_attempts   integer not null default 3 check (max_attempts between 1 and 10),
    correlation_id text not null,
    payload        jsonb not null default '{}'::jsonb,
    worker_id      text,
    leased_until   timestamptz,
    error_code     text,
    error_message  text,
    created_at     timestamptz not null default now(),
    updated_at     timestamptz not null default now(),
    finished_at    timestamptz
);

-- The claim query filters on status + lease and orders by created_at; this index serves it exactly.
create index if not exists dubbing_jobs_claim_idx on dubbing_jobs (status, created_at) where status = 'queued';
create index if not exists dubbing_jobs_workspace_idx on dubbing_jobs (workspace_id, created_at desc);
create index if not exists dubbing_jobs_project_idx on dubbing_jobs (project_id);
create index if not exists dubbing_jobs_correlation_idx on dubbing_jobs (correlation_id);

create table if not exists job_attempts (
    id            bigserial primary key,
    job_id        uuid not null references dubbing_jobs (id) on delete cascade,
    attempt       integer not null check (attempt >= 1),
    worker_id     text not null,
    started_at    timestamptz not null default now(),
    finished_at   timestamptz,
    outcome       text check (outcome in ('succeeded', 'failed', 'abandoned')),
    error_code    text,
    error_message text,
    unique (job_id, attempt)
);

create index if not exists job_attempts_job_idx on job_attempts (job_id, attempt desc);

create table if not exists job_events (
    id             bigserial primary key,
    job_id         uuid not null references dubbing_jobs (id) on delete cascade,
    correlation_id text not null,
    stage          text not null,
    level          text not null default 'info' check (level in ('debug', 'info', 'warn', 'error')),
    message        text not null,
    data           jsonb not null default '{}'::jsonb,
    created_at     timestamptz not null default now()
);

create index if not exists job_events_job_idx on job_events (job_id, created_at);

alter table dubbing_jobs enable row level security;
alter table job_attempts enable row level security;
alter table job_events enable row level security;

-- Intentionally no policies: engine tables are invisible to client roles. Reads for the UI go
-- through the API, which reports status/stage/progress only for projects in the caller's workspace.

comment on table dubbing_jobs is 'Durable dubbing queue; service-role only (see docs/ARCHITECTURE.md).';
comment on table job_attempts is 'One row per worker attempt, so retries are auditable (DAT-004).';
comment on table job_events is 'Append-only job timeline used by the pipeline UI (UI-002).';

-- Keep `updated_at` honest without trusting every writer.
create or replace function app.touch_job_updated_at()
returns trigger
language plpgsql
as $$
begin
    new.updated_at := now();
    if new.status in ('succeeded', 'failed', 'cancelled') then
        new.finished_at := coalesce(new.finished_at, now());
        new.leased_until := null;
    end if;
    return new;
end;
$$;

drop trigger if exists dubbing_jobs_touch_updated_at on dubbing_jobs;
create trigger dubbing_jobs_touch_updated_at
    before update on dubbing_jobs
    for each row execute function app.touch_job_updated_at();
