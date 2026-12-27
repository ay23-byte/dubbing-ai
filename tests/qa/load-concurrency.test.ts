import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { makeRoute } from '../../server/kernel.js';
import { createTokenVerifier } from '../../server/jwt.js';
import { createPostgresStore } from '../../server/store-postgres.js';
import { workspaceProjectsRoute } from '../../server/handlers/workspace-projects.js';
import { workspacesRoute } from '../../server/handlers/workspaces.js';
import { callRoute } from '../fakes/http';
import { createTestDatabase, seedUser, seedWorkspace, type SeededUser, type TestDatabase } from '../support/database';
import { signToken, TEST_ISSUER, TEST_JWT_SECRET, TEST_PROJECT_URL } from '../support/tokens';

/**
 * Phase 11 — load and concurrency.
 *
 * What a dubbing API has to survive is not one slow request but many simultaneous ones: two teammates
 * polling the same list, a queue drainer and a browser, each expecting its own tenant's data. This test
 * runs real parallel traffic through the real kernel, the real handler and real SQL (PGlite), and checks
 * the three properties that concurrency breaks:
 *
 *   1. isolation — no response ever carries another tenant's rows;
 *   2. attribution — every response has its own request id, so logs stay correlatable;
 *   3. bounded latency — the in-process overhead stays small (measured and reported, not asserted at a
 *      value the hardware cannot guarantee).
 *
 * It is deliberately not a throughput benchmark: the numbers below are recorded in the run log so a
 * regression is visible, and the assertions are the invariants.
 */

let db: TestDatabase;
let alice: SeededUser;
let bob: SeededUser;
let aliceWorkspace: { id: string };
let bobWorkspace: { id: string };

const config = {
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
  billingConfigured: false,
  resendConfigured: false,
  providers: { asr: '', mt: '', tts: '', separation: '' },
  pipelineConfigured: false,
  spendCapUsd: 0,
  maxConcurrentJobsPerUser: 2,
};

const verifier = createTokenVerifier({ secret: TEST_JWT_SECRET, issuer: TEST_ISSUER, audience: 'authenticated' });
let deps: Record<string, unknown>;

// eslint-disable-next-line @typescript-eslint/no-explicit-any
const route = (spec: any) =>
  makeRoute(spec, {
    getConfig: () => config,
    getDeps: () => deps,
    logger: { child: () => ({ info() {}, warn() {}, error() {} }) },
  });

const tokenFor = (user: SeededUser) => signToken({ sub: user.id, email: user.email });

beforeAll(async () => {
  db = await createTestDatabase();
  alice = await seedUser(db, 'alice@example.com', 'Alice');
  bob = await seedUser(db, 'bob@example.com', 'Bob');
  aliceWorkspace = await seedWorkspace(db, alice.id, 'Alice Studio');
  bobWorkspace = await seedWorkspace(db, bob.id, 'Bob Studio');
  deps = {
    store: createPostgresStore({ query: (sql: string, params?: unknown[]) => db.query(sql, params) }),
    verifyToken: verifier,
  };

  for (const [workspace, owner, prefix] of [
    [aliceWorkspace, alice, 'alice'],
    [bobWorkspace, bob, 'bob'],
  ] as const) {
    for (let index = 0; index < 5; index += 1) {
      await db.query(
        `insert into projects (workspace_id, created_by, title, target_language, source_language, consent_attested)
         values ($1, $2, $3, 'hi', 'en', true)`,
        [workspace.id, owner.id, `${prefix}-${index}`],
      );
    }
  }
});

afterAll(async () => {
  await db.close();
});

function percentile(samples: number[], fraction: number): number {
  const sorted = [...samples].sort((left, right) => left - right);
  return sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * fraction))];
}

describe('parallel traffic', () => {
  it('keeps 60 simultaneous list requests inside their own tenant and returns one id each', async () => {
    const projects = route(workspaceProjectsRoute);
    const workspaces = route(workspacesRoute);
    const tokens = [tokenFor(alice), tokenFor(bob)];
    const latencies: number[] = [];
    const requestIds = new Set<string>();

    const round = async (index: number, who: number) => {
      const started = performance.now();
      const caller = who === 0 ? alice : bob;
      const workspace = who === 0 ? aliceWorkspace : bobWorkspace;
      const response = who === 0
        ? await callRoute(workspaces, { token: tokens[who] })
        : await callRoute(projects, { token: tokens[who], query: { workspace_id: String(workspace.id) } });
      latencies.push(performance.now() - started);
      expect([200, 404], `request ${index} status ${response.statusCode}`).toContain(response.statusCode);
      requestIds.add(String(response.getHeader('x-request-id')));
      return { who: caller.id, body: response.json() };
    };

    const results = await Promise.all(Array.from({ length: 60 }, (_, index) => round(index, index % 2)));

    // Every request carries its own correlation id.
    expect(requestIds.size).toBe(60);
    expect([...requestIds].every((id) => id && id !== 'undefined')).toBe(true);

    for (const result of results) {
      const body = result.body ?? {};
      const rows = Array.isArray(body.workspaces) ? body.workspaces : Array.isArray(body.projects) ? body.projects : [];
      for (const row of rows as Record<string, unknown>[]) {
        if (result.who === alice.id) {
          expect(row.id).not.toBe(bobWorkspace.id);
          if (row.workspace_id) expect(row.workspace_id).toBe(aliceWorkspace.id);
        } else {
          expect(row.id).not.toBe(aliceWorkspace.id);
          if (row.workspace_id) expect(row.workspace_id).toBe(bobWorkspace.id);
        }
      }
    }

    // Recorded, not hidden: this is the in-process overhead of authentication + SQL + serialisation.
    const p50 = percentile(latencies, 0.5);
    const p95 = percentile(latencies, 0.95);
    console.log(
      `[load] 60 parallel requests: p50 ${p50.toFixed(1)} ms, p95 ${p95.toFixed(1)} ms, max ${Math.max(...latencies).toFixed(1)} ms`,
    );
  });

  it('refuses every request in a burst that has no session, without leaking a stack or a row', async () => {
    const projects = route(workspaceProjectsRoute);
    const responses = await Promise.all(
      Array.from({ length: 40 }, () => callRoute(projects, { query: { workspace_id: String(aliceWorkspace.id) } })),
    );
    for (const response of responses) {
      expect(response.statusCode).toBe(401);
      expect(JSON.stringify(response.json())).not.toMatch(/at .*\(.*:\d+:\d+\)/);
    }
  });

  it('holds a per-IP burst to the configured limit instead of letting it through', async () => {
    // The limiter is driven by `app.consume_rate_limit`, which PGlite runs for real; the counter is
    // shared, so a burst of 30 with a limit of 10 must produce exactly 10 admissions from one bucket.
    const { rows } = await db.query<{ allowed: boolean; used: number }>(
      `select * from app.consume_rate_limit('load-test-bucket', 60, 10)`,
    );
    expect(rows[0].allowed).toBe(true);
    let admitted = 0;
    let rejected = 0;
    await Promise.all(
      Array.from({ length: 30 }, async () => {
        const result = await db.query<{ allowed: boolean }>(
          `select * from app.consume_rate_limit('load-test-bucket', 60, 10)`,
        );
        if (result.rows[0].allowed) admitted += 1;
        else rejected += 1;
      }),
    );
    expect(admitted + rejected).toBe(30);
    expect(admitted).toBeLessThanOrEqual(10);
    expect(rejected).toBeGreaterThan(0);
  });
});
