import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { createTokenVerifier } from '../server/jwt.js';
import { makeRoute } from '../server/kernel.js';
import { createPostgresStore } from '../server/store-postgres.js';
import { transcriptRegenerateRoute, transcriptRoute } from '../server/handlers/transcripts.js';
import { uploadCompleteRoute, uploadsRoute } from '../server/handlers/uploads.js';
import { callRoute } from './fakes/http';
import { addMember, createTestDatabase, seedUser, seedWorkspace, type SeededUser, type TestDatabase } from './support/database';
import { signToken, TEST_ISSUER, TEST_JWT_SECRET, TEST_PROJECT_URL } from './support/tokens';

/**
 * Phase 03 API behaviour, against the real migrations and the real store.
 *
 * What is asserted is the *product rule*, not the transport: a transcript comes from a stored
 * recognition run, edits are attributed and audited, a re-transcription is queued (or refused) but never
 * simulated, and an upload session is a resumable, monotonic state machine.
 */

let db: TestDatabase;
let alice: SeededUser;
let bob: SeededUser;
let viewer: SeededUser;
let workspaceId: string;
let projectId: number;
let projectWithoutMedia: number;

const signedUploads: Array<Record<string, unknown>> = [];

const baseConfig = {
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
  providers: { asr: 'pocketsphinx', mt: '', tts: '', separation: '' },
  pipelineConfigured: false,
  spendCapUsd: 0,
  maxConcurrentJobsPerUser: 2,
};

let config = { ...baseConfig };
const verifier = createTokenVerifier({ secret: TEST_JWT_SECRET, issuer: TEST_ISSUER, audience: 'authenticated' });

let deps: Record<string, unknown>;

// eslint-disable-next-line @typescript-eslint/no-explicit-any
function route(spec: any) {
  return makeRoute(spec, {
    getConfig: () => config,
    getDeps: () => deps,
    logger: { child: () => ({ info() {}, warn() {}, error() {} }) },
  });
}

const tokenFor = (user: SeededUser) => signToken({ sub: user.id, email: user.email });

beforeAll(async () => {
  db = await createTestDatabase();
  alice = await seedUser(db, 'alice@example.com', 'Alice');
  bob = await seedUser(db, 'bob@example.com', 'Bob');
  viewer = await seedUser(db, 'viewer@example.com', 'Vera');

  const workspace = await seedWorkspace(db, alice.id, 'Alice Studio');
  workspaceId = workspace.id;
  await addMember(db, workspaceId, viewer.id, 'viewer');

  const project = await db.query<{ id: number }>(
    `insert into projects (workspace_id, created_by, title, target_language)
     values ($1, $2, 'Launch video', 'hi') returning id`,
    [workspaceId, alice.id],
  );
  projectId = Number(project.rows[0].id);

  const empty = await db.query<{ id: number }>(
    `insert into projects (workspace_id, created_by, title, target_language)
     values ($1, $2, 'No media yet', 'hi') returning id`,
    [workspaceId, alice.id],
  );
  projectWithoutMedia = Number(empty.rows[0].id);

  await db.query(
    `insert into media_assets (workspace_id, project_id, kind, bucket, object_key, mime_type, bytes, created_by)
     values ($1, $2, 'source', 'media', $3, 'audio/wav', 95000, $4)`,
    [workspaceId, projectId, `${workspaceId}/${projectId}/source/source.wav`, alice.id],
  );

  // A real-looking recognition result: two segments, words, a confidence, a speaker label, a run row.
  await db.query(
    `insert into transcription_runs
       (project_id, status, provider, model, language, language_probability, chunks, segment_count,
        word_count, duration_ms, wall_ms, realtime_factor, vad_detector, speech_ms, silent_ratio)
     values ($1, 'succeeded', 'pocketsphinx', 'pocketsphinx/en-us', 'en', null, 1, 2, 9, 2990, 1350, 0.45,
             'energy', 2700, 0.097)`,
    [projectId],
  );
  await db.query(
    `insert into transcript_segments
       (project_id, sequence, start_ms, end_ms, text, language, confidence, speaker_label, words,
        source, asr_provider, asr_model)
     values
       ($1, 0, 210, 1400, 'he was not an ill disposed young man', 'en', 0.62, 'SPK_1',
        '[{"text":"he","start":0.21,"end":0.34}]'::jsonb, 'asr', 'pocketsphinx', 'pocketsphinx/en-us'),
       ($1, 1, 1400, 2900, 'had he married a more amiable woman', 'en', 0.58, 'SPK_1',
        '[{"text":"had","start":1.4,"end":1.52}]'::jsonb, 'asr', 'pocketsphinx', 'pocketsphinx/en-us')`,
    [projectId],
  );

  deps = {
    store: createPostgresStore({ query: (sql: string, params?: unknown[]) => db.query(sql, params) }),
    verifyToken: verifier,
    storage: {
      signDownload: async () => ({ url: 'https://storage.test/sign/download', expiresAt: new Date().toISOString(), ttlSeconds: 300 }),
      signUpload: async (input: Record<string, unknown>) => {
        signedUploads.push(input);
        return {
          url: `https://storage.test/object/upload/${input.bucket}/${input.objectKey}?token=xyz`,
          expiresAt: new Date(Date.now() + 3_600_000).toISOString(),
          ttlSeconds: 3600,
        };
      },
    },
    repository: {},
  };
});

afterAll(async () => {
  await db.close();
});

describe('reading a transcript', () => {
  it('returns stored segments with their provenance and the latest run', async () => {
    const response = await callRoute(route(transcriptRoute), {
      token: tokenFor(alice),
      query: { project_id: String(projectId), include_runs: 'true' },
    });

    expect(response.statusCode).toBe(200);
    const body = response.json();
    expect(body.project_id).toBe(projectId);
    expect(body.segments).toHaveLength(2);
    expect(body.segments[0]).toMatchObject({
      sequence: 0,
      start_ms: 210,
      end_ms: 1400,
      source: 'asr',
      asr_provider: 'pocketsphinx',
      speaker_label: 'SPK_1',
    });
    expect(body.segments[0].words).toHaveLength(1);
    expect(body.segments[0].confidence).toBeCloseTo(0.62, 2);
    expect(body.has_edits).toBe(false);
    expect(body.latest_run).toMatchObject({ status: 'succeeded', provider: 'pocketsphinx', chunks: 1 });
  });

  it('never serves another tenant’s transcript', async () => {
    const response = await callRoute(route(transcriptRoute), {
      token: tokenFor(bob),
      query: { project_id: String(projectId) },
    });

    expect(response.statusCode).toBe(404);
    expect(response.json().error.code).toBe('NOT_FOUND');
  });

  it('rejects unknown query keys instead of ignoring them', async () => {
    const response = await callRoute(route(transcriptRoute), {
      token: tokenFor(alice),
      query: { project_id: String(projectId), owner_email: 'bob@example.com' },
    });

    expect(response.statusCode).toBe(422);
  });
});

describe('editing a transcript', () => {
  it('refuses a viewer', async () => {
    const response = await callRoute(route(transcriptRoute), {
      method: 'PATCH',
      token: tokenFor(viewer),
      body: { project_id: projectId, segment_id: 1, text: 'he was not a badly disposed young man' },
    });

    expect(response.statusCode).toBe(403);
  });

  it('marks the segment as edited, audits the change and keeps the recognition provider', async () => {
    const read = await callRoute(route(transcriptRoute), {
      token: tokenFor(alice),
      query: { project_id: String(projectId) },
    });
    const segmentId = read.json().segments[0].id;

    const response = await callRoute(route(transcriptRoute), {
      method: 'PATCH',
      token: tokenFor(alice),
      body: { project_id: projectId, segment_id: segmentId, text: 'he was not an ill-disposed young man' },
    });

    expect(response.statusCode).toBe(200);
    expect(response.json().changed).toBe(true);
    expect(response.json().segment).toMatchObject({ source: 'edited', edit_count: 1 });
    expect(response.json().segment.edited_at).toBeTruthy();
    // Provenance survives an edit: we still know which model produced the original text.
    expect(response.json().segment.asr_provider).toBe('pocketsphinx');

    const audit = await db.query<{ previous_text: string; new_text: string; editor_email: string }>(
      `select previous_text, new_text, editor_email from transcript_edits where segment_id = $1`,
      [segmentId],
    );
    expect(audit.rows).toHaveLength(1);
    expect(audit.rows[0]).toMatchObject({
      previous_text: 'he was not an ill disposed young man',
      new_text: 'he was not an ill-disposed young man',
      editor_email: 'alice@example.com',
    });

    const after = await callRoute(route(transcriptRoute), {
      token: tokenFor(alice),
      query: { project_id: String(projectId) },
    });
    expect(after.json().has_edits).toBe(true);
  });

  it('rejects an edit that tries to change the timing', async () => {
    const response = await callRoute(route(transcriptRoute), {
      method: 'PATCH',
      token: tokenFor(alice),
      body: { project_id: projectId, segment_id: 1, text: 'new text', start_ms: 0 },
    });

    expect(response.statusCode).toBe(422);
  });

  it('rejects empty text', async () => {
    const response = await callRoute(route(transcriptRoute), {
      method: 'PATCH',
      token: tokenFor(alice),
      body: { project_id: projectId, segment_id: 1, text: '   ' },
    });

    expect(response.statusCode).toBe(422);
  });
});

describe('requesting a re-transcription', () => {
  it('fails closed when no pipeline provider is configured', async () => {
    const response = await callRoute(route(transcriptRegenerateRoute), {
      method: 'POST',
      token: tokenFor(alice),
      body: { project_id: projectId },
    });

    expect(response.statusCode).toBe(503);
    expect(response.json().error.code).toBe('FEATURE_NOT_CONFIGURED');
  });

  it('queues a transcribe job that names the source object and its language', async () => {
    config = { ...baseConfig, providers: { asr: 'pocketsphinx', mt: 'mt', tts: 'tts', separation: '' }, pipelineConfigured: true };
    try {
      const response = await callRoute(route(transcriptRegenerateRoute), {
        method: 'POST',
        token: tokenFor(alice),
        body: { project_id: projectId, language: 'en', diarize: true },
      });

      expect(response.statusCode).toBe(202);
      const jobId = response.json().job.id;

      const job = await db.query<{ kind: string; status: string; payload: Record<string, unknown> }>(
        `select kind, status, payload from dubbing_jobs where id = $1`,
        [jobId],
      );
      expect(job.rows).toHaveLength(1);
      expect(job.rows[0].kind).toBe('transcribe');
      expect(job.rows[0].status).toBe('queued');
      expect(job.rows[0].payload).toMatchObject({
        kind: 'transcribe',
        project_id: projectId,
        source_language: 'en',
        diarize: true,
      });
      expect(String(job.rows[0].payload.object_key)).toMatch(/\/source\/source\.wav$/);
    } finally {
      config = { ...baseConfig };
    }
  });

  it('explains that a project without source media cannot be transcribed', async () => {
    config = { ...baseConfig, pipelineConfigured: true };
    try {
      const response = await callRoute(route(transcriptRegenerateRoute), {
        method: 'POST',
        token: tokenFor(alice),
        body: { project_id: projectWithoutMedia },
      });

      expect(response.statusCode).toBe(422);
      expect(response.json().error.details.code).toBe('NO_SOURCE_MEDIA');
    } finally {
      config = { ...baseConfig };
    }
  });

  it('refuses a viewer', async () => {
    config = { ...baseConfig, pipelineConfigured: true };
    try {
      const response = await callRoute(route(transcriptRegenerateRoute), {
        method: 'POST',
        token: tokenFor(viewer),
        body: { project_id: projectId },
      });
      expect(response.statusCode).toBe(403);
    } finally {
      config = { ...baseConfig };
    }
  });
});

describe('resumable uploads', () => {
  let sessionId: string;

  it('rejects a file type the pipeline cannot decode', async () => {
    const response = await callRoute(route(uploadsRoute), {
      method: 'POST',
      token: tokenFor(alice),
      body: { project_id: projectId, filename: 'script.pdf', mime_type: 'application/pdf', bytes: 1024 },
    });

    expect(response.statusCode).toBe(422);
    expect(response.json().error.details.code).toBe('UPLOAD_UNSUPPORTED_TYPE');
  });

  it('rejects a content type that contradicts the extension', async () => {
    const response = await callRoute(route(uploadsRoute), {
      method: 'POST',
      token: tokenFor(alice),
      body: { project_id: projectId, filename: 'clip.mp3', mime_type: 'video/mp4', bytes: 2048 },
    });

    expect(response.statusCode).toBe(422);
    expect(response.json().error.details.code).toBe('UPLOAD_MIME_MISMATCH');
  });

  it('creates a session whose object key is namespaced by workspace and project', async () => {
    const response = await callRoute(route(uploadsRoute), {
      method: 'POST',
      token: tokenFor(alice),
      body: { project_id: projectId, filename: 'interview.wav', mime_type: 'audio/wav', bytes: 4096 },
    });

    expect(response.statusCode).toBe(201);
    const body = response.json();
    sessionId = body.id;
    expect(body.object_key.startsWith(`${workspaceId}/${projectId}/source/`)).toBe(true);
    expect(body.object_key.endsWith('.wav')).toBe(true);
    expect(body.status).toBe('open');
    expect(body.received_bytes).toBe(0);
    expect(body.declared_bytes).toBe(4096);
    expect(body.upload.url).toContain('storage.test');
    expect(signedUploads.at(-1)).toMatchObject({ bucket: 'media' });
  });

  it('reports progress monotonically and never rewinds', async () => {
    const forward = await callRoute(route(uploadsRoute), {
      method: 'PUT',
      token: tokenFor(alice),
      body: { session_id: sessionId, received_bytes: 3000 },
    });
    expect(forward.statusCode).toBe(200);
    expect(forward.json().received_bytes).toBe(3000);

    const replay = await callRoute(route(uploadsRoute), {
      method: 'PUT',
      token: tokenFor(alice),
      body: { session_id: sessionId, received_bytes: 1024 },
    });
    expect(replay.statusCode).toBe(200);
    expect(replay.json().received_bytes).toBe(3000);
  });

  it('rejects progress beyond the declared size', async () => {
    const response = await callRoute(route(uploadsRoute), {
      method: 'PUT',
      token: tokenFor(alice),
      body: { session_id: sessionId, received_bytes: 5000 },
    });

    expect(response.statusCode).toBe(422);
  });

  it('serves the resume token to a member and hides it from a stranger', async () => {
    const mine = await callRoute(route(uploadsRoute), {
      token: tokenFor(alice),
      query: { session_id: sessionId },
    });
    expect(mine.statusCode).toBe(200);
    expect(mine.json().received_bytes).toBe(3000);
    expect(mine.json().status).toBe('open');

    const theirs = await callRoute(route(uploadsRoute), {
      token: tokenFor(bob),
      query: { session_id: sessionId },
    });
    expect(theirs.statusCode).toBe(404);
  });

  it('refuses to complete a session whose size does not match the declaration', async () => {
    const response = await callRoute(route(uploadCompleteRoute), {
      method: 'POST',
      token: tokenFor(alice),
      body: { session_id: sessionId, bytes: 2048 },
    });

    expect(response.statusCode).toBe(422);
  });

  it('completes the session and registers the media asset', async () => {
    const response = await callRoute(route(uploadCompleteRoute), {
      method: 'POST',
      token: tokenFor(alice),
      body: { session_id: sessionId, bytes: 4096, detected_mime: 'audio/wav' },
    });

    expect(response.statusCode).toBe(201);
    const body = response.json();
    expect(body.session.status).toBe('completed');
    expect(body.session.received_bytes).toBe(4096);
    expect(body.asset.bytes).toBe(4096);

    const asset = await db.query<{ kind: string; object_key: string; bytes: string }>(
      `select kind, object_key, bytes from media_assets where id = $1`,
      [body.asset.id],
    );
    expect(asset.rows[0].kind).toBe('source');
    expect(asset.rows[0].object_key.startsWith(`${workspaceId}/${projectId}/source/`)).toBe(true);
  });

  it('will not complete the same session twice', async () => {
    const response = await callRoute(route(uploadCompleteRoute), {
      method: 'POST',
      token: tokenFor(alice),
      body: { session_id: sessionId, bytes: 4096 },
    });

    expect(response.statusCode).toBe(422);
    expect(response.json().error.details.status).toBe('completed');
  });

  it('refuses an upload to a project the caller cannot edit', async () => {
    const response = await callRoute(route(uploadsRoute), {
      method: 'POST',
      token: tokenFor(viewer),
      body: { project_id: projectId, filename: 'clip.wav', mime_type: 'audio/wav', bytes: 1024 },
    });

    expect(response.statusCode).toBe(403);
  });
});
