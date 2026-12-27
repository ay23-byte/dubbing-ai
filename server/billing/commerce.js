/**
 * Commerce records (P10).
 *
 * Every function here is called by the service role and writes either a provider record (invoice,
 * subscription, event) or a ledger row. The two rules that keep the money honest:
 *
 *   1. *Facts before effects.* The provider event is stored first; if the handler then fails, the row
 *      says so (`error`), and a retry can be distinguished from a replay because the primary key is
 *      the provider's event id.
 *   2. *Grants are ledger rows.* A paid invoice grants minutes by inserting into `credit_ledger` with
 *      `reference_type='invoice'`, `reference_id=<invoice id>`. The unique index
 *      `credit_ledger_reference_once` makes a duplicate grant impossible even if two workers handle
 *      the same event concurrently.
 */

import { resolvePriceIds } from './prices.js';

/**
 * @param {(sql: string, params?: unknown[]) => Promise<any[]>} run
 * @param {{env?: Record<string, string | undefined>}} [options]
 */
export function createBillingStore(run, options = {}) {
  const env = options.env ?? process.env;
  const one = async (sql, params) => (await run(sql, params))[0] ?? null;

  return {
    // ------------------------------------------------------------------ catalogue
    /**
     * The one place price ids are decided. `resolvePriceIds` lets `STRIPE_PRICE_<CODE>` override the seeded
     * row, so the checkout route and the `invoice.paid` handler — both of which read this method — cannot
     * disagree about which plan a price belongs to.
     */
    async catalogue() {
      const plans = await run('select code, name, monthly_minutes, max_concurrent_jobs, max_upload_bytes, gpu_rendering, price_cents, currency, provider_price_id, features from plans where active order by price_cents');
      const packs = await run('select code, name, minutes, price_cents, currency, provider_price_id from credit_packs where active order by price_cents');
      return resolvePriceIds({ plans, packs }, env);
    },

    // ------------------------------------------------------------------ events
    /**
     * Record a verified provider event. Returns `{ duplicate: true }` when the provider replays one we
     * already stored — the caller answers 200 with `handled: false` and does nothing else.
     */
    async recordEvent({ provider, event, payload, payloadHash, signatureAge }) {
      const inserted = await run(
        `insert into payment_events (provider, id, type, livemode, api_version, payload, payload_sha256, signature_age_seconds, verified)
         values ($1, $2, $3, $4, $5, $6::jsonb, $7, $8, true)
         on conflict (provider, id) do nothing
         returning id`,
        [provider, event.id, event.type, Boolean(event.livemode), event.api_version ?? null, JSON.stringify(payload), payloadHash, signatureAge ?? null],
      );
      return { duplicate: inserted.length === 0 };
    },

    async markEventHandled({ provider, id, error = null }) {
      await run('update payment_events set handled_at = case when $3::text is null then now() else handled_at end, error = $3 where provider = $1 and id = $2', [
        provider,
        id,
        error,
      ]);
    },

    async recentEvents(limit = 50) {
      return run(
        `select provider, id, type, livemode, verified, received_at, handled_at, error
           from payment_events order by received_at desc limit $1`,
        [limit],
      );
    },

    // ------------------------------------------------------------------ checkout
    async createCheckoutSession({ workspaceId, provider, mode, kind, code, billingCycle, amountCents, currency, sessionId, url, createdBy, expiresAt }) {
      return one(
        `insert into checkout_sessions
           (workspace_id, provider, mode, kind, plan_code, pack_code, billing_cycle, amount_cents, currency,
            provider_session_id, url, created_by, expires_at)
         values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
         returning *`,
        [
          workspaceId,
          provider,
          mode,
          kind,
          kind === 'plan' ? code : null,
          kind === 'pack' ? code : null,
          billingCycle,
          amountCents,
          currency,
          sessionId,
          url,
          createdBy,
          expiresAt,
        ],
      );
    },

    async checkoutSessionByProviderId(provider, sessionId) {
      return one('select * from checkout_sessions where provider = $1 and provider_session_id = $2', [provider, sessionId]);
    },

    async completeCheckoutSession(provider, sessionId) {
      return one(
        `update checkout_sessions set status = 'completed', completed_at = now()
          where provider = $1 and provider_session_id = $2 and status = 'open'
          returning *`,
        [provider, sessionId],
      );
    },

    // ------------------------------------------------------------------ customers & subscriptions
    async ensureCustomer({ workspaceId, provider, customerId, email }) {
      return one(
        `insert into billing_customers (workspace_id, provider, provider_customer_id, email)
         values ($1, $2, $3, $4)
         on conflict (workspace_id) do update set provider_customer_id = excluded.provider_customer_id
         returning *`,
        [workspaceId, provider, customerId, email],
      );
    },

    async workspaceForCustomer(provider, customerId) {
      return one('select workspace_id from billing_customers where provider = $1 and provider_customer_id = $2', [
        provider,
        customerId,
      ]);
    },

    async upsertSubscription({ workspaceId, provider, planCode, status, customerId, subscriptionId, periodStart, periodEnd, cancelAtPeriodEnd = false, billingCycle = 'monthly' }) {
      return one(
        `insert into subscriptions
           (workspace_id, plan_code, status, provider, provider_customer_id, provider_subscription_id,
            current_period_start, current_period_end, cancel_at_period_end, canceled_at, billing_cycle)
         values ($1, $2, $3, $4, $5, $6, $7, $8, $9, case when $3 = 'canceled' then now() else null end, $10)
         on conflict (workspace_id) do update
            set plan_code = excluded.plan_code,
                status = excluded.status,
                provider = excluded.provider,
                provider_customer_id = excluded.provider_customer_id,
                provider_subscription_id = coalesce(excluded.provider_subscription_id, subscriptions.provider_subscription_id),
                current_period_start = coalesce(excluded.current_period_start, subscriptions.current_period_start),
                current_period_end = coalesce(excluded.current_period_end, subscriptions.current_period_end),
                cancel_at_period_end = excluded.cancel_at_period_end,
                canceled_at = case when excluded.status = 'canceled' then now() else subscriptions.canceled_at end,
                billing_cycle = excluded.billing_cycle,
                updated_at = now()
         returning *`,
        [workspaceId, planCode, status, provider, customerId, subscriptionId, periodStart, periodEnd, cancelAtPeriodEnd, billingCycle],
      );
    },

    async getSubscription(workspaceId) {
      return one(
        `select s.*, p.name as plan_name, p.monthly_minutes, p.max_concurrent_jobs, p.gpu_rendering,
                app.workspace_credit_balance(s.workspace_id) as balance_minutes,
                app.workspace_monthly_allowance(s.workspace_id) as allowance_minutes,
                app.workspace_consumed_minutes(s.workspace_id) as consumed_minutes
           from subscriptions s left join plans p on p.code = s.plan_code
          where s.workspace_id = $1`,
        [workspaceId],
      );
    },

    async recordSubscriptionChange({ workspaceId, fromPlan, toPlan, action, effectiveAt, prorationCents = 0, actor, note }) {
      return one(
        `insert into subscription_changes (workspace_id, from_plan, to_plan, action, effective_at, proration_cents, actor, note)
         values ($1, $2, $3, $4, coalesce($5, now()), $6, $7, $8) returning *`,
        [workspaceId, fromPlan, toPlan, action, effectiveAt, prorationCents, actor, note],
      );
    },

    // ------------------------------------------------------------------ invoices & grants
    async upsertInvoice({ workspaceId, provider, invoiceId, subscriptionId = null, status, amountDueCents = 0, amountPaidCents = 0, amountRefundedCents = 0, currency = 'usd', periodStart = null, periodEnd = null, hostedUrl = null, paidAt = null }) {
      return one(
        `insert into invoices
           (workspace_id, provider, provider_invoice_id, subscription_id, status, amount_due_cents,
            amount_paid_cents, amount_refunded_cents, currency, period_start, period_end, hosted_invoice_url, paid_at)
         values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
         on conflict (provider, provider_invoice_id) do update
            set status = excluded.status,
                amount_due_cents = excluded.amount_due_cents,
                amount_paid_cents = greatest(invoices.amount_paid_cents, excluded.amount_paid_cents),
                amount_refunded_cents = greatest(invoices.amount_refunded_cents, excluded.amount_refunded_cents),
                period_start = coalesce(excluded.period_start, invoices.period_start),
                period_end = coalesce(excluded.period_end, invoices.period_end),
                hosted_invoice_url = coalesce(excluded.hosted_invoice_url, invoices.hosted_invoice_url),
                paid_at = coalesce(invoices.paid_at, excluded.paid_at),
                updated_at = now()
         returning *`,
        [workspaceId, provider, invoiceId, subscriptionId, status, amountDueCents, amountPaidCents, amountRefundedCents, currency, periodStart, periodEnd, hostedUrl, paidAt],
      );
    },

    /**
     * Grant minutes from a paid invoice or a credit pack.
     *
     * Idempotent by ledger constraint: `credit_ledger_reference_once` (workspace, reason, reference)
     * exists in 0004, so replaying the grant inserts nothing and returns the existing row.
     */
    async grantMinutes({ workspaceId, minutes, reason, referenceType, referenceId, note, actor = null }) {
      if (!['subscription_grant', 'pack_purchase', 'signup_grant'].includes(reason)) {
        throw new Error(`reason ${reason} is not a grant`);
      }
      const inserted = await run(
        `insert into credit_ledger (workspace_id, delta_minutes, reason, reference_type, reference_id, note, created_by)
         values ($1, $2, $3, $4, $5, $6, $7)
          on conflict (workspace_id, reason, reference_id)
           where reason in ('subscription_grant', 'pack_purchase', 'signup_grant')
           do nothing
         returning id`,
        [workspaceId, minutes, reason, referenceType, referenceId, note, actor],
      );
      return { granted: inserted.length > 0, minutes, reason, referenceId };
    },

    /** Jobs still in flight for a workspace; the plan's concurrency ceiling applies to this number. */
    async runningJobs(workspaceId) {
      const row = await one(
        `select count(*)::int as count
           from projects
          where workspace_id = $1 and deleted_at is null and status in ('queued', 'processing')`,
        [workspaceId],
      );
      return Number(row?.count ?? 0);
    },

    /** Atomic reservation: the SQL function refuses rather than driving the balance negative. */
    async reserveCredits({ workspaceId, jobId, minutes, note = null, actor = null }) {
      return one('select * from app.reserve_credits($1, $2, $3, $4, $5)', [
        workspaceId,
        jobId,
        minutes,
        note,
        actor,
      ]);
    },

    async settleCredits({ workspaceId, jobId, minutes, note = null, actor = null }) {
      return one('select * from app.settle_credits($1, $2, $3, $4, $5)', [
        workspaceId,
        jobId,
        minutes,
        note,
        actor,
      ]);
    },

    async releaseCredits({ workspaceId, jobId, note = null, actor = null }) {
      return one('select * from app.release_credits($1, $2, $3, $4)', [workspaceId, jobId, note, actor]);
    },

    async reservedMinutes(workspaceId) {
      const row = await one('select app.workspace_reserved_minutes($1, null) as minutes', [workspaceId]);
      return Number(row?.minutes ?? 0);
    },

    async listInvoices(workspaceId, limit = 50) {
      return run(
        `select id, provider, provider_invoice_id, status, amount_due_cents, amount_paid_cents,
                amount_refunded_cents, currency, period_start, period_end, hosted_invoice_url, paid_at, created_at
           from invoices where workspace_id = $1 order by created_at desc limit $2`,
        [workspaceId, limit],
      );
    },

    // ------------------------------------------------------------------ reporting
    async reconciliation(workspaceId = null) {
      const rows = await run(
        `select * from billing_reconciliation
          where ($1::uuid is null or workspace_id = $1::uuid)
          order by month desc limit 200`,
        [workspaceId],
      );
      const mismatched = rows.filter((row) => Number(row.variance_minutes) > 0 && Number(row.paid_cents) === 0);
      return { rows, mismatched: mismatched.length };
    },

    async billingReport({ from, to } = {}) {
      const window = await run(
        `select coalesce(sum(amount_paid_cents - amount_refunded_cents), 0)::int as revenue_cents,
                count(*) filter (where status = 'paid')::int as paid_invoices,
                count(*) filter (where status in ('open'))::int as open_invoices,
                count(*) filter (where status in ('void', 'uncollectible'))::int as failed_invoices,
                coalesce(sum(amount_refunded_cents), 0)::int as refunded_cents
           from invoices
          where ($1::timestamptz is null or created_at >= $1::timestamptz)
            and ($2::timestamptz is null or created_at < $2::timestamptz)`,
        [from ?? null, to ?? null],
      );
      const metering = await run(
        `select reason, count(*)::int as rows, coalesce(sum(abs(delta_minutes)), 0)::numeric as minutes
           from credit_ledger
          where ($1::timestamptz is null or created_at >= $1::timestamptz)
            and ($2::timestamptz is null or created_at < $2::timestamptz)
          group by reason order by reason`,
        [from ?? null, to ?? null],
      );
      const costs = await run(
        `select kind,
                count(*)::int as events,
                coalesce(sum(quantity), 0)::numeric as quantity,
                coalesce(sum(cost_usd), 0)::numeric as cost_usd
           from usage_events
          where ($1::timestamptz is null or created_at >= $1::timestamptz)
            and ($2::timestamptz is null or created_at < $2::timestamptz)
          group by kind order by kind`,
        [from ?? null, to ?? null],
      );
      const workspaces = await run(
        `select w.id, w.name, s.plan_code, s.status,
                app.workspace_credit_balance(w.id) as balance_minutes,
                app.workspace_consumed_minutes(w.id) as consumed_minutes,
                app.workspace_monthly_allowance(w.id) as allowance_minutes
           from workspaces w left join subscriptions s on s.workspace_id = w.id
          order by w.created_at limit 200`,
      );
      return {
        window: window[0],
        metering,
        provider_costs: costs,
        workspaces,
      };
    },

    /**
     * @param {{ workspaceId: string, projectId?: string|null, jobId?: string|null, kind: string,
     *   quantity: number|string, provider: string, costUsd?: number|null, billedMinutes?: number|null }} input
     */
    async recordUsageEvent({ workspaceId, projectId = null, jobId = null, kind, quantity, provider, costUsd = null, billedMinutes = null }) {
      return one(
        `insert into usage_events (workspace_id, project_id, job_id, kind, quantity, provider, cost_usd, billed_minutes)
         values ($1, $2, $3, $4, $5, $6, $7, $8) returning *`,
        [workspaceId, projectId, jobId, kind, quantity, provider, costUsd, billedMinutes],
      );
    },
  };
}
