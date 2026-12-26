-- Durable job queue and its audit trail.
--
-- Scope note: this migration creates ONLY the queue machinery, because that is what the API and the
-- Python worker need to talk to each other. The application tables (languages, voices, plans,
-- projects, subtitles, wallets, purchases) already exist in the deployed Supabase project and must be
-- captured in a follow-up migration *from the live schema* rather than guessed here (ledger DAT-001).
--
-- Conventions:
--   * `correlation_id` mirrors the API's request id so one support ticket maps to one log chain;
--   * `attempts` + `leased_until` implement the crash-safe claim protocol (see worker/queue.py);
--   * no client role may read or write these tables — RLS is enabled and no policy grants access,
--     so only the service role (API + worker) can touch them.

create extension if not exists pgcrypto;

create table if not exists jobs (
    id             uuid primary key default gen_random_uuid(),
    project_id     bigint not null,
    owner_email    text not null,
    kind           text not null default 'dub' check (kind in ('dub', 'redub', 'preview')),
    status         text not null default 'queued'
                   check (status in ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
    stage          text,
    progress       integer not null default 0 check (progress between 0 and 100),
    attempts       integer not null default 0 check (attempts >= 0),
    correlation_id text not null,
    payload        jsonb not null default '{}'::jsonb,
    worker_id      text,
    leased_until   timestamptz,
    error_code     text,
    error_message  text,
    created_at     timestamptz not null default now(),
    updated_at     timestamptz not null default now()
);

-- The claim query filters on status + lease and orders by created_at; this index serves it exactly.
create index if not exists jobs_claim_idx on jobs (status, created_at) where status = 'queued';
create index if not exists jobs_owner_idx on jobs (owner_email, created_at desc);
create index if not exists jobs_correlation_idx on jobs (correlation_id);

create table if not exists job_events (
    id             bigserial primary key,
    job_id         uuid not null references jobs (id) on delete cascade,
    correlation_id text not null,
    stage          text not null,
    level          text not null default 'info' check (level in ('debug', 'info', 'warn', 'error')),
    message        text not null,
    data           jsonb not null default '{}'::jsonb,
    created_at     timestamptz not null default now()
);

create index if not exists job_events_job_idx on job_events (job_id, created_at);

alter table jobs enable row level security;
alter table job_events enable row level security;

-- Intentionally no policies: the anon/authenticated roles see nothing. The API reads and writes
-- through the service role only, and every query is already scoped by owner_email (SEC-003).
comment on table jobs is 'Durable dubbing queue; service-role only (see docs/ARCHITECTURE.md).';
comment on table job_events is 'Append-only job audit trail used for the pipeline timeline (UI-002).';
