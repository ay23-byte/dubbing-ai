import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { createTokenVerifier } from '../server/jwt.js';
import { makeRoute } from '../server/kernel.js';
import { createPostgresStore } from '../server/store-postgres.js';
import {
  clipRow,
  pronunciationRoute,
  voiceCapabilitiesRoute,
  voiceRegenerateRoute,
  voiceRequestRoute,
  voiceRoute,
  voiceRunRow,
} from '../server/handlers/voice.js';
import {
  CAPABILITIES,
  VOICE_EMOTIONS,
  VOICE_LANGUAGES,
  VOICE_TONES,
  canonicalVoiceLanguage,
} from '../server/validation-voice.js';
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
 * Phase 05 API behaviour, against the real migrations and the real store.
 *
 * The rules asserted here are the ones a reviewer depends on: audio is queued, never uploaded; a clip is only
 * `verified` when it passed; an unresolved segment is visible as unresolved; a language no voice speaks is
 * refused before a job exists; and cloning is refused outright rather than silently ignored.
 */

let db: TestDatabase;
let alice: SeededUser;
let bob: SeededUser;
let viewer: SeededUser;
let workspaceId: string;
let projectId: number;
let untranslatedProject: number;
let segmentIds: number[] = [];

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
  providers: { asr: 'pocketsphinx', mt: 'gemini', tts: 'kokoro', separation: '' },
  pipelineConfigured: false,
  spendCapUsd: 25,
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

async function seedClips(
  rows: Array<{
    start?: number;
    end?: number;
    status: string;
    flags?: string[];
    cached?: boolean;
    sha?: string | null;
  }>,
  language = 'hi',
) {
  const run = await db.query<{ id: number }>(
    `insert into voice_runs
       (project_id, status, language, spoken_language, tone, emotion, rate, provider, model, voice_ids,
        segment_count, ok_count, flagged_count, failed_count, chars, audio_ms, cache_hits, requests,
        retries, latency_ms, cost_usd, cost_status, quality, notes, unresolved)
     values ($1, $2, $3, $3, 'formal', 'warm', 1.0, 'kokoro', 'kokoro-82m-v1.0-q8',
             '["kokoro:hf_alpha"]'::jsonb, $4, $5, $6, $7, 240, 4800, 0, $4, 0, 1200, null, 'free',
             '{"checks":[]}'::jsonb, '["voice selection recorded"]'::jsonb, $8::jsonb)
     returning id`,
    [
      projectId,
      // A run that contains a failed clip is `flagged` here: the database reserves `failed` + an error code
      // for a run that could not complete at all, and a `succeeded` run may never carry unresolved segments.
      'flagged',
      language,
      rows.length,
      rows.filter((row) => row.status === 'ok').length,
      rows.filter((row) => row.status === 'flagged').length,
      rows.filter((row) => row.status === 'failed').length,
      JSON.stringify(rows.some((row) => row.status === 'failed') ? [1] : []),
    ],
  );
  const runId = Number(run.rows[0].id);

  for (const [index, entry] of rows.entries()) {
    const start = entry.start ?? index * 4300;
    const end = entry.end ?? (index + 1) * 4300;
    await db.query(
      `insert into audio_segments
         (project_id, voice_run_id, transcript_segment_id, object_key, start_ms, end_ms, spoken_text,
          text_hash, speaker_label, voice_label, provider, model, language, sample_rate, status, flags, qa,
          peak, rms, clipping_ratio, silence_ratio, wer, consistency, clip_sha256, bytes, cached, attempts,
          regenerated)
       values ($1, $2, $13, $3, $4, $5, 'speakable text', $6, 'SPK_1', 'kokoro:hf_alpha', 'kokoro',
               'kokoro-82m-v1.0-q8', $7, 24000, $8, $9::jsonb, '{"acoustic":{}}'::jsonb, 0.51, 0.08,
               0, 0.12, $10, 0.98, $11, 24000, $12, 1, 0)`,
      [
        projectId,
        runId,
        entry.status === 'failed' ? null : `voice/${index}.wav`,
        start,
        end,
        'a'.repeat(64),
        language,
        entry.status,
        JSON.stringify(entry.flags ?? []),
        entry.status === 'failed' ? null : 0.21,
        entry.sha === undefined ? 'b'.repeat(64) : entry.sha,
        entry.cached ?? false,
        segmentIds[index % segmentIds.length] ?? null,
      ],
    );
  }
  return runId;
}

beforeAll(async () => {
  db = await createTestDatabase();
  alice = await seedUser(db, 'alice@example.com', 'Alice');
  bob = await seedUser(db, 'bob@example.com', 'Bob');
  viewer = await seedUser(db, 'viewer@example.com', 'Vera');

  const workspace = await seedWorkspace(db, alice.id, 'Alice Studio');
  workspaceId = workspace.id;
  await addMember(db, workspaceId, viewer.id, 'viewer');

  const project = await db.query<{ id: number }>(
    `insert into projects (workspace_id, created_by, title, target_language, source_language)
     values ($1, $2, 'Launch video', 'hi', 'en') returning id`,
    [workspaceId, alice.id],
  );
  projectId = Number(project.rows[0].id);

  const segments = await db.query<{ id: number }>(
    `insert into transcript_segments (project_id, sequence, start_ms, end_ms, text, language, confidence, speaker_label, source)
     values
       ($1, 0, 0, 4300, 'Good morning, this is Priya calling from Aurora Support.', 'en', 0.9, 'SPK_1', 'asr'),
       ($1, 1, 4300, 8600, 'Your order 48213 was shipped on 12 March.', 'en', 0.9, 'SPK_1', 'asr')
     returning id`,
    [projectId],
  );
  segmentIds = segments.rows.map((row) => Number(row.id));

  await db.query(
    `insert into translation_segments
       (project_id, transcript_segment_id, language, text, provider, model, status, flags, qa)
     values ($1, $2, 'hi', 'सुप्रभात, मैं ऑरोरा सपोर्ट से प्रिया बोल रही हूँ।', 'gemini', 'gemini-2.5-flash',
             'machine', '[]'::jsonb, '{}'::jsonb),
            ($1, $3, 'hi', 'आपका ऑर्डर भेज दिया गया था।', 'gemini', 'gemini-2.5-flash',
             'machine', '[]'::jsonb, '{}'::jsonb)`,
    [projectId, segmentIds[0], segmentIds[1]],
  );

  const other = await db.query<{ id: number }>(
    `insert into projects (workspace_id, created_by, title, target_language, source_language)
     values ($1, $2, 'Only English so far', 'ja', 'en') returning id`,
    [workspaceId, alice.id],
  );
  untranslatedProject = Number(other.rows[0].id);
  await db.query(
    `insert into transcript_segments (project_id, sequence, start_ms, end_ms, text, language, confidence, speaker_label, source)
     values ($1, 0, 0, 2000, 'Only translated into nothing yet.', 'en', 0.9, 'SPK_1', 'asr')`,
    [untranslatedProject],
  );

  deps = {
    store: createPostgresStore({ query: (sql: string, params?: unknown[]) => db.query(sql, params) }),
    verifyToken: verifier,
    storage: {},
    repository: {},
  };
});

afterAll(async () => {
  await db.close();
});

describe('the capability list the API validates against', () => {
  it('is generated from the worker registry and covers the promised languages', () => {
    expect(VOICE_LANGUAGES).toEqual(expect.arrayContaining(['en-US', 'en-GB', 'hi', 'hi-Latn', 'ja', 'es']));
    expect(VOICE_TONES).toEqual(['casual', 'documentary', 'educational', 'formal', 'neutral']);
    expect(VOICE_EMOTIONS).toEqual(expect.arrayContaining(['neutral', 'warm', 'calm', 'urgent']));
    expect(CAPABILITIES.generated_by).toContain('export_capabilities');
    expect(CAPABILITIES.note).toContain('Do not edit by hand');
    // The export never claims a language is verified: that is a measurement, not a declaration.
    expect(CAPABILITIES).not.toHaveProperty('verified_languages');
  });

  it('resolves a language tag and refuses one no voice speaks', () => {
    expect(canonicalVoiceLanguage('hi-latn')).toBe('hi-Latn');
    expect(canonicalVoiceLanguage('en')).toBe('en-US');
    expect(canonicalVoiceLanguage('ta')).toBeNull();
  });

  it('exposes the capability report without claiming anything is verified', async () => {
    const response = await callRoute(route(voiceCapabilitiesRoute), { token: tokenFor(alice) });
    expect(response.statusCode).toBe(200);
    const body = response.json();
    expect(body.languages).toEqual(expect.arrayContaining(['hi', 'ja']));
    expect(body.voices.length).toBeGreaterThan(20);
    expect(body.cloning.status).toBe('no_provider');
    expect(body.note).toContain('not a claim that output was measured');
    expect(body.voices[0]).toMatchObject({ licence: expect.any(String) });
  });
});

describe('requesting synthesis', () => {
  it('queues a synthesize job instead of accepting audio', async () => {
    const response = await callRoute(route(voiceRequestRoute), {
      method: 'POST',
      token: tokenFor(alice),
      body: { project_id: projectId, language: 'hi', tone: 'formal', emotion: 'warm' },
    });

    expect(response.statusCode).toBe(202);
    const body = response.json();
    expect(body.job.id).toBeTruthy();
    expect(body.message).toContain('re-transcribed');

    const job = await db.query<{ kind: string; payload: Record<string, unknown> }>(
      `select kind, payload from dubbing_jobs where id = $1`,
      [String(body.job.id)],
    );
    expect(job.rows[0].kind).toBe('synthesize');
    expect(job.rows[0].payload).toMatchObject({
      kind: 'synthesize',
      project_id: projectId,
      language: 'hi',
      tone: 'formal',
      emotion: 'warm',
    });
  });

  it('refuses a language no voice speaks before any job exists', async () => {
    const response = await callRoute(route(voiceRequestRoute), {
      method: 'POST',
      token: tokenFor(alice),
      body: { project_id: projectId, language: 'ta' },
    });
    expect(response.statusCode).toBe(422);
    expect(JSON.stringify(response.json())).toContain('no verified voice speaks');
  });

  it('refuses cloning outright instead of ignoring the field', async () => {
    const response = await callRoute(route(voiceRequestRoute), {
      method: 'POST',
      token: tokenFor(alice),
      body: { project_id: projectId, language: 'hi', clone: true },
    });
    expect(response.statusCode).toBe(422);
    expect(JSON.stringify(response.json())).toContain('voice cloning is not enabled');
  });

  it('rejects an unknown voice id', async () => {
    const response = await callRoute(route(voiceRequestRoute), {
      method: 'POST',
      token: tokenFor(alice),
      body: { project_id: projectId, language: 'hi', voices: { SPK_1: 'kokoro:not_a_voice' } },
    });
    expect(response.statusCode).toBe(422);
  });

  it('refuses to queue when the project has no translation in that language', async () => {
    const response = await callRoute(route(voiceRequestRoute), {
      method: 'POST',
      token: tokenFor(alice),
      body: { project_id: untranslatedProject, language: 'ja' },
    });
    expect(response.statusCode).toBe(422);
    expect(response.json().error.details.code).toBe('NO_TRANSLATION');
  });

  it('fails closed when the deployment has no voice provider', async () => {
    config = { ...baseConfig, providers: { ...baseConfig.providers, tts: '' } };
    try {
      const response = await callRoute(route(voiceRequestRoute), {
      method: 'POST',
        token: tokenFor(alice),
        body: { project_id: projectId, language: 'hi' },
      });
      expect(response.statusCode).toBe(503);
    } finally {
      config = { ...baseConfig };
    }
  });

  it('does not let a viewer queue work', async () => {
    const response = await callRoute(route(voiceRequestRoute), {
      method: 'POST',
      token: tokenFor(viewer),
      body: { project_id: projectId, language: 'hi' },
    });
    expect(response.statusCode).toBe(403);
  });

  it('does not let a stranger queue work', async () => {
    const response = await callRoute(route(voiceRequestRoute), {
      method: 'POST',
      token: tokenFor(bob),
      body: { project_id: projectId, language: 'hi' },
    });
    expect([403, 404]).toContain(response.statusCode);
  });
});

describe('regeneration', () => {
  it('requires a target', async () => {
    const response = await callRoute(route(voiceRegenerateRoute), {
      method: 'POST',
      token: tokenFor(alice),
      body: { project_id: projectId, language: 'hi' },
    });
    expect(response.statusCode).toBe(422);
    expect(JSON.stringify(response.json())).toContain('name segment_ids or set only_flagged');
  });

  it('queues a targeted regeneration that keeps unnamed clips untouched', async () => {
    const response = await callRoute(route(voiceRegenerateRoute), {
      method: 'POST',
      token: tokenFor(alice),
      body: { project_id: projectId, language: 'hi', segment_ids: [2] },
    });
    expect(response.statusCode).toBe(202);
    const job = await db.query<{ payload: Record<string, unknown> }>(
      `select payload from dubbing_jobs where id = $1`,
      [String(response.json().job.id)],
    );
    expect(job.rows[0].payload).toMatchObject({ segment_ids: [2], intent: 'regenerate' });
  });

  it('accepts only_flagged without naming segments', async () => {
    const response = await callRoute(route(voiceRegenerateRoute), {
      method: 'POST',
      token: tokenFor(alice),
      body: { project_id: projectId, language: 'hi', only_flagged: true },
    });
    expect(response.statusCode).toBe(202);
  });
});

describe('reading clips', () => {
  it('reports measurements, checksums and a verified flag that is only true when the clip passed', async () => {
    await seedClips([
      { status: 'ok' },
      { status: 'flagged', flags: ['silent'], cached: true },
      { status: 'failed', flags: ['provider_failed'], sha: null },
    ]);

    const response = await callRoute(route(voiceRoute), {
      token: tokenFor(alice),
      query: { project_id: String(projectId), language: 'hi', include_runs: 'true' },
    });

    expect(response.statusCode).toBe(200);
    const body = response.json();
    expect(body.clips).toHaveLength(3);
    expect(body.clips[0]).toMatchObject({ status: 'ok', verified: true, sample_rate: 24000, language: 'hi' });
    expect(body.clips[0].peak).toBeCloseTo(0.51, 2);
    expect(body.clips[0].clip_sha256).toHaveLength(64);
    expect(body.clips[1]).toMatchObject({ status: 'flagged', verified: false, cached: true });
    expect(body.clips[2]).toMatchObject({ status: 'failed', verified: false, clip_sha256: null });
    expect(body.counts).toMatchObject({ clips: 3, ok: 1, flagged: 1, failed: 1, cached: 1, unverified: 2 });
    expect(body.latest_run).toMatchObject({ provider: 'kokoro', cost_status: 'free' });
    expect(body.latest_run.unresolved).toEqual([1]);
  });

  it('lets a viewer read but not write', async () => {
    const response = await callRoute(route(voiceRoute), {
      token: tokenFor(viewer),
      query: { project_id: String(projectId), language: 'hi' },
    });
    expect(response.statusCode).toBe(200);
  });

  it('omits the run unless it was asked for', async () => {
    const response = await callRoute(route(voiceRoute), {
      token: tokenFor(alice),
      query: { project_id: String(projectId), language: 'hi' },
    });
    expect(response.statusCode).toBe(200);
    expect(response.json().latest_run).toBeNull();
  });
});

describe('pronunciation entries', () => {
  it('stores a term for the project workspace and audits it', async () => {
    const response = await callRoute(route(pronunciationRoute), {
      method: 'POST',
      token: tokenFor(alice),
      body: { project_id: projectId, language: 'hi', term: 'Aurora', spoken: 'ऑरोरा', kind: 'term' },
    });
    expect(response.statusCode).toBe(201);
    const row = await db.query<{ spoken: string }>(
      `select spoken from pronunciation_entries where workspace_id = $1 and language = 'hi' and term = 'Aurora'`,
      [workspaceId],
    );
    expect(row.rows[0].spoken).toBe('ऑरोरा');
  });

  it('refuses a term mapped to itself', async () => {
    const response = await callRoute(route(pronunciationRoute), {
      method: 'POST',
      token: tokenFor(alice),
      body: { project_id: projectId, language: 'hi', term: 'नमस्ते', spoken: 'नमस्ते' },
    });
    expect(response.statusCode).toBeGreaterThanOrEqual(400);
  });

  it('does not let a viewer add terminology', async () => {
    const response = await callRoute(route(pronunciationRoute), {
      method: 'POST',
      token: tokenFor(viewer),
      body: { project_id: projectId, language: 'hi', term: 'Priya', spoken: 'प्रिया' },
    });
    expect(response.statusCode).toBe(403);
  });
});

describe('row shaping', () => {
  it('never marks a clip verified on anything but ok', () => {
    for (const status of ['pending', 'flagged', 'failed', 'skipped'] as const) {
      const row = clipRow({
        id: 1,
        start_ms: 0,
        end_ms: 1000,
        status,
        flags: [],
        qa: {},
        cached: false,
        attempts: 1,
        regenerated: 0,
      });
      expect(row.verified).toBe(false);
    }
    const ok = clipRow({
      id: 2,
      start_ms: 0,
      end_ms: 1000,
      status: 'ok',
      flags: [],
      qa: {},
      cached: false,
      attempts: 1,
      regenerated: 0,
    });
    expect(ok.verified).toBe(true);
  });

  it('renders an unknown run as null rather than an empty object', () => {
    expect(voiceRunRow(null)).toBeNull();
  });
});
