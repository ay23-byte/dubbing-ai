/**
 * Whole-account data export, against the real migrations and the real SQL.
 *
 * The assertions are about promises, not plumbing:
 *   - a member exports the workspaces they belong to and nothing else;
 *   - a co-member's identity is *not* in the document, and the manifest says why;
 *   - caps truncate loudly (`manifest.truncated` + `X-Export-Truncated`), never silently;
 *   - the response is a non-cacheable attachment, and the request is audited;
 *   - a suspended account cannot export, and nobody can export someone else's data.
 */
import { afterAll, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { createTokenVerifier } from '../server/jwt.js';
import { makeRoute } from '../server/kernel.js';
import { createPostgresStore } from '../server/store-postgres.js';
import { accountExportRoute } from '../server/handlers/account-export.js';
import { EXPORT_FORMAT } from '../server/account-export.js';
import { callRoute } from './fakes/http';
import { addMember, createTestDatabase, seedUser, seedWorkspace, type SeededUser, type TestDatabase } from './support/database';
import { signToken, TEST_ISSUER, TEST_JWT_SECRET, TEST_PROJECT_URL } from './support/tokens';

let db: TestDatabase;
let store: ReturnType<typeof createPostgresStore>;
let alice: SeededUser;
let bob: SeededUser;
let carol: SeededUser;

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
  billingConfigured: false,
  billingMode: 'off',
  adminEmails: [],
  resendConfigured: false,
  providers: { asr: '', mt: '', tts: '', separation: '' },
  pipelineConfigured: false,
  spendCapUsd: 0,
  maxConcurrentJobsPerUser: 2,
};

const deps: Record<string, unknown> = {
  repository: {},
  verifyToken: async (token: string) => {
    const verifier = createTokenVerifier({ secret: TEST_JWT_SECRET, issuer: TEST_ISSUER, audience: 'authenticated' });
    try {
      return await verifier(token);
    } catch {
      return null;
    }
  },
};

const route = () => makeRoute(accountExportRoute, { getConfig: () => config, getDeps: () => deps });
const tokenFor = (user: SeededUser) => signToken({ sub: user.id, email: user.email });

/** The document shape the tests read. It mirrors `server/account-export.js`, so a rename fails here first. */
interface ExportDocument {
  format: string;
  account: { email: string; id: string };
  workspaces: Array<{ name: string }>;
  projects: Array<{ title: string; created_by: string }>;
  media_assets: Array<{ bucket: string; bytes: number }>;
  jobs: Array<{ kind: string; status: string; correlation_id: string }>;
  transcripts: Array<{ text: string }>;
  translations: Array<{ text: string }>;
  subtitles: Array<{ translated_text: string }>;
  manifest: {
    row_counts: Record<string, number>;
    limits: Record<string, number>;
    truncated: Array<{ collection: string; returned: number; cap: number }>;
    omitted: Array<{ data: string; reason: string }>;
  };
}

async function exportAs(user: SeededUser) {
  const response = await callRoute(route(), { method: 'GET', token: tokenFor(user) });
  return { status: response.statusCode, headers: response.headers, body: response.json() as ExportDocument };
}

/** Workspace + project + media + a job + a transcript line + a subtitle, for a given owner. */
async function seedContent(owner: SeededUser, title: string) {
  const workspace = await seedWorkspace(db, owner.id, title);
  const project = await db.query<{ id: number }>(
    `insert into projects (workspace_id, created_by, title, source_language, target_language, consent_attested, consent_attested_at)
     values ($1::uuid, $2::uuid, $3::text, 'en', 'hi', true, now())
     returning id`,
    [workspace.id, owner.id, `${title} project`],
  );
  const projectId = project.rows[0].id;
  await db.query(
    `insert into media_assets (workspace_id, project_id, kind, bucket, object_key, mime_type, bytes, created_by)
     values ($1::uuid, $2::int, 'source', 'media', $1::uuid::text || $3::text, 'video/mp4', 1234, $4::uuid)`,
    [workspace.id, projectId, `/${title}/source.mp4`, owner.id],
  );
  await db.query(
    `insert into dubbing_jobs (workspace_id, project_id, created_by, kind, status, stage, correlation_id, payload)
     values ($1::uuid, $2::int, $3::uuid, 'dub', 'succeeded', 'render', 'corr-test', '{"internal":"secret"}'::jsonb)`,
    [workspace.id, projectId, owner.id],
  );
  await db.query(
    `insert into transcript_segments (project_id, sequence, start_ms, end_ms, text, language)
     values ($1::int, 0, 0, 1200, 'the source line', 'en')`,
    [projectId],
  );
  await db.query(
    `insert into subtitles (project_id, sequence, start_ms, end_ms, language, source_text, translated_text)
     values ($1::int, 0, 0, 1200, 'hi', 'the source line', 'translated line')`,
    [projectId],
  );
  return { workspaceId: workspace.id, projectId };
}

beforeAll(async () => {
  db = await createTestDatabase();
  store = createPostgresStore(db as never);
  deps.store = store;
  alice = await seedUser(db, 'alice@example.com', 'Alice');
  bob = await seedUser(db, 'bob@example.com', 'Bob');
  carol = await seedUser(db, 'carol@example.com', 'Carol');
  await seedContent(alice, 'Alice Studio');
  await seedContent(bob, 'Bob Studio');
  // Alice and Carol share a workspace: Carol's project is visible to Alice, Carol's *identity* is not.
  const shared = await seedWorkspace(db, alice.id, 'Shared Studio');
  await addMember(db, shared.id, carol.id, 'editor');
  await db.query(
    `insert into projects (workspace_id, created_by, title, source_language, target_language)
     values ($1::uuid, $2::uuid, 'Carol project', 'en', 'es')`,
    [shared.id, carol.id],
  );
});

afterAll(async () => {
  await db.close();
});

/**
 * Rate limiting is per user *and per hour*: without this reset, the fifth test would be testing the fourth
 * test's budget. The limits themselves are exercised deliberately at the end of the file.
 */
beforeEach(async () => {
  await db.query("delete from rate_limit_counters where bucket like 'account-export:%'");
});

describe('GET /api/account/export', () => {
  it('returns the account holder’s own data as a non-cacheable attachment', async () => {
    const { status, headers, body } = await exportAs(alice);
    expect(status).toBe(200);
    expect(headers['content-disposition']).toMatch(/^attachment; filename="dubverse-account-\d{4}-\d{2}-\d{2}\.json"$/);
    expect(headers['cache-control']).toMatch(/no-store/);
    expect(headers['x-export-format']).toBe(EXPORT_FORMAT);
    expect(headers['x-export-truncated']).toBe('false');
    expect(body.format).toBe(EXPORT_FORMAT);
    expect(body.account.email).toBe('alice@example.com');
  });

  it('scopes every collection to the workspaces the caller belongs to', async () => {
    const aliceExport = (await exportAs(alice)).body;
    const bobExport = (await exportAs(bob)).body;

    const titles = (doc: ExportDocument) => doc.projects.map((project) => project.title);
    expect(titles(aliceExport).sort()).toEqual(['Alice Studio project', 'Carol project']);
    expect(titles(bobExport)).toEqual(['Bob Studio project']);
    expect(bobExport.workspaces.map((workspace) => workspace.name)).toEqual(['Bob Studio']);

    // Alice's export never contains Bob's rows, and vice versa.
    expect(JSON.stringify(aliceExport)).not.toContain('Bob Studio');
    expect(JSON.stringify(bobExport)).not.toContain('Alice Studio');
  });

  it('includes members’ content but not members’ identities, and says so', async () => {
    const aliceExport = (await exportAs(alice)).body;
    const serialised = JSON.stringify(aliceExport);

    // Carol's project is in Alice's shared workspace, and is exported with its author id.
    expect(aliceExport.projects.some((project) => project.title === 'Carol project')).toBe(true);
    // Carol's email is not.
    expect(serialised).not.toContain('carol@example.com');
    const omitted = aliceExport.manifest.omitted;
    expect(omitted.some((entry) => /other members/.test(entry.data))).toBe(true);
  });

  it('exports transcripts, subtitles, media and jobs, but never job payloads', async () => {
    const body = (await exportAs(alice)).body;
    expect(body.transcripts.length).toBeGreaterThan(0);
    expect(body.transcripts[0].text).toBe('the source line');
    expect(body.subtitles[0].translated_text).toBe('translated line');
    expect(body.media_assets[0]).toMatchObject({ bucket: 'media', bytes: 1234 });
    expect(body.jobs[0]).toMatchObject({ kind: 'dub', status: 'succeeded', correlation_id: 'corr-test' });
    // The internal payload is machinery, not personal data, and is not in the row at all.
    expect(JSON.stringify(body.jobs)).not.toContain('internal');
  });

  it('reports what it counted', async () => {
    const body = (await exportAs(alice)).body;
    const counts = body.manifest.row_counts;
    expect(counts.projects).toBe(body.projects.length);
    expect(counts.transcripts).toBe(body.transcripts.length);
    expect(body.manifest.limits.projects).toBe(1000);
  });

  it('audits the export', async () => {
    const { rows } = await db.query<{ action: string; metadata: { row_counts: Record<string, number> } }>(
      "select action, metadata from audit_logs where actor_id = $1 and action = 'account.exported' order by id desc limit 1",
      [alice.id],
    );
    expect(rows[0].action).toBe('account.exported');
    expect(rows[0].metadata.row_counts.projects).toBeGreaterThan(0);
  });

  it('refuses an anonymous caller', async () => {
    const response = await callRoute(route(), { method: 'GET' });
    expect(response.statusCode).toBe(401);
  });

  it('cannot be pointed at someone else: the route reads only the token', async () => {
    // There is no query parameter or body that names a user; a request that tries is simply Alice's export.
    const response = await callRoute(route(), {
      method: 'GET',
      token: tokenFor(alice),
      query: { user_id: bob.id, email: 'bob@example.com' },
    });
    expect(response.statusCode).toBe(200);
    expect((response.json() as { account: { email: string } }).account.email).toBe('alice@example.com');
  });

  it('refuses an account that has requested deletion', async () => {
    // The schema's non-active states are `deletion_requested` and `deleted`; both must stop an export, because
    // an export is a read of personal data and the deletion request is the person's revocation of it.
    await db.query("update profiles set status = 'deletion_requested' where id = $1", [carol.id]);
    try {
      const response = await callRoute(route(), { method: 'GET', token: tokenFor(carol) });
      expect([401, 403]).toContain(response.statusCode);
    } finally {
      await db.query("update profiles set status = 'active' where id = $1", [carol.id]);
    }
  });

  it('truncates loudly when a collection exceeds its cap', async () => {
    const previous = deps.store;
    deps.store = createPostgresStore(db as never);
    // The limits are module constants; this test drives the collector directly with a tiny cap, which is the
    // same code path the route uses.
    const document = await store.account.collect(alice.id, { limits: { projects: 1 } });
    expect(document!.projects).toHaveLength(1);
    expect(document!.manifest.truncated).toContainEqual({ collection: 'projects', returned: 1, cap: 1 });
    deps.store = previous;
  });
});

describe('the export request is rate limited', () => {
  afterAll(async () => {
    await db.query("delete from rate_limit_counters where bucket like 'account-export%'");
  });

  it('answers 429 after three exports in an hour', async () => {
    const statuses: number[] = [];
    for (let attempt = 0; attempt < 5; attempt += 1) {
      const response = await callRoute(route(), { method: 'GET', token: tokenFor(bob) });
      statuses.push(response.statusCode);
    }
    expect(statuses.slice(0, 3).every((status) => status === 200)).toBe(true);
    expect(statuses.at(-1)).toBe(429);
  });
});
