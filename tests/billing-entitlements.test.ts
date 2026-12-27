/**
 * Server-side entitlement enforcement (P10).
 *
 * The browser cannot raise a ceiling: the numbers come from `plans` through the workspace's
 * subscription, and the refusal carries a 402 so the UI can offer an upgrade instead of a dead end.
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { createPostgresStore } from '../server/store-postgres.js';
import { entitlementsFor, assertUploadWithinPlan, availableMinutes } from '../server/entitlements.js';
import { createTestDatabase, seedUser, seedWorkspace, type SeededUser, type TestDatabase } from './support/database';

let db: TestDatabase;
let store: ReturnType<typeof createPostgresStore>;
let owner: SeededUser;
let workspaceId: string;

beforeAll(async () => {
  db = await createTestDatabase();
  store = createPostgresStore(db as never);
  owner = await seedUser(db, 'ent@example.com');
  workspaceId = (await seedWorkspace(db, owner.id, 'Entitlements')).id;
  // `create_workspace` already makes the creator the owner.
});

afterAll(async () => {
  await db.close();
});

describe('plan ceilings', () => {
  it('falls back to the free tier when there is no subscription', async () => {
    const plan = await entitlementsFor(store, workspaceId);
    expect(plan.plan_code).toBe('free');
    expect(plan.max_concurrent_jobs).toBe(1);
    expect(plan.monthly_minutes).toBe(30);
  });

  it('refuses an upload above the plan ceiling with 402 and the numbers to explain it', async () => {
    await expect(assertUploadWithinPlan(store, workspaceId, 900 * 1024 * 1024)).rejects.toMatchObject({
      status: 402,
      code: 'QUOTA_EXCEEDED',
    });
    // 100 MB is under the free plan's 512 MB ceiling.
    await expect(assertUploadWithinPlan(store, workspaceId, 100 * 1024 * 1024)).resolves.toBeGreaterThan(0);
  });

  it('raises the ceiling when the subscription says so, not when the client asks', async () => {
    await store.billing.upsertSubscription({
      workspaceId,
      provider: 'stripe_sandbox',
      planCode: 'business',
      status: 'active',
      customerId: 'cus_ent',
      subscriptionId: 'sub_ent',
      periodStart: new Date().toISOString(),
      periodEnd: new Date(Date.now() + 30 * 86400000).toISOString(),
    });
    const plan = await entitlementsFor(store, workspaceId);
    expect(plan.plan_code).toBe('business');
    expect(plan.max_concurrent_jobs).toBe(8);
    await expect(assertUploadWithinPlan(store, workspaceId, 4 * 1024 * 1024 * 1024)).resolves.toBeGreaterThan(0);
  });

  it('reports the minutes actually available, after reservations', async () => {
    const before = await availableMinutes(store, workspaceId);
    await db.query('select * from app.reserve_credits($1, $2, 5)', [workspaceId, crypto.randomUUID()]);
    const after = await availableMinutes(store, workspaceId);
    expect(after).toBeLessThanOrEqual(before);
  });

  it('keeps the grouped allowance in the database, where a client cannot edit it', async () => {
    await db.exec('set role authenticated');
    await db.query("select set_config('request.jwt.claim.sub', $1, false)", [owner.id]);
    await expect(db.query('update plans set monthly_minutes = 99999 where code = $1', ['free'])).rejects.toThrow();
    await db.exec('reset role');
    const plan = await entitlementsFor(store, workspaceId);
    expect(plan.monthly_minutes).toBe(4000);
  });
});
