import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { createTokenVerifier } from '../server/jwt.js';
import { makeRoute } from '../server/kernel.js';
import { createPostgresStore } from '../server/store-postgres.js';
import { dubJobsRoute } from '../server/handlers/dub-jobs.js';
import { callRoute } from './fakes/http';
import { addMember, createTestDatabase, seedUser, seedWorkspace, type SeededUser, type TestDatabase } from './support/database';
import { signToken, TEST_ISSUER, TEST_JWT_SECRET, TEST_PROJECT_URL } from './support/tokens';

const config = {
  allowedOrigins: ['https://app.example.com'], supabaseUrl: TEST_PROJECT_URL, serviceRoleKey: 'test',
  anonKey: 'test', jwtSecret: TEST_JWT_SECRET, databaseUrl: 'postgres://unused-in-tests',
  authConfigured: true, databaseConfigured: true, tenancyConfigured: true, storageConfigured: true,
  billingConfigured: false, resendConfigured: false, pipelineConfigured: true,
  providers: { asr: 'pocketsphinx', mt: 'gemini', tts: 'kokoro', separation: '' },
  spendCapUsd: 0, maxConcurrentJobsPerUser: 2,
};
let db: TestDatabase;
let owner: SeededUser;
let viewer: SeededUser;
let stranger: SeededUser;
let workspace: string;
let project: number;
let asset: string;
let deps: Record<string, unknown>;
const tokenFor = (user: SeededUser) => signToken({ sub: user.id, email: user.email });

beforeAll(async () => {
  db = await createTestDatabase();
  owner = await seedUser(db, 'private-owner@example.com', 'Owner');
  viewer = await seedUser(db, 'private-viewer@example.com', 'Viewer');
  stranger = await seedUser(db, 'private-stranger@example.com', 'Stranger');
  workspace = (await seedWorkspace(db, owner.id)).id;
  await addMember(db, workspace, viewer.id, 'viewer');
  project = Number((await db.query<{ id: number }>(
    "insert into projects(workspace_id,created_by,title,target_language,consent_attested) values ($1,$2,'Test','hi',true) returning id",
    [workspace, owner.id],
  )).rows[0].id);
  const key = `${workspace}/${project}/source/file.mp4`;
  await db.query(
    "insert into upload_sessions(project_id,owner_email,object_key,filename,declared_mime,declared_bytes,received_bytes,status) values ($1,$2,$3,'file.mp4','video/mp4',10,10,'completed')",
    [project, owner.email, key],
  );
  asset = (await db.query<{ id: string }>(
    "insert into media_assets(workspace_id,project_id,kind,bucket,object_key,bytes) values ($1,$2,'source','media',$3,10) returning id",
    [workspace, project, key],
  )).rows[0].id;
  deps = {
    store: createPostgresStore({ query: (sql: string, params?: unknown[]) => db.query(sql, params) }),
    verifyToken: createTokenVerifier({ secret: TEST_JWT_SECRET, issuer: TEST_ISSUER, audience: 'authenticated' }),
    repository: {},
  };
});
afterAll(async () => { await db?.close(); });

function start(user: SeededUser, source = asset, configured = true) {
  const route = makeRoute(dubJobsRoute, {
    getConfig: () => ({ ...config, pipelineConfigured: configured }),
    getDeps: () => deps,
    logger: { child: () => ({ info() {}, warn() {}, error() {} }) },
  });
  return callRoute(route, { method: 'POST', token: tokenFor(user), body: { project_id: project, source_asset_id: source } });
}

describe('queue the private source for delivery', () => {
  it('refuses unconfigured providers, foreign access, viewers, and missing source', async () => {
    expect((await start(owner, asset, false)).statusCode).toBe(503);
    expect((await start(stranger)).statusCode).toBe(404);
    expect((await start(viewer)).statusCode).toBe(403);
    expect((await start(owner, '00000000-0000-4000-8000-000000000001')).statusCode).toBe(422);
  });

  it('queues one real scoped row and makes repeat requests idempotent', async () => {
    const first = await start(owner);
    expect(first.statusCode, JSON.stringify(first.json())).toBe(201);
    const result = first.json();
    expect(result).toMatchObject({ status: 'queued' });
    const replay = await start(owner);
    expect(replay.statusCode).toBe(200);
    expect(replay.json()).toEqual(result);
    expect((await start(owner, '00000000-0000-4000-8000-000000000001')).statusCode).toBe(409);
    const rows = await db.query('select workspace_id, project_id, payload, status from dubbing_jobs where project_id=$1', [project]);
    expect(rows.rows).toHaveLength(1);
    expect(rows.rows[0]).toMatchObject({ workspace_id: workspace, payload: { source_asset_id: asset }, status: 'queued' });
  });
});
