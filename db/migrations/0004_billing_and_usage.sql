-- =====================================================================================
-- 0004 — Subscriptions, credit ledger, usage and webhook idempotency
-- =====================================================================================
-- Money rules encoded here rather than in application code:
--   * `credit_ledger` is append-only and every row has a reason and a reference. Balance is derived
--     by summing it — no column anywhere stores "credits" that a client could overwrite (D-06).
--   * `processed_webhooks` makes payment events idempotent: the provider event id is the primary key,
--     so a replay cannot credit a balance twice (BIL-002).
--   * `usage_events` records what was actually consumed, which is what invoices and spend caps read.
-- =====================================================================================

create table if not exists subscriptions (
    id                     uuid primary key default gen_random_uuid(),
    workspace_id           uuid not null unique references workspaces (id) on delete cascade,
    plan_id                bigint,
    status                 text not null default 'inactive'
                           check (status in ('inactive', 'trialing', 'active', 'past_due', 'canceled')),
    provider               text check (provider in ('stripe')),
    provider_customer_id   text,
    provider_subscription_id text,
    current_period_end     timestamptz,
    cancel_at_period_end   boolean not null default false,
    created_at             timestamptz not null default now(),
    updated_at             timestamptz not null default now()
);

create unique index if not exists subscriptions_provider_subscription_key
    on subscriptions (provider, provider_subscription_id)
    where provider_subscription_id is not null;

create table if not exists credit_ledger (
    id            bigserial primary key,
    workspace_id  uuid not null references workspaces (id) on delete cascade,
    delta_minutes numeric(10, 2) not null check (delta_minutes <> 0),
    reason        text not null check (reason in (
                      'signup_grant', 'subscription_grant', 'pack_purchase',
                      'job_reservation', 'job_consumption', 'job_refund', 'admin_adjustment')),
    reference_type text,
    reference_id   text,
    note          text,
    created_by    uuid references profiles (id) on delete set null,
    created_at    timestamptz not null default now()
);

create index if not exists credit_ledger_workspace_idx on credit_ledger (workspace_id, created_at desc);
create unique index if not exists credit_ledger_job_once
    on credit_ledger (reference_type, reference_id, reason)
    where reference_type = 'dubbing_job';

-- Append-only at the database level, for every role including the service role.
create or replace function app.credit_ledger_immutable()
returns trigger
language plpgsql
as $$
begin
    raise exception 'credit_ledger is append-only; write a reversing entry instead' using errcode = '42501';
end;
$$;

drop trigger if exists credit_ledger_no_mutation on credit_ledger;
create trigger credit_ledger_no_mutation
    before update or delete on credit_ledger
    for each row execute function app.credit_ledger_immutable();

create table if not exists usage_events (
    id           bigserial primary key,
    workspace_id uuid not null references workspaces (id) on delete cascade,
    project_id   bigint references projects (id) on delete set null,
    job_id       uuid references dubbing_jobs (id) on delete set null,
    kind         text not null check (kind in ('asr_seconds', 'mt_characters', 'tts_characters', 'separation_seconds', 'compute_seconds')),
    quantity     numeric(12, 3) not null check (quantity >= 0),
    provider     text,
    cost_usd     numeric(10, 4) check (cost_usd is null or cost_usd >= 0),
    created_at   timestamptz not null default now()
);

create index if not exists usage_events_workspace_idx on usage_events (workspace_id, created_at desc);
create index if not exists usage_events_job_idx on usage_events (job_id);

create table if not exists processed_webhooks (
    provider     text not null,
    event_id     text not null,
    payload_hash text,
    received_at  timestamptz not null default now(),
    processed_at timestamptz,
    error        text,
    primary key (provider, event_id)
);

-- Balance is derived, never stored: one definition used by the API and by operators.
create or replace function app.workspace_credit_balance(target uuid)
returns numeric
language sql
stable
security definer
set search_path = public, pg_temp
as $$
    select coalesce(sum(delta_minutes), 0)::numeric(12, 2)
      from public.credit_ledger
     where workspace_id = target;
$$;

grant execute on function app.workspace_credit_balance(uuid) to authenticated, anon;

-- ---------------------------------------------------------------- RLS
alter table subscriptions enable row level security;
alter table credit_ledger enable row level security;
alter table usage_events enable row level security;
alter table processed_webhooks enable row level security;

drop policy if exists subscriptions_select_member on subscriptions;
create policy subscriptions_select_member on subscriptions
    for select to authenticated
    using (app.is_workspace_member(workspace_id));

drop policy if exists credit_ledger_select_member on credit_ledger;
create policy credit_ledger_select_member on credit_ledger
    for select to authenticated
    using (app.is_workspace_member(workspace_id));

drop policy if exists usage_events_select_admin on usage_events;
create policy usage_events_select_admin on usage_events
    for select to authenticated
    using (app.has_workspace_role(workspace_id, array['owner', 'admin']::workspace_role[]));

-- No insert/update/delete policies for any client role: money and metering are server-side only.
-- processed_webhooks has no policies at all (service role only).

grant select on subscriptions, credit_ledger, usage_events to authenticated;
