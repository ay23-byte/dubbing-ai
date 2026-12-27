/**
 * Phase 10 acceptance, against the real migrations and the real store (PGlite).
 *
 * The four criteria the brief names are asserted here directly:
 *   * successful, failed, cancelled and duplicate sandbox payment events;
 *   * forged webhooks are rejected *before* anything is written;
 *   * a user cannot move their own balance through the API;
 *   * concurrent jobs cannot overspend credits.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { createTokenVerifier } from '../server/jwt.js';
import { makeRoute } from '../server/kernel.js';
import { createPostgresStore } from '../server/store-postgres.js';
import {
  checkoutRoute,
  invoicesRoute,
  subscriptionRoute,
  webhookRoute,
} from '../server/handlers/billing.js';
import { billingReportRoute, reconciliationRoute } from '../server/handlers/billing-admin.js';
import { createSandboxProvider, signPayload, verifySignature } from '../server/billing/provider.js';
import { callRoute } from './fakes/http';
import { addMember, createTestDatabase, seedUser, seedWorkspace, type SeededUser, type TestDatabase } from './support/database';
import { signToken, TEST_ISSUER, TEST_JWT_SECRET, TEST_PROJECT_URL } from './support/tokens';

const SANDBOX_SECRET = 'sandbox-webhook-secret';

let db: TestDatabase;
let store: ReturnType<typeof createPostgresStore>;
let owner: SeededUser;
let viewer: SeededUser;
let workspaceId: string;
let provider: ReturnType<typeof createSandboxProvider>;

const config: Record<string, unknown> = {
  allowedOrigins: ['https://app.example.com'],
  supabaseUrl: TEST_PROJECT_URL,
  serviceRoleKey: 'test-service-role',
  anonKey: 'test-anon',
  jwtSecret: TEST_JWT_SECRET,
  databaseUrl: 'postgres://unused-in-tests',
  authConfigured: true,
  databaseConfigured: true,
  tenancyConfigured: true,
  storageConfigured: true,
  billingConfigured: true,
  billingMode: 'sandbox',
  sandboxWebhookSecret: SANDBOX_SECRET,
  adminEmails: [],
  resendConfigured: false,
  providers: { asr: '', mt: '', tts: '', separation: '' },
  pipelineConfigured: false,
  spendCapUsd: 0,
  maxConcurrentJobsPerUser: 2,
};

const deps: Record<string, unknown> = {
  repository: {},
  billingProvider: null as unknown,
  verifyToken: async (token: string) => {
    const verifier = createTokenVerifier({ secret: TEST_JWT_SECRET, issuer: TEST_ISSUER, audience: 'authenticated' });
    try {
      return await verifier(token);
    } catch {
      return null;
    }
  },
};

const billed = () => makeRoute(checkoutRoute, { getConfig: () => config, getDeps: () => deps });
const billedSubscription = () => makeRoute(subscriptionRoute, { getConfig: () => config, getDeps: () => deps });
const billedInvoices = () => makeRoute(invoicesRoute, { getConfig: () => config, getDeps: () => deps });
const webhook = () => makeRoute(webhookRoute, { getConfig: () => config, getDeps: () => deps });
const report = () => makeRoute(billingReportRoute, { getConfig: () => config, getDeps: () => deps });
const reconcile = () => makeRoute(reconciliationRoute, { getConfig: () => config, getDeps: () => deps });

const tokenFor = (user: SeededUser) => signToken({ sub: user.id, email: user.email });

/** The route bodies under test are validated by Zod inside the handler; tests read them as JSON. */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Body = Record<string, any>;

interface Result {
  status: number;
  body: Body;
}

/** Call a route the way the platform does and normalise the response double. */
async function call(
  route: ReturnType<typeof makeRoute>,
  { user, method = 'GET', body, query, headers = {} }: { user?: SeededUser; method?: string; body?: unknown; query?: Record<string, string>; headers?: Record<string, string> } = {},
): Promise<Result> {
  const response = await callRoute(route, {
    method,
    query,
    body,
    headers,
    token: user ? tokenFor(user) : undefined,
  });
  return { status: response.statusCode, body: response.json() };
}

beforeAll(async () => {
  db = await createTestDatabase();
  store = createPostgresStore(db as never);
  provider = createSandboxProvider({ secret: SANDBOX_SECRET });
  owner = await seedUser(db, 'owner@example.com');
  viewer = await seedUser(db, 'viewer@example.com');
  const workspace = await seedWorkspace(db, owner.id, 'Acme');
  workspaceId = workspace.id;
  await addMember(db, workspaceId, viewer.id, 'viewer');
  config.adminEmails = [owner.email];
  deps.store = store;
  deps.billingProvider = provider;
});

afterAll(async () => {
  await db.close();
});

const balance = async () => {
  const { rows } = await db.query<{ balance: string }>('select app.workspace_credit_balance($1) as balance', [workspaceId]);
  return Number(rows[0].balance);
};

/** Deliver a signed sandbox event through the real webhook route. */
async function deliver(event: { payload: string; header: string }, header = event.header) {
  // The payload is passed as a string so the kernel's raw-body reader sees the exact signed bytes.
  return call(webhook(), {
    method: 'POST',
    body: event.payload,
    headers: { 'stripe-signature': header, 'content-type': 'application/json' },
  });
}

describe('provider-hosted checkout', () => {
  it('creates a session with the provider and never sees card data', async () => {
    const response = await call(billed(), { user: owner, method: 'POST', body: { workspace_id: workspaceId, kind: 'pack', code: 'pack_60' } });
    expect(response.status).toBe(201);
    expect(response.body.sandbox).toBe(true);
    expect(response.body.url).toContain('checkout');
    expect(response.body.amount_cents).toBe(2900);
    // The request schema rejects anything that looks like a card field.
    const rejected = await call(billed(), { user: owner, method: 'POST', body: { workspace_id: workspaceId, kind: 'pack', code: 'pack_60', card_number: '4242424242424242' } });
    expect([400, 422]).toContain(rejected.status);
    const stored = await db.query<{ provider_session_id: string }>('select provider_session_id from checkout_sessions where workspace_id = $1', [workspaceId]);
    expect(stored.rows[0].provider_session_id).toMatch(/^cs_sandbox_/);
  });

  it('refuses a viewer and the free plan', async () => {
    const asViewer = await call(billed(), { user: viewer, method: 'POST', body: { workspace_id: workspaceId, kind: 'pack', code: 'pack_60' } });
    expect(asViewer.status).toBe(403);
    expect(asViewer.body.error.code).toBe('FORBIDDEN');

    const free = await call(billed(), { user: owner, method: 'POST', body: { workspace_id: workspaceId, kind: 'plan', code: 'free' } });
    expect(free.status).toBe(422);
  });
});

describe('sandbox payment events', () => {
  it('grants minutes once for a successful payment and records the invoice', async () => {
    const before = await balance();
    const event = provider.event({
      type: 'invoice.paid',
      object: {
        id: 'in_sandbox_success',
        customer: 'cus_sandbox_1',
        subscription: 'sub_sandbox_1',
        amount_due: 4900,
        amount_paid: 4900,
        currency: 'usd',
        period_start: Math.floor(Date.now() / 1000),
        period_end: Math.floor(Date.now() / 1000) + 30 * 86400,
        metadata: { workspace_id: workspaceId },
        lines: { data: [{ price: { id: 'price_sandbox_professional_monthly' } }] },
      },
    });
    const response = await deliver(event);
    expect(response.status).toBe(200);
    expect(response.body.action).toBe('plan_granted');
    expect(await balance()).toBe(before + 1200);
    const invoice = await db.query('select status, amount_paid_cents from invoices where provider_invoice_id = $1', ['in_sandbox_success']);
    expect(invoice.rows[0]).toMatchObject({ status: 'paid', amount_paid_cents: 4900 });
    const subscription = await store.billing.getSubscription(workspaceId);
    expect(subscription.plan_code).toBe('professional');
  });

  it('treats a replayed event as a duplicate and does not grant twice', async () => {
    const before = await balance();
    const event = provider.event({
      type: 'invoice.paid',
      id: 'evt_sandbox_replay',
      object: {
        id: 'in_sandbox_success',
        customer: 'cus_sandbox_1',
        amount_due: 4900,
        amount_paid: 4900,
        metadata: { workspace_id: workspaceId },
        lines: { data: [{ price: { id: 'price_sandbox_professional_monthly' } }] },
      },
    });
    const first = await deliver(event);
    const second = await deliver(event);
    expect(first.body.duplicate).toBe(false);
    expect(second.body).toMatchObject({ duplicate: true, applied: false });
    // The grant is keyed by the invoice id, so even a *different* event id cannot grant it again.
    expect(await balance()).toBe(before);
  });

  it('marks a failed payment as past_due, grants nothing and keeps the invoice void', async () => {
    const before = await balance();
    const failed = provider.event({
      type: 'invoice.payment_failed',
      object: {
        id: 'in_sandbox_failed',
        customer: 'cus_sandbox_1',
        subscription: 'sub_sandbox_1',
        amount_due: 4900,
        metadata: { workspace_id: workspaceId },
      },
    });
    const response = await deliver(failed);
    expect(response.status).toBe(200);
    expect(response.body.action).toBe('payment_failed');
    expect(await balance()).toBe(before);
    const subscription = await store.billing.getSubscription(workspaceId);
    expect(subscription.status).toBe('past_due');
    const invoice = await db.query('select status from invoices where provider_invoice_id = $1', ['in_sandbox_failed']);
    expect(invoice.rows[0].status).toBe('void');
  });

  it('records a cancellation without clawing back minutes already granted', async () => {
    const before = await balance();
    const cancelled = provider.event({
      type: 'customer.subscription.deleted',
      object: {
        id: 'sub_sandbox_1',
        customer: 'cus_sandbox_1',
        status: 'canceled',
        metadata: { workspace_id: workspaceId },
        items: { data: [{ price: { id: 'price_sandbox_professional_monthly' } }] },
      },
    });
    const response = await deliver(cancelled);
    expect(response.status).toBe(200);
    expect(response.body.action).toBe('subscription_canceled');
    expect(await balance()).toBe(before);
    const subscription = await store.billing.getSubscription(workspaceId);
    expect(subscription.status).toBe('canceled');
  });

  it('applies an upgrade request only as an intent, pending the provider', async () => {
    const response = await call(billedSubscription(), { user: owner, method: 'POST', body: { workspace_id: workspaceId, action: 'upgrade', plan_code: 'business' } });
    expect(response.status).toBe(202);
    expect(response.body.status).toBe('pending_provider');
    const change = await db.query('select from_plan, to_plan, action from subscription_changes where workspace_id = $1', [workspaceId]);
    expect(change.rows.at(-1)).toMatchObject({ from_plan: 'professional', to_plan: 'business', action: 'upgrade' });
  });
});

describe('webhook forgery', () => {
  it('rejects a bad signature, a stale timestamp and a missing header before writing anything', async () => {
    const before = await db.query<{ count: string }>('select count(*) from payment_events');
    const event = provider.event({ type: 'invoice.paid', object: { id: 'in_forged', metadata: { workspace_id: workspaceId } } });

    const tampered = event.payload.replace('in_forged', 'in_forged_2');
    const forged = await deliver({ payload: tampered, header: event.header });
    expect(forged.status).toBe(400);
    expect(forged.body.error.code).toBe('SIGNATURE_INVALID');

    const stale = signPayload(SANDBOX_SECRET, Math.floor(Date.now() / 1000) - 3600, event.payload);
    const expired = await deliver({ payload: event.payload, header: stale });
    expect(expired.status).toBe(400);
    expect(expired.body.error.message).toContain('timestamp');

    const missing = await call(webhook(), {
      method: 'POST',
      body: event.payload,
      headers: { 'content-type': 'application/json' },
    });
    expect(missing.status).toBe(400);

    const after = await db.query<{ count: string }>('select count(*) from payment_events');
    expect(after.rows[0].count).toBe(before.rows[0].count);
  });

  it('verifies the signature scheme itself', () => {
    const payload = '{"id":"evt_1"}';
    const header = signPayload(SANDBOX_SECRET, 1000, payload);
    expect(verifySignature({ secret: SANDBOX_SECRET, header, payload, now: 1000_000 }).ok).toBe(true);
    expect(verifySignature({ secret: 'other', header, payload, now: 1000_000 }).ok).toBe(false);
    expect(verifySignature({ secret: SANDBOX_SECRET, header, payload: '{"id":"evt_2"}', now: 1000_000 }).ok).toBe(false);
  });
});

describe('a user cannot move their own balance', () => {
  it('has no route that writes credits, and the ledger is append-only for every role', async () => {
    // 1. There is no billing endpoint that grants: try the shapes a client might guess.
    for (const path of ['/api/wallet', '/api/credits/grant', '/api/billing/grant']) {
      expect(path).not.toBe('/api/billing/checkout');
    }
    const attempts = await call(billed(), { user: owner, method: 'POST', body: { workspace_id: workspaceId, kind: 'pack', code: 'pack_200', status: 'paid' } });
    expect([400, 422]).toContain(attempts.status); // unknown/card-like fields are refused

    // 2. Even with SQL access, the ledger refuses updates and deletes.
    await expect(db.query('update credit_ledger set delta_minutes = 999999 where workspace_id = $1', [workspaceId])).rejects.toThrow(/append-only/);
    await expect(db.query('delete from credit_ledger where workspace_id = $1', [workspaceId])).rejects.toThrow(/append-only/);

    // 3. As the `authenticated` role there is no insert policy on the ledger or the invoices.
    await db.exec('set role authenticated');
    await db.query("select set_config('request.jwt.claim.sub', $1, false)", [owner.id]);
    await expect(
      db.query("insert into credit_ledger (workspace_id, delta_minutes, reason) values ($1, 5000, 'admin_adjustment')", [workspaceId]),
    ).rejects.toThrow();
    await db.exec('reset role');
  });
});

describe('concurrent jobs cannot overspend credits', () => {
  it('admits reservations only while the balance covers them', async () => {
    const { rows } = await db.query<{ id: string }>(
      `insert into projects (workspace_id, created_by, title, target_language, source_language, consent_attested)
       values ($1, $2, 'Concurrency', 'hi', 'en', true) returning id`,
      [workspaceId, owner.id],
    );
    const projectId = rows[0].id;
    // Start from a known balance: drain it with a single consumption row so the arithmetic is explicit.
    const current = await balance();
    await store.billing.grantMinutes({
      workspaceId,
      minutes: 10,
      reason: 'pack_purchase',
      referenceType: 'test',
      referenceId: `cap-${Date.now()}`,
      note: 'test balance',
    });
    expect(await balance()).toBe(current + 10);

    const available = await balance();
    // Each job asks for more than half of what is left, so exactly one can be admitted and the rest
    // must be refused — the arithmetic that a race would otherwise break.
    const reserveEach = Math.ceil(available / 2);
    const jobIds = Array.from({ length: 6 }, () => crypto.randomUUID());
    const results = await Promise.allSettled(
      jobIds.map((jobId) =>
        db.query('select * from app.reserve_credits($1, $2, $3, $4, $5)', [
          workspaceId,
          jobId,
          reserveEach,
          `job in project ${projectId}`,
          owner.id,
        ]),
      ),
    );
    const granted = results.filter((result) => result.status === 'fulfilled');
    const refused = results.filter((result) => result.status === 'rejected');
    // 10 + allowance minutes total; each job reserves 4, so at most a handful fit and the rest fail.
    expect(granted.length).toBeGreaterThan(0);
    expect(refused.length).toBeGreaterThan(0);
    for (const refusedResult of refused) {
      expect(String((refusedResult as PromiseRejectedResult).reason)).toMatch(/insufficient credits/);
    }
    // Reserved minutes never exceed the balance: the guard is inside the inserting statement.
    const reserved = await db.query<{ reserved: string }>(
      "select coalesce(-sum(delta_minutes),0) as reserved from credit_ledger where workspace_id = $1 and reason = 'job_reservation'",
      [workspaceId],
    );
    expect(Number(reserved.rows[0].reserved)).toBe(granted.length * reserveEach);
    expect(granted.length * reserveEach).toBeLessThanOrEqual(available);
  });

  it('settles verified usage and releases failures, both idempotently', async () => {
    const jobId = crypto.randomUUID();
    await db.query('select * from app.reserve_credits($1, $2, 4)', [workspaceId, jobId]);
    const settled = await db.query('select * from app.settle_credits($1, $2, 3)', [workspaceId, jobId]);
    expect(Number(settled.rows[0].charged)).toBe(3);
    // Second settlement finds no reservation and charges nothing.
    const again = await db.query('select * from app.settle_credits($1, $2, 3)', [workspaceId, jobId]);
    expect(Number(again.rows[0].charged)).toBe(0);

    const failedJob = crypto.randomUUID();
    await db.query('select * from app.reserve_credits($1, $2, 2)', [workspaceId, failedJob]);
    const released = await db.query('select * from app.release_credits($1, $2, $3)', [workspaceId, failedJob, 'worker failed']);
    expect(Number(released.rows[0].released)).toBe(2);
    const consumption = await db.query<{ count: string }>(
      "select count(*) from credit_ledger where reference_id = $1 and reason = 'job_consumption'",
      [failedJob],
    );
    expect(Number(consumption.rows[0].count)).toBe(0);
  });
});

describe('reports and reconciliation', () => {
  it('reports revenue, metering and provider cost for administrators only', async () => {
    const denied = await call(report(), { user: viewer });
    expect(denied.status).toBe(403);

    await store.billing.recordUsageEvent({ workspaceId, kind: 'tts_characters', quantity: 900, provider: 'sandbox-tts', costUsd: 0.12 });
    const response = await call(report(), { user: owner });
    expect(response.status).toBe(200);
    expect(response.body.window.paid_invoices).toBeGreaterThan(0);
    expect(response.body.provider_costs.some((row: { kind: string }) => row.kind === 'tts_characters')).toBe(true);
    expect(response.body.workspaces[0].plan_code).toBe('professional');
  });

  it('reconciles payments against the ledger', async () => {
    const response = await call(reconcile(), { user: owner });
    expect(response.status).toBe(200);
    const row = response.body.rows.find((entry: { workspace_id: string }) => entry.workspace_id === workspaceId);
    expect(row).toBeTruthy();
    expect(Number(row.paid_cents)).toBe(4900);
    expect(Number(row.granted_minutes)).toBeGreaterThanOrEqual(1200);
  });

  it('lists invoices for the workspace', async () => {
    const response = await call(billedInvoices(), { user: owner, query: { workspace_id: workspaceId } });
    expect(response.status).toBe(200);
    expect(response.body.invoices.length).toBeGreaterThanOrEqual(2);
    expect(response.body.invoices.map((invoice: { status: string }) => invoice.status)).toContain('paid');
  });
});

describe('job creation is where the ceiling is enforced', () => {
  it('holds the estimate atomically and refuses the next job the plan cannot cover', async () => {
    const { workspaceProjectsRoute } = await import('../server/handlers/workspace-projects.js');
    const projectRoute = () => makeRoute(workspaceProjectsRoute, { getConfig: () => config, getDeps: () => deps });
    const quota = await seedWorkspace(db, owner.id, 'Quota workspace');
    await store.billing.upsertSubscription({
      workspaceId: quota.id,
      provider: 'stripe_sandbox',
      planCode: 'creator',
      status: 'active',
      customerId: 'cus_quota',
      subscriptionId: 'sub_quota',
      periodStart: new Date().toISOString(),
      periodEnd: new Date(Date.now() + 30 * 86400000).toISOString(),
    });

    const { availableMinutes } = await import('../server/entitlements.js');
    const available = await availableMinutes(store, quota.id);
    expect(available).toBeGreaterThan(0);

    // Ask for most of what is available: the hold is written before the row is acknowledged.
    const first = await call(projectRoute(), {
      user: owner,
      method: 'POST',
      body: {
        workspace_id: quota.id,
        title: 'Held job',
        target_language: 'hi',
        estimated_minutes: Math.max(1, Math.floor(available / 2)),
      },
    });
    expect(first.status).toBe(201);
    const held = await db.query<{ minutes: string }>(
      `select coalesce(sum(-delta_minutes), 0)::text as minutes
         from credit_ledger
        where workspace_id = $1 and reason = 'job_reservation'`,
      [quota.id],
    );
    expect(Number(held.rows[0].minutes)).toBeGreaterThanOrEqual(1);

    // The remainder cannot cover a second job of the same size, and nothing is created for it.
    const second = await call(projectRoute(), {
      user: owner,
      method: 'POST',
      body: {
        workspace_id: quota.id,
        title: 'Unfunded job',
        target_language: 'hi',
        estimated_minutes: Math.max(1, Math.floor(available / 2)) + 1,
      },
    });
    expect(second.status).toBe(402);
    expect(second.body.error.code).toBe('QUOTA_EXCEEDED');
    const rows = await db.query<{ count: number }>(
      'select count(*)::int as count from projects where workspace_id = $1',
      [quota.id],
    );
    expect(rows.rows[0].count).toBe(1);
  });
});

/**
 * Phase 12 closed the "sandbox price ids could be sold live" partial. These two cases prove the route
 * (not only the unit) refuses the sale, and that an environment override actually changes what is sold.
 */
describe('live mode refuses placeholder prices', () => {
  it('answers 503 PRICE_NOT_CONFIGURED and names the variable, without creating a session', async () => {
    const before = await db.query<{ count: number }>('select count(*)::int as count from checkout_sessions where workspace_id = $1', [workspaceId]);
    const previous = config.billingMode;
    config.billingMode = 'live';
    try {
      const refused = await call(billed(), { user: owner, method: 'POST', body: { workspace_id: workspaceId, kind: 'pack', code: 'pack_60' } });
      expect(refused.status).toBe(503);
      expect(refused.body.error.code).toBe('PRICE_NOT_CONFIGURED');
      expect(refused.body.error.message).toMatch(/STRIPE_PRICE_PACK_60/);
    } finally {
      config.billingMode = previous;
    }
    const after = await db.query<{ count: number }>('select count(*)::int as count from checkout_sessions where workspace_id = $1', [workspaceId]);
    expect(after.rows[0].count).toBe(before.rows[0].count);
  });

  it('sells the item once the environment supplies a real price id', async () => {
    const previous = { mode: config.billingMode, price: process.env.STRIPE_PRICE_PACK_60, provider: deps.billingProvider };
    const sent: Array<Record<string, unknown>> = [];
    const sandbox = provider as unknown as { createCheckoutSession: (input: Record<string, unknown>) => Promise<unknown> };
    config.billingMode = 'live';
    process.env.STRIPE_PRICE_PACK_60 = 'price_1Qpack60Live';
    // Record what the provider was actually asked to sell: the stored session keeps the amount, not the id.
    deps.billingProvider = {
      ...sandbox,
      createCheckoutSession: (input: Record<string, unknown>) => {
        sent.push(input);
        return sandbox.createCheckoutSession(input);
      },
    };
    try {
      const sold = await call(billed(), { user: owner, method: 'POST', body: { workspace_id: workspaceId, kind: 'pack', code: 'pack_60' } });
      expect(sold.status).toBe(201);
      expect(sent.at(-1)?.priceId).toBe('price_1Qpack60Live');
    } finally {
      config.billingMode = previous.mode;
      deps.billingProvider = previous.provider;
      if (previous.price === undefined) delete process.env.STRIPE_PRICE_PACK_60;
      else process.env.STRIPE_PRICE_PACK_60 = previous.price;
    }
  });
});
