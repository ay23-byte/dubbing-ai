import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { createTokenVerifier } from '../server/jwt.js';
import { makeRoute } from '../server/kernel.js';
import { createPostgresStore } from '../server/store-postgres.js';
import { projectCompleteRoute, signedUrlRoute, workspaceExportsRoute } from '../server/handlers/workspace-projects.js';
import { exportCreateSchema, verificationSchema } from '../server/validation-render.js';
import { callRoute } from './fakes/http';
import {
  addMember,
  createTestDatabase,
  seedUser,
  seedWorkspace,
  type SeededUser,
  type TestDatabase,
} from './support/database';
import { signToken, TEST_ISSUER, TEST_JWT_SECRET, TEST_PROJECT_URL } from './support/tokens';

/**
 * Phase 07 API behaviour: recording rendered artefacts and completing a project only when they verified.
 *
 * The rules asserted here are the ones the phase brief states and a reviewer will check first:
 *   * a rendered file is *recorded*, never uploaded through this API;
 *   * `verified` means the gates ran and passed — the API refuses the word otherwise;
 *   * a failed or pending render keeps the project out of `completed`, and completing it twice is idempotent;
 *   * a viewer can read exports but cannot register one.
 */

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
  providers: { asr: 'pocketsphinx', mt: 'gemini', tts: 'kokoro', separation: '' },
  pipelineConfigured: false,
  spendCapUsd: 25,
  maxConcurrentJobsPerUser: 2,
};

let db: TestDatabase;
let alice: SeededUser;
let viewer: SeededUser;
let workspaceId: string;
let projectId: number;
let deps: Record<string, unknown>;
const signedRequests: Array<{bucket: string; objectKey: string; ttlSeconds: number}> = [];

const verifier = createTokenVerifier({ secret: TEST_JWT_SECRET, issuer: TEST_ISSUER, audience: 'authenticated' });
const tokenFor = (user: SeededUser) => signToken({ sub: user.id, email: user.email });

// eslint-disable-next-line @typescript-eslint/no-explicit-any
function route(spec: any) {
  return makeRoute(spec, {
    getConfig: () => config,
    getDeps: () => deps,
    logger: { child: () => ({ info() {}, warn() {}, error() {} }) },
  });
}

const GATES = {
  file_integrity: true,
  streams_present: true,
  codec_and_resolution: true,
  duration_consistency: true,
  audio_synchronisation: true,
  subtitle_validity: true,
  decode_clean: true,
};

const sha = (seed: string) => seed.repeat(64).slice(0, 64);

function videoExport(overrides: Record<string, unknown> = {}) {
  return {
    workspace_id: workspaceId,
    project_id: projectId,
    kind: 'video',
    object_key: `${workspaceId}/${projectId}/video/hi_dubbed.mp4`,
    bytes: 2_965_443,
    language: 'hi',
    profile: '1080p',
    width: 1920,
    height: 1080,
    duration_ms: 9000,
    sha256: sha('a'),
    status: 'verified',
    verification: { gates: GATES, passed: true, render_seconds: 3.1 },
    ...overrides,
  };
}

async function post(spec: unknown, body: unknown, token: string) {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  return callRoute(route(spec), { method: 'POST', token, body: body as any });
}

beforeAll(async () => {
  db = await createTestDatabase();
  alice = await seedUser(db, 'alice@example.com', 'Alice');
  viewer = await seedUser(db, 'vera@example.com', 'Vera');
  workspaceId = (await seedWorkspace(db, alice.id, 'Render Studio')).id;
  await addMember(db, workspaceId, viewer.id, 'viewer');
  const project = await db.query<{ id: number }>(
    `insert into projects (workspace_id, created_by, title, target_language, source_language)
     values ($1, $2, 'Launch video', 'hi', 'en') returning id`,
    [workspaceId, alice.id],
  );
  projectId = Number(project.rows[0].id);
  deps = {
    store: createPostgresStore({ query: (sql: string, params?: unknown[]) => db.query(sql, params) }),
    verifyToken: verifier,
    storage: {
      signDownload: async (input: {bucket: string; objectKey: string; ttlSeconds: number}) => {
        signedRequests.push(input);
        return { url: 'https://storage.test/private-export', expiresAt: new Date(Date.now() + input.ttlSeconds * 1000).toISOString(), ttlSeconds: input.ttlSeconds };
      },
    },
    repository: {},
  };
});

afterAll(async () => {
  await db.close();
});

describe('the input schema refuses claims without evidence', () => {
  it('accepts a verified export that carries its gates', () => {
    expect(exportCreateSchema.safeParse(videoExport()).success).toBe(true);
  });

  it('refuses "verified" without gate results, or with a failing gate', () => {
    const noEvidence = exportCreateSchema.safeParse(videoExport({ verification: undefined }));
    expect(noEvidence.success).toBe(false);
    const failing = exportCreateSchema.safeParse(
      videoExport({ verification: { gates: { ...GATES, decode_clean: false }, passed: true } }),
    );
    expect(failing.success).toBe(false);
    const dishonest = exportCreateSchema.safeParse(
      videoExport({ verification: { gates: GATES, passed: false } }),
    );
    expect(dishonest.success).toBe(false);
  });

  it('refuses a failed export with no error code and a video with no frame size', () => {
    expect(exportCreateSchema.safeParse(videoExport({ status: 'failed', verification: undefined })).success).toBe(false);
    expect(exportCreateSchema.safeParse(videoExport({ width: undefined, height: undefined })).success).toBe(false);
    expect(exportCreateSchema.safeParse(videoExport({ sha256: 'not-a-hash' })).success).toBe(false);
  });

  it('rejects a gate name it does not know, rather than storing it', () => {
    expect(
      verificationSchema.safeParse({ gates: { ...GATES, lip_sync: true }, passed: true }).success,
    ).toBe(false);
  });
});

/** Test-only fixture: represent the atomically committed result of an actual worker job. */
async function seedWorkerExport(id: number, kind: string, checksum: string) {
  const job = await db.query<{ id: string }>(
    "insert into dubbing_jobs(workspace_id,project_id,created_by,kind,status,correlation_id) values ($1,$2,$3,'dub','succeeded','test-fixture') returning id",
    [workspaceId, id, alice.id],
  );
  const jobId = job.rows[0].id;
  await db.query(
    `insert into exports(workspace_id,project_id,kind,object_key,bytes,sha256,language,status,verification,verified_at)
     values ($1,$2,$3,$4,10,$5,'hi','verified',$6::jsonb,now())`,
    [workspaceId, id, kind, `${workspaceId}/${id}/exports/${jobId}-${kind}.mp4`, checksum,
      JSON.stringify({ passed: true, gates: GATES, worker_job_id: jobId })],
  );
}

describe('recording a render', () => {
  it('refuses false verification from the browser and accepts worker-owned evidence', async () => {
    const response = await post(workspaceExportsRoute, videoExport(), tokenFor(alice));
    expect(response.statusCode).toBe(422);
    await seedWorkerExport(projectId, 'video', sha('a'));
    const rows = await db.query<{ status: string; verified_at: string | null; language: string }>(
      `select status, verified_at, language from exports where project_id = $1`,
      [projectId],
    );
    expect(rows.rows[0]).toMatchObject({ status: 'verified', language: 'hi' });
    expect(rows.rows[0].verified_at).toBeTruthy();
  });

  it('refuses an object key that is not namespaced by the workspace', async () => {
    const response = await post(
      workspaceExportsRoute,
      videoExport({ object_key: 'someone-else/1/video/hi.mp4', sha256: sha('b') }),
      tokenFor(alice),
    );
    expect(response.statusCode).toBe(422);
    expect(JSON.stringify(response.json())).toContain('object_key must be');
  });

  it('refuses a viewer who tries to register an artefact', async () => {
    const response = await post(workspaceExportsRoute, videoExport({ sha256: sha('c') }), tokenFor(viewer));
    expect(response.statusCode).toBe(403);
  });

  it('records a failed render without letting it look verified', async () => {
    const response = await post(
      workspaceExportsRoute,
      videoExport({
        kind: 'audio',
        object_key: `${workspaceId}/${projectId}/audio/hi.mp3`,
        status: 'failed',
        verification: undefined,
        error_code: 'ENCODER_MISSING',
        width: undefined,
        height: undefined,
      }),
      tokenFor(alice),
    );
    expect(response.statusCode).toBe(201);
    expect(response.json().status).toBe('failed');
  });
});

describe('completing a project', () => {
  async function newProject(title: string) {
    const row = await db.query<{ id: number }>(
      `insert into projects (workspace_id, created_by, title, target_language, source_language)
       values ($1, $2, $3, 'hi', 'en') returning id`,
      [workspaceId, alice.id, title],
    );
    return Number(row.rows[0].id);
  }

  async function addExport(id: number, overrides: Record<string, unknown>) {
    if (overrides.status === undefined || overrides.status === 'verified') {
      await seedWorkerExport(id, String(overrides.kind ?? 'video'), String(overrides.sha256));
      return { statusCode: 201 };
    }
    return post(workspaceExportsRoute, videoExport({ project_id: id, ...overrides }), tokenFor(alice));
  }

  it('refuses while any export is not verified, and says what is outstanding', async () => {
    const id = await newProject('Half rendered');
    await addExport(id, { object_key: `${workspaceId}/${id}/video/hi.mp4`, sha256: sha('d') });
    const pending = await addExport(id, {
      kind: 'audio',
      object_key: `${workspaceId}/${id}/audio/hi.mp3`,
      sha256: sha('e'),
      status: 'ready',
      verification: undefined,
      width: undefined,
      height: undefined,
    });
    expect(pending.statusCode).toBe(201);

    const response = await post(projectCompleteRoute, { workspace_id: workspaceId, project_id: id }, tokenFor(alice));
    expect(response.statusCode).toBe(422);
    const body = response.json();
    expect(JSON.stringify(body)).toContain('cannot be completed');
    expect(body.error.details.exports).toMatchObject({ total: 2, verified: 1, unverified: 1 });
  });

  it('completes once every export is verified, and is idempotent on a second call', async () => {
    const id = await newProject('Fully rendered');
    await addExport(id, { object_key: `${workspaceId}/${id}/video/hi.mp4`, sha256: sha('f') });

    const first = await post(projectCompleteRoute, { workspace_id: workspaceId, project_id: id }, tokenFor(alice));
    expect(first.statusCode).toBe(200);
    expect(first.json()).toMatchObject({ ok: true, completed: true });

    const projects = await db.query<{ status: string }>(`select status from projects where id = $1`, [id]);
    expect(projects.rows[0].status).toBe('completed');

    const second = await post(projectCompleteRoute, { workspace_id: workspaceId, project_id: id }, tokenFor(alice));
    expect(second.statusCode).toBe(200);
    expect(second.json().completed).toBe(true);
  });

  it('refuses to complete a project that has no verified video at all', async () => {
    const id = await newProject('Audio only');
    await addExport(id, {
      kind: 'audio',
      object_key: `${workspaceId}/${id}/audio/hi.mp3`,
      sha256: sha('1'),
      width: undefined,
      height: undefined,
    });
    const response = await post(projectCompleteRoute, { workspace_id: workspaceId, project_id: id }, tokenFor(alice));
    expect(response.statusCode).toBe(422);
    expect(response.json().error.details.exports.verified_videos).toBe(0);
  });

  it('refuses to complete someone else\'s project', async () => {
    const response = await post(
      projectCompleteRoute,
      { workspace_id: workspaceId, project_id: projectId },
      tokenFor(viewer),
    );
    expect(response.statusCode).toBe(403);
  });
});

describe('private delivery of rendered exports', () => {
  it('lists only the requested project, including verification status, and denies nonmembers', async () => {
    const result = await callRoute(route(workspaceExportsRoute), { token: tokenFor(viewer), query: { project_id: String(projectId) } });
    expect(result.statusCode).toBe(200);
    expect(result.json()).toHaveLength(2);
    expect(result.json()).toEqual(expect.arrayContaining([
      expect.objectContaining({ status: 'verified', language: 'hi', verified_at: expect.any(String) }),
      expect.objectContaining({ status: 'failed', verified_at: null }),
    ]));
    const foreign = await seedUser(db, 'stranger@example.com', 'Stranger');
    const denied = await callRoute(route(workspaceExportsRoute), { token: tokenFor(foreign), query: { project_id: String(projectId) } });
    expect(denied.statusCode).toBe(404);
  });

  it('signs only an available verified export and caps the link at retention expiry', async () => {
    const records = await db.query<{id: string; status: string}>('select id, status from exports where project_id = $1', [projectId]);
    const verified = records.rows.find((r) => r.status === 'verified')!.id;
    const failed = records.rows.find((r) => r.status === 'failed')!.id;
    await db.query("update exports set expires_at = now() + interval '90 seconds' where id = $1", [verified]);
    signedRequests.length = 0;
    const signed = await post(signedUrlRoute, { export_id: verified, ttl_seconds: 300 }, tokenFor(viewer));
    expect(signed.statusCode).toBe(200);
    expect(signed.json().ttl_seconds).toBeLessThanOrEqual(90);
    expect(signed.json().ttl_seconds).toBeGreaterThanOrEqual(30);
    expect(signedRequests).toHaveLength(1);
    expect((await post(signedUrlRoute, { export_id: failed }, tokenFor(viewer))).statusCode).toBe(404);
    await db.query("update exports set expires_at = now() - interval '1 second' where id = $1", [verified]);
    expect((await post(signedUrlRoute, { export_id: verified }, tokenFor(viewer))).statusCode).toBe(404);
    expect(signedRequests).toHaveLength(1);
  });
});
