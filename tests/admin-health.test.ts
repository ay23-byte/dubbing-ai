/**
 * Phase 12: the administrative health endpoint, against the real migrations and the real store.
 *
 * What these tests are for: an operator dashboard is only useful if its numbers are true *and* if it
 * cannot be read by anyone else. So the assertions cover both halves — the arithmetic (queue depth,
 * oldest waiting job, 24-hour windows, stale heartbeats, spend, storage) and the boundary (403 for a
 * non-admin, 403 when the admin list is empty, 503 when the store is not wired).
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { makeRoute } from '../server/kernel.js';
import { createPostgresStore } from '../server/store-postgres.js';
import { adminHealthRoute, adminUsageRoute } from '../server/handlers/admin-health.js';
import { createTokenVerifier } from '../server/jwt.js';
import { callRoute } from './fakes/http.js';
import { createTestDatabase, seedUser, seedWorkspace, type SeededUser, type TestDatabase } from './support/database.js';
import { signToken, TEST_ISSUER, TEST_JWT_SECRET, TEST_PROJECT_URL } from './support/tokens.js';

let db: TestDatabase;
let store: ReturnType<typeof createPostgresStore>;
let admin: SeededUser;
let member: SeededUser;
let workspaceId: string;
let projectId: number;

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
  adminEmails: [],
  resendConfigured: false,
  providers: { asr: 'faster_whisper', mt: 'local_nllb', tts: 'kokoro', separation: '' },
  pipelineConfigured: true,
  spendCapUsd: 25,
  maxConcurrentJobsPerUser: 2,
};

const deps: Record<string, unknown> = {
  verifyToken: async (token: string) => {
    const verifier = createTokenVerifier({ secret: TEST_JWT_SECRET, issuer: TEST_ISSUER, audience: 'authenticated' });
    try {
      return await verifier(token);
    } catch {
      return null;
    }
  },
};

const health = () => makeRoute(adminHealthRoute, { getConfig: () => config, getDeps: () => deps });
const usage = () => makeRoute(adminUsageRoute, { getConfig: () => config, getDeps: () => deps });

/**
 * The payloads this suite reads. They mirror `server/handlers/admin-health.js` and are the only place the
 * test asserts a shape; the route validates its own response with Zod, so a drift here is a test failure
 * rather than a runtime surprise.
 */
interface HealthBody {
  as_of: string;
  jobs: Record<string, number>;
  queue: { oldest_queued_seconds: number; queued_stuck: number; healthy: boolean };
  failures: { failed_last_24h: number; dead_lettered: number; dead_letters_open: number };
  throughput: { succeeded_last_24h: number; mean_job_seconds: number; worst_job_seconds: number };
  workers: {
    registered: number;
    live: number;
    stale: number;
    by_pool: Record<string, number>;
    detail: Array<Record<string, unknown>>;
  };
  spend: { last_24h_usd: number; total_usd: number };
  storage: { bytes: number; objects: number; media_bytes: number; artefacts_bytes: number };
  providers: Record<string, unknown>;
}

interface UsageBody {
  window: string;
  rows: Array<Record<string, unknown>>;
}

type Body = HealthBody & UsageBody;

async function call(
  route: ReturnType<typeof makeRoute>,
  { user }: { user?: SeededUser } = {},
): Promise<{ status: number; body: Body }> {
  const response = await callRoute(route, {
    method: 'GET',
    token: user ? signToken({ sub: user.id, email: user.email }) : undefined,
  });
  // `json()` is typed as `any`; this is the single explicit narrowing point in the file.
  return { status: response.statusCode, body: response.json() as Body };
}

/** A job row; only the columns the health queries read are set explicitly. */
async function seedJob(
  status: string,
  { queuedMinutesAgo = 0, finishedSeconds = 60, pool = 'cpu' }: { queuedMinutesAgo?: number; finishedSeconds?: number; pool?: string } = {},
): Promise<string> {
  const inserted = await db.query<{ id: string }>(
    `insert into dubbing_jobs (workspace_id, project_id, created_by, status, pool, correlation_id, payload,
                               next_attempt_at, created_at, updated_at)
     values ($1, $2, $3, $4, $5, gen_random_uuid()::text, '{"filename":"demo.mp4"}'::jsonb,
             now() - ($6 || ' minutes')::interval,
             now() - ($6 || ' minutes')::interval,
             now() - (($6 || ' minutes')::interval) + ($7 || ' seconds')::interval)
     returning id`,
    [workspaceId, projectId, admin.id, status, pool, String(queuedMinutesAgo), String(finishedSeconds)],
  );
  return inserted.rows[0].id;
}

beforeAll(async () => {
  db = await createTestDatabase();
  store = createPostgresStore(db as never);
  admin = await seedUser(db, 'ops@example.com');
  member = await seedUser(db, 'member@example.com');
  const workspace = await seedWorkspace(db, admin.id, 'Ops');
  workspaceId = workspace.id;
  projectId = (
    await db.query<{ id: number }>(
      `insert into projects (workspace_id, created_by, title, source_language, target_language)
       values ($1, $2, 'Ops demo', 'en', 'es') returning id`,
      [workspaceId, admin.id],
    )
  ).rows[0].id;
  config.adminEmails = [admin.email];
  deps.store = store;

  await seedJob('queued', { queuedMinutesAgo: 12 });
  await seedJob('queued', { queuedMinutesAgo: 1 });
  await seedJob('running', { queuedMinutesAgo: 2 });
  await seedJob('succeeded', { queuedMinutesAgo: 30, finishedSeconds: 120 });
  await seedJob('failed', { queuedMinutesAgo: 40 });
  await seedJob('dead_letter', { queuedMinutesAgo: 90 });

  await db.query(
    `insert into dead_letters (job_id, stage, attempts, error_code, error_message)
     select id, 'render', 3, 'FFMPEG_FAILED', 'encoder died' from dubbing_jobs where status = 'dead_letter'`,
  );

  await db.query(
    `insert into worker_registry (worker_id, pool, hostname, capabilities, concurrency, status, heartbeat_at)
     values ('worker-cpu-live', 'cpu', 'cpu-1', array['ffmpeg','asr','tts'], 2, 'running', now() - interval '5 seconds'),
            ('worker-gpu-gone', 'gpu', 'gpu-1', array['ffmpeg','render'], 1, 'running', now() - interval '10 minutes')`,
  );

  await db.query(
    `insert into usage_events (workspace_id, kind, quantity, provider, cost_usd, created_at)
     values ($1, 'tts_characters', 1000, 'kokoro', 0.25, now() - interval '2 hours'),
            ($1, 'asr_seconds', 600, 'faster_whisper', 0.50, now() - interval '26 hours')`,
    [workspaceId],
  );

  await db.query(
    `insert into media_assets (workspace_id, kind, bucket, object_key, bytes)
     values ($1, 'source', 'media', $2, 4096),
            ($1, 'dubbed_video', 'artefacts', $3, 8192)`,
    [workspaceId, `${workspaceId}/source.mp4`, `${workspaceId}/out.mp4`],
  );
});

afterAll(async () => {
  await db.close();
});

describe('GET /api/admin/health', () => {
  it('counts the queue by status and reports the oldest waiting job', async () => {
    const { status, body } = await call(health(), { user: admin });

    expect(status).toBe(200);
    expect(body.jobs.queued).toBe(2);
    expect(body.jobs.running).toBe(1);
    expect(body.jobs.dead_letter).toBe(1);
    // The 12-minute-old job is the head of the queue, so the wait is at least 12 minutes.
    expect(body.queue.oldest_queued_seconds).toBeGreaterThan(11 * 60);
    expect(body.queue.queued_stuck).toBe(1);
    expect(body.queue.healthy).toBe(false);
  });

  it('separates a live worker from a stale heartbeat', async () => {
    const { body } = await call(health(), { user: admin });

    expect(body.workers.registered).toBe(2);
    expect(body.workers.live).toBe(1);
    expect(body.workers.stale).toBe(1);
    expect(body.workers.by_pool).toEqual({ cpu: 1, gpu: 1 });
    const stale = body.workers.detail.find((worker) => worker.worker_id === 'worker-gpu-gone');
    expect(stale?.live).toBe(false);
  });

  it('reports the 24-hour window rather than all time', async () => {
    const { body } = await call(health(), { user: admin });

    expect(body.failures.failed_last_24h).toBe(1); // the dead-letter row is older than 24h in status terms
    expect(body.throughput.succeeded_last_24h).toBe(1);
    expect(body.throughput.mean_job_seconds).toBeGreaterThan(0);
    // Only the 2-hour-old event falls inside the window; the 26-hour-old one does not.
    expect(body.spend.last_24h_usd).toBeCloseTo(0.25, 4);
    expect(body.spend.total_usd).toBeCloseTo(0.75, 4);
  });

  it('reports storage split by bucket', async () => {
    const { body } = await call(health(), { user: admin });

    expect(body.storage.bytes).toBe(12288);
    expect(body.storage.objects).toBe(2);
    expect(body.storage.media_bytes).toBe(4096);
    expect(body.storage.artefacts_bytes).toBe(8192);
  });

  it('says loudly that provider status is configuration, not a probe', async () => {
    const { body } = await call(health(), { user: admin });

    const providers = body.providers;
    expect(providers.configured).toEqual({ asr: 'faster_whisper', mt: 'local_nllb', tts: 'kokoro', separation: 'unconfigured' });
    expect(providers.missing).toEqual(['separation']);
    expect(providers.pipeline_configured).toBe(true);
    expect(providers.spend_cap_usd).toBe(25);
    expect(String(providers.note)).toMatch(/worker \/ready/);
  });

  it('refuses a workspace member who is not a platform administrator', async () => {
    const { status } = await call(health(), { user: member });
    expect(status).toBe(403);
  });

  it('refuses everyone when no administrators are configured', async () => {
    const previous = config.adminEmails;
    config.adminEmails = [];
    try {
      const { status } = await call(health(), { user: admin });
      expect(status).toBe(403);
    } finally {
      config.adminEmails = previous;
    }
  });

  it('answers 503, not a fake zero, when the store is absent', async () => {
    const previous = deps.store;
    deps.store = { verifyToken: deps.verifyToken };
    try {
      const { status } = await call(health(), { user: admin });
      expect(status).toBe(503);
    } finally {
      deps.store = previous;
    }
  });
});

describe('GET /api/admin/usage', () => {
  it('groups the last 24 hours by kind and provider', async () => {
    const { status, body } = await call(usage(), { user: admin });

    expect(status).toBe(200);
    expect(body.window).toBe('24h');
    const rows = body.rows;
    expect(rows).toHaveLength(1);
    expect(rows[0].kind).toBe('tts_characters');
    expect(rows[0].provider).toBe('kokoro');
    expect(Number(rows[0].cost_usd)).toBeCloseTo(0.25, 4);
  });

  it('is administrator-only', async () => {
    const { status } = await call(usage(), { user: member });
    expect(status).toBe(403);
  });
});
