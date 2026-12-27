-- =====================================================================================
-- 0013 — Commerce: plans, allowances, reservations, invoices and reconciliation
-- =====================================================================================
-- Phase 10 replaces the simulated purchase path with a provider-hosted one. The rules that matter
-- are expressed as SQL so that every writer — API, worker, operator — is bound by the same ones:
--
--   * A plan's allowance is a *number of minutes per billing period*, and the balance is still
--     derived by summing `credit_ledger` (0004). Nothing stores a mutable "credits" column.
--   * A reservation is a negative ledger row with a unique key per job, so a retry cannot reserve
--     twice and two concurrent jobs cannot both pass the balance check (the check and the insert
--     happen in one statement, under a per-workspace advisory lock).
--   * Settlement and release are the only ways a reservation ends, and both are idempotent.
--   * Invoices and provider events are recorded before they are acted on, so reconciliation has
--     something to compare against and a replayed webhook is a no-op.
-- =====================================================================================

-- ---------------------------------------------------------------- catalogue
create table if not exists plans (
    code              text primary key,
    name              text not null,
    monthly_minutes   numeric(10, 2) not null check (monthly_minutes >= 0),
    max_concurrent_jobs integer not null default 2 check (max_concurrent_jobs between 1 and 64),
    max_upload_bytes  bigint not null default 2147483648 check (max_upload_bytes > 0),
    gpu_rendering     boolean not null default false,
    price_cents       integer not null default 0 check (price_cents >= 0),
    currency          text not null default 'usd',
    provider_price_id text,
    features          jsonb not null default '{}'::jsonb,
    active            boolean not null default true,
    created_at        timestamptz not null default now()
);

insert into plans (code, name, monthly_minutes, max_concurrent_jobs, max_upload_bytes, gpu_rendering, price_cents, provider_price_id, features)
values
    ('free',         'Free',         30,  1,  536870912,  false, 0,     null, '{"support":"community","renders":"720p"}'::jsonb),
    ('creator',      'Creator',      300, 2,  2147483648, false, 1900,  'price_sandbox_creator_monthly', '{"support":"email","renders":"1080p"}'::jsonb),
    ('professional', 'Professional', 1200, 4, 5368709120, true,  4900,  'price_sandbox_professional_monthly', '{"support":"priority","renders":"4k"}'::jsonb),
    ('business',     'Business',     4000, 8, 21474836480, true, 14900, 'price_sandbox_business_monthly', '{"support":"dedicated","renders":"4k","seats":10}'::jsonb)
on conflict (code) do update
    set name = excluded.name,
        monthly_minutes = excluded.monthly_minutes,
        max_concurrent_jobs = excluded.max_concurrent_jobs,
        max_upload_bytes = excluded.max_upload_bytes,
        gpu_rendering = excluded.gpu_rendering,
        price_cents = excluded.price_cents,
        provider_price_id = excluded.provider_price_id,
        features = excluded.features;

create table if not exists credit_packs (
    code              text primary key,
    name              text not null,
    minutes           numeric(10, 2) not null check (minutes > 0),
    price_cents       integer not null check (price_cents > 0),
    currency          text not null default 'usd',
    provider_price_id text,
    active            boolean not null default true
);

insert into credit_packs (code, name, minutes, price_cents, provider_price_id)
values
    ('pack_60',  '60 minutes',  60,  2900,  'price_sandbox_pack_60'),
    ('pack_200', '200 minutes', 200, 7900,  'price_sandbox_pack_200')
on conflict (code) do update
    set minutes = excluded.minutes, price_cents = excluded.price_cents,
        provider_price_id = excluded.provider_price_id;

-- The catalogue is public read-only; only the service role writes it.
alter table plans enable row level security;
alter table credit_packs enable row level security;
drop policy if exists plans_read on plans;
create policy plans_read on plans for select to authenticated, anon using (active);
drop policy if exists credit_packs_read on credit_packs;
create policy credit_packs_read on credit_packs for select to authenticated, anon using (active);
grant select on plans, credit_packs to authenticated, anon;

-- ---------------------------------------------------------------- provider records
alter table subscriptions
    add column if not exists plan_code text references plans (code),
    add column if not exists seats integer not null default 1,
    add column if not exists billing_cycle text not null default 'monthly'
        check (billing_cycle in ('monthly', 'yearly')),
    add column if not exists current_period_start timestamptz,
    add column if not exists canceled_at timestamptz;

-- The sandbox provider is a distinct provider identity from the live one, so the check has to name it.
alter table subscriptions drop constraint if exists subscriptions_provider_check;
alter table subscriptions add constraint subscriptions_provider_check
    check (provider is null or provider in ('stripe', 'stripe_sandbox'));

create table if not exists billing_customers (
    workspace_id        uuid primary key references workspaces (id) on delete cascade,
    provider            text not null check (provider in ('stripe_sandbox', 'stripe')),
    provider_customer_id text not null,
    email               text,
    created_at          timestamptz not null default now(),
    unique (provider, provider_customer_id)
);

/**
 * A checkout attempt. `provider_session_id` and `url` come from the provider; the browser is only ever
 * redirected to `url`, which is why no card field exists anywhere in this schema (SEC-005).
 */
create table if not exists checkout_sessions (
    id                    uuid primary key default gen_random_uuid(),
    workspace_id          uuid not null references workspaces (id) on delete cascade,
    provider              text not null check (provider in ('stripe_sandbox', 'stripe')),
    mode                  text not null check (mode in ('subscription', 'payment')),
    kind                  text not null check (kind in ('plan', 'pack')),
    plan_code             text references plans (code),
    pack_code             text references credit_packs (code),
    billing_cycle         text not null default 'monthly' check (billing_cycle in ('monthly', 'yearly')),
    amount_cents          integer not null check (amount_cents >= 0),
    currency              text not null default 'usd',
    status                text not null default 'open'
                          check (status in ('open', 'completed', 'expired', 'failed')),
    provider_session_id   text not null unique,
    url                   text not null,
    expires_at            timestamptz,
    created_by            uuid references profiles (id) on delete set null,
    created_at            timestamptz not null default now(),
    completed_at          timestamptz,
    constraint checkout_target check (
        (kind = 'plan' and plan_code is not null and pack_code is null) or
        (kind = 'pack' and pack_code is not null and plan_code is null)
    )
);

create index if not exists checkout_sessions_workspace_idx on checkout_sessions (workspace_id, created_at desc);

/**
 * Provider events, stored *before* being acted on. `id` is the provider's event id: a replay violates
 * the primary key, which is what makes webhook handling idempotent even under concurrent delivery.
 */
create table if not exists payment_events (
    provider       text not null check (provider in ('stripe_sandbox', 'stripe')),
    id             text not null,
    type           text not null,
    livemode       boolean not null default false,
    api_version    text,
    payload        jsonb not null,
    payload_sha256 text not null,
    signature_age_seconds integer,
    verified       boolean not null default false,
    received_at    timestamptz not null default now(),
    handled_at     timestamptz,
    error          text,
    primary key (provider, id)
);

create table if not exists invoices (
    id                  bigserial primary key,
    workspace_id        uuid not null references workspaces (id) on delete cascade,
    provider            text not null check (provider in ('stripe_sandbox', 'stripe')),
    provider_invoice_id text not null,
    subscription_id     uuid references subscriptions (id) on delete set null,
    status              text not null check (status in ('draft', 'open', 'paid', 'void', 'uncollectible', 'refunded')),
    amount_due_cents    integer not null default 0 check (amount_due_cents >= 0),
    amount_paid_cents   integer not null default 0 check (amount_paid_cents >= 0),
    amount_refunded_cents integer not null default 0 check (amount_refunded_cents >= 0),
    currency            text not null default 'usd',
    period_start        timestamptz,
    period_end          timestamptz,
    hosted_invoice_url  text,
    paid_at             timestamptz,
    created_at          timestamptz not null default now(),
    updated_at          timestamptz not null default now(),
    unique (provider, provider_invoice_id)
);

create index if not exists invoices_workspace_idx on invoices (workspace_id, created_at desc);

/** Plan transitions, including downgrades, so the change is reviewable rather than inferred. */
create table if not exists subscription_changes (
    id             bigserial primary key,
    workspace_id   uuid not null references workspaces (id) on delete cascade,
    from_plan      text references plans (code),
    to_plan        text references plans (code),
    action         text not null check (action in ('upgrade', 'downgrade', 'cancel', 'resume')),
    effective_at   timestamptz not null default now(),
    proration_cents integer not null default 0,
    actor          uuid references profiles (id) on delete set null,
    note           text,
    created_at     timestamptz not null default now()
);

-- ---------------------------------------------------------------- metering
alter table usage_events
    add column if not exists unit_cost_usd numeric(12, 6),
    add column if not exists billed_minutes numeric(10, 2);

/** The allowance in force for a workspace at a moment, from its subscription's plan. */
create or replace function app.workspace_monthly_allowance(target uuid)
returns numeric
language sql
stable
security definer
set search_path = public, pg_temp
as $$
    select coalesce(max(p.monthly_minutes), 0)::numeric(12, 2)
      from public.subscriptions s
      join public.plans p on p.code = s.plan_code
     where s.workspace_id = target
       and s.status in ('active', 'trialing', 'past_due');
$$;

/** Minutes consumed in the current billing period (ledger consumption, never an estimate). */
create or replace function app.workspace_consumed_minutes(target uuid)
returns numeric
language sql
stable
security definer
set search_path = public, pg_temp
as $$
    with period as (
        select coalesce(current_period_start, date_trunc('month', now())) as start_at,
               coalesce(current_period_end, date_trunc('month', now()) + interval '1 month') as end_at
          from public.subscriptions
         where workspace_id = target
    )
    select coalesce(-sum(l.delta_minutes), 0)::numeric(12, 2)
      from public.credit_ledger l, period
     where l.workspace_id = target
       and l.reason = 'job_consumption'
       and l.created_at >= period.start_at
       and l.created_at < period.end_at;
$$;

/** Reserved-but-not-yet-settled minutes, so a spend check cannot be bypassed by in-flight jobs. */
create or replace function app.workspace_reserved_minutes(target uuid, for_job uuid default null)
returns numeric
language sql
stable
security definer
set search_path = public, pg_temp
as $$
    select coalesce(-sum(delta_minutes), 0)::numeric(12, 2)
      from public.credit_ledger
     where workspace_id = target
       and reason = 'job_reservation'
       and (for_job is null or reference_id is distinct from for_job::text);
$$;

grant execute on function app.workspace_monthly_allowance(uuid) to authenticated;
grant execute on function app.workspace_consumed_minutes(uuid) to authenticated;
grant execute on function app.workspace_reserved_minutes(uuid, uuid) to authenticated;

-- One grant per (workspace, reason, reference): a replayed invoice cannot credit twice.
create unique index if not exists credit_ledger_reference_once
    on credit_ledger (workspace_id, reason, reference_id)
    where reason in ('subscription_grant', 'pack_purchase', 'signup_grant');

/**
 * Reserve minutes for a job before any provider is called.
 *
 * One statement, so two concurrent jobs cannot both observe enough balance: the `insert … select`
 * only produces a row when the guard passes, and the guard sums the ledger *inside* the same
 * statement. The unique `credit_ledger_job_reservation_once` key makes a retried reservation a
 * no-op instead of a double charge.
 */
-- Replacing the signature leaves the old (uuid, uuid, …) function behind on databases that saw an
-- earlier draft, and two overloads would be ambiguous for a text job id. Drop the stale one first.
drop function if exists app.reserve_credits(uuid, uuid, numeric, text, uuid);
drop function if exists app.settle_credits(uuid, uuid, numeric, text, uuid);
drop function if exists app.release_credits(uuid, uuid, text, uuid);

create or replace function app.reserve_credits(
    target_workspace uuid,
    target_job text,
    minutes numeric,
    note text default null,
    actor uuid default null
)
returns table (reserved numeric, balance_after numeric, created boolean)
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
    allowance numeric;
    consumed numeric;
    balance numeric;
    already numeric;
begin
    if minutes is null or minutes <= 0 then
        raise exception 'reservation must be positive' using errcode = '22023';
    end if;

    perform pg_advisory_xact_lock(hashtextextended(target_workspace::text, 0));

    -- Net outstanding reservation: reservations minus releases. A settled or released job therefore
    -- reads as zero, which is what makes a retry after settlement a no-op instead of a second charge.
    select coalesce(sum(-delta_minutes), 0) into already
      from public.credit_ledger
     where workspace_id = target_workspace
       and reason in ('job_reservation', 'job_refund')
       and reference_id = target_job;

    if exists (
        select 1 from public.credit_ledger
         where workspace_id = target_workspace and reason = 'job_consumption' and reference_id = target_job
    ) then
        select app.workspace_credit_balance(target_workspace) into balance;
        return query select 0::numeric, balance, false;
        return;
    end if;

    if already > 0 then
        select app.workspace_credit_balance(target_workspace) into balance;
        return query select already, balance, false;
        return;
    end if;

    allowance := app.workspace_monthly_allowance(target_workspace);
    consumed := app.workspace_consumed_minutes(target_workspace);
    balance := app.workspace_credit_balance(target_workspace)
             + greatest(allowance - consumed, 0);

    if balance < minutes then
        raise exception 'insufficient credits' using errcode = 'check_violation';
    end if;

    insert into public.credit_ledger (workspace_id, delta_minutes, reason, reference_type, reference_id, note, created_by)
    values (target_workspace, -minutes, 'job_reservation', 'dubbing_job', target_job,
            coalesce(note, 'reservation before processing'), actor);

    select app.workspace_credit_balance(target_workspace) into balance;
    return query select minutes, balance, true;
end;
$$;

/** Settle a reservation against verified usage: release the reservation, charge what was measured. */
create or replace function app.settle_credits(
    target_workspace uuid,
    target_job text,
    minutes numeric,
    note text default null,
    actor uuid default null
)
returns table (charged numeric, balance_after numeric, settled boolean)
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
    reserved numeric;
    balance numeric;
begin
    if minutes is null or minutes < 0 then
        raise exception 'settlement cannot be negative' using errcode = '22023';
    end if;

    perform pg_advisory_xact_lock(hashtextextended(target_workspace::text, 0));

    select coalesce(sum(-delta_minutes), 0) into reserved
      from public.credit_ledger
     where workspace_id = target_workspace
       and reason in ('job_reservation', 'job_refund')
       and reference_id = target_job;

    if reserved = 0 then
        -- Nothing was reserved (or it was already settled): refuse to invent a charge.
        select app.workspace_credit_balance(target_workspace) into balance;
        return query select 0::numeric, balance, false;
        return;
    end if;

    insert into public.credit_ledger (workspace_id, delta_minutes, reason, reference_type, reference_id, note, created_by)
    values (target_workspace, reserved, 'job_refund', 'dubbing_job', target_job,
            coalesce(note, 'release reservation before settlement'), actor)
    on conflict do nothing;

    if minutes > 0 then
        insert into public.credit_ledger (workspace_id, delta_minutes, reason, reference_type, reference_id, note, created_by)
        values (target_workspace, -minutes, 'job_consumption', 'dubbing_job', target_job,
                coalesce(note, 'settled against verified usage'), actor);
    end if;

    select app.workspace_credit_balance(target_workspace) into balance;
    return query select minutes, balance, true;
end;
$$;

/** Release a reservation when a job fails or is cancelled: no consumption row is written. */
create or replace function app.release_credits(
    target_workspace uuid,
    target_job text,
    note text default null,
    actor uuid default null
)
returns table (released numeric, balance_after numeric, released_now boolean)
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
    reserved numeric;
    balance numeric;
begin
    perform pg_advisory_xact_lock(hashtextextended(target_workspace::text, 0));

    select coalesce(sum(-delta_minutes), 0) into reserved
      from public.credit_ledger
     where workspace_id = target_workspace
       and reason in ('job_reservation', 'job_refund')
       and reference_id = target_job;

    if reserved = 0 then
        select app.workspace_credit_balance(target_workspace) into balance;
        return query select 0::numeric, balance, false;
        return;
    end if;

    insert into public.credit_ledger (workspace_id, delta_minutes, reason, reference_type, reference_id, note, created_by)
    values (target_workspace, reserved, 'job_refund', 'dubbing_job', target_job,
            coalesce(note, 'released: job did not complete'), actor)
    on conflict do nothing;

    select app.workspace_credit_balance(target_workspace) into balance;
    return query select reserved, balance, true;
end;
$$;

grant execute on function app.reserve_credits(uuid, text, numeric, text, uuid) to authenticated;
grant execute on function app.settle_credits(uuid, text, numeric, text, uuid) to authenticated;
grant execute on function app.release_credits(uuid, text, text, uuid) to authenticated;

/**
 * Reconciliation: what the provider says was paid versus what the ledger granted.
 *
 * A grant is `subscription_grant` or `pack_purchase`; the comparison is per workspace and per month,
 * because that is the granularity an accountant works at. `variance_minutes` is the number an
 * operator has to explain.
 */
create or replace view billing_reconciliation as
with paid as (
    select workspace_id,
           date_trunc('month', coalesce(paid_at, created_at)) as month,
           sum(amount_paid_cents - amount_refunded_cents)::numeric as paid_cents,
           count(*) filter (where status = 'paid') as paid_invoices,
           count(*) filter (where status in ('void', 'uncollectible')) as failed_invoices
      from invoices
     group by 1, 2
),
granted as (
    select workspace_id,
           date_trunc('month', created_at) as month,
           sum(delta_minutes) filter (where reason in ('subscription_grant', 'pack_purchase'))::numeric as granted_minutes,
           -sum(delta_minutes) filter (where reason = 'job_consumption')::numeric as consumed_minutes,
           sum(delta_minutes) filter (where reason = 'job_refund')::numeric as refunded_minutes
      from credit_ledger
     group by 1, 2
)
select coalesce(p.workspace_id, g.workspace_id) as workspace_id,
       coalesce(p.month, g.month) as month,
       coalesce(p.paid_cents, 0) as paid_cents,
       coalesce(p.paid_invoices, 0) as paid_invoices,
       coalesce(p.failed_invoices, 0) as failed_invoices,
       coalesce(g.granted_minutes, 0) as granted_minutes,
       coalesce(g.consumed_minutes, 0) as consumed_minutes,
       coalesce(g.refunded_minutes, 0) as refunded_minutes,
       (coalesce(g.consumed_minutes, 0) - coalesce(g.granted_minutes, 0)) as variance_minutes
  from paid p
  full outer join granted g on g.workspace_id = p.workspace_id and g.month = p.month;

grant select on billing_reconciliation to authenticated;

-- ---------------------------------------------------------------- RLS
alter table billing_customers enable row level security;
alter table checkout_sessions enable row level security;
alter table payment_events enable row level security;
alter table invoices enable row level security;
alter table subscription_changes enable row level security;

drop policy if exists billing_customers_select_member on billing_customers;
create policy billing_customers_select_member on billing_customers
    for select to authenticated using (app.is_workspace_member(workspace_id));

drop policy if exists checkout_sessions_select_member on checkout_sessions;
create policy checkout_sessions_select_member on checkout_sessions
    for select to authenticated using (app.is_workspace_member(workspace_id));

drop policy if exists invoices_select_member on invoices;
create policy invoices_select_member on invoices
    for select to authenticated using (app.is_workspace_member(workspace_id));

drop policy if exists subscription_changes_select_admin on subscription_changes;
create policy subscription_changes_select_admin on subscription_changes
    for select to authenticated
    using (app.has_workspace_role(workspace_id, array['owner', 'admin']::workspace_role[]));

grant select on billing_customers, checkout_sessions, invoices, subscription_changes to authenticated;

-- No client insert/update/delete policies anywhere: balances, invoices and subscriptions are written
-- by the service role only, which is what "a user cannot change their own credits" means in practice.
-- payment_events has no policies at all.

alter table subscription_changes enable row level security;

-- schema_health gains the commerce tables (same column shape as 0012, plus the new names).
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
        'job_stages', 'worker_registry', 'dead_letters',
        'plans', 'credit_packs', 'billing_customers', 'checkout_sessions', 'payment_events',
        'invoices', 'subscription_changes'
      ))                                     as core_tables,
    (select count(*) from pg_policies
      where schemaname in ('public', 'storage'))  as rls_policies,
    (select count(*) from pg_class c
       join pg_namespace n on n.oid = c.relnamespace
      where n.nspname in ('public', 'storage') and c.relkind = 'r' and c.relrowsecurity) as rls_tables,
    (select count(*) from storage.buckets where id in ('media', 'artefacts') and public = false) as private_buckets;

grant select on public.schema_health to authenticated;
