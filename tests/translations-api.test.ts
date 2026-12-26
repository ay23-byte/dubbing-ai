import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { createTokenVerifier } from '../server/jwt.js';
import { makeRoute } from '../server/kernel.js';
import { createPostgresStore } from '../server/store-postgres.js';
import {
  translationRegenerateRoute,
  translationRequestRoute,
  translationRoute,
  sourceHash,
} from '../server/handlers/translations.js';
import { CAPABILITIES, TRANSLATION_LANGUAGES, TRANSLATION_TONES } from '../server/validation-translations.js';
import { callRoute } from './fakes/http';
import { addMember, createTestDatabase, seedUser, seedWorkspace, type SeededUser, type TestDatabase } from './support/database';
import { signToken, TEST_ISSUER, TEST_JWT_SECRET, TEST_PROJECT_URL } from './support/tokens';

/**
 * Phase 04 API behaviour, against the real migrations and the real store.
 *
 * The rules asserted here are the ones a reviewer depends on: a translation is queued, never written from
 * the request body; a flagged segment carries its flags; an edit is attributed and keeps the reason it was
 * reviewed; a stale translation is visible as stale; and a deployment with no translation provider refuses
 * the request instead of pretending a job will produce text.
 */

let db: TestDatabase;
let alice: SeededUser;
let bob: SeededUser;
let viewer: SeededUser;
let workspaceId: string;
let projectId: number;
let projectWithoutTranscript: number;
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
  providers: { asr: 'pocketsphinx', mt: 'gemini', tts: '', separation: '' },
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

async function seedTranslation(texts: Array<{ text: string; status: string; flags?: string[] }>, language = 'hi') {
  const run = await db.query<{ id: number }>(
    `insert into translation_runs
       (project_id, status, source_language, target_language, tone, provider, model, prompt_version,
        segment_count, translated_count, flagged_count, error_count, batches, chars_in, chars_out,
        requests, retries, latency_ms, cost_usd, cost_status, price, quality, attempts)
     values ($1, 'succeeded', 'en', $2, 'neutral', 'gemini', 'gemini-2.5-flash', 'mt-2026-12-26.1',
             $3, $3, 1, 0, 1, 120, 130, 1, 0, 900, 0.000081, 'known', '{}'::jsonb,
             '{"status":"flagged"}'::jsonb, '[]'::jsonb)
     returning id`,
    [projectId, language, texts.length],
  );

  for (const [index, entry] of texts.entries()) {
    // Hash the transcript text as it stands now, so a row is stale only when its source is edited *later*.
    const source = await db.query<{ text: string }>(`select text from transcript_segments where id = $1`, [
      String(segmentIds[index]),
    ]);
    await db.query(
      `insert into translation_segments
         (project_id, transcript_segment_id, language, text, run_id, provider, model, tone, prompt_version,
          source_hash, speaker_label, status, flags, qa, confidence, edit_count)
       values ($1, $2, $3, $4, $5, 'gemini', 'gemini-2.5-flash', 'neutral', 'mt-2026-12-26.1', $6, 'SPK_1',
               $7, $8::jsonb, '{"detail":{}}'::jsonb, 0.9, 0)`,
      [
        projectId,
        segmentIds[index],
        language,
        entry.text,
        run.rows[0].id,
        sourceHash(source.rows[0].text),
        entry.status,
        JSON.stringify(entry.flags ?? []),
      ],
    );
  }
  return run.rows[0].id;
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
    `insert into projects (workspace_id, created_by, title, target_language)
     values ($1, $2, 'Launch video', 'hi') returning id`,
    [workspaceId, alice.id],
  );
  projectId = Number(project.rows[0].id);

  const empty = await db.query<{ id: number }>(
    `insert into projects (workspace_id, created_by, title, target_language)
     values ($1, $2, 'Nothing recorded yet', 'hi') returning id`,
    [workspaceId, alice.id],
  );
  projectWithoutTranscript = Number(empty.rows[0].id);

  const segments = await db.query<{ id: number }>(
    `insert into transcript_segments (project_id, sequence, start_ms, end_ms, text, language, confidence, speaker_label, source)
     values
       ($1, 0, 0, 4300, 'Good morning, this is Priya calling from Aurora Support.', 'en', 0.9, 'SPK_1', 'asr'),
       ($1, 1, 4300, 10500, 'Your order 48213 was shipped on 12 March.', 'en', 0.9, 'SPK_1', 'asr')
     returning id`,
    [projectId],
  );
  segmentIds = segments.rows.map((row) => Number(row.id));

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
  it('is generated from the worker registry and covers every promised language and tone', () => {
    expect(TRANSLATION_LANGUAGES).toEqual(
      expect.arrayContaining(['hi', 'en', 'hi-Latn', 'ja', 'es', 'fr', 'de', 'ko', 'ar', 'pt', 'bn', 'ta', 'te']),
    );
    expect(TRANSLATION_TONES).toEqual(['neutral', 'formal', 'casual', 'educational', 'documentary']);
    expect(CAPABILITIES.generated_by).toContain('export_capabilities');
    expect(CAPABILITIES.note).toContain('Do not edit by hand');
  });
});

describe('reading translations', () => {
  it('returns segments with their provenance, flags and counts', async () => {
    await seedTranslation([
      { text: 'सुप्रभात, मैं ऑरोरा सपोर्ट से प्रिया बोल रही हूँ।', status: 'machine' },
      { text: 'आपका ऑर्डर भेज दिया गया था।', status: 'flagged', flags: ['number_missing'] },
    ]);

    const response = await callRoute(route(translationRoute), {
      token: tokenFor(alice),
      query: { project_id: String(projectId), language: 'hi', include_runs: 'true' },
    });

    expect(response.statusCode).toBe(200);
    const body = response.json();
    expect(body.language).toBe('hi');
    expect(body.segments).toHaveLength(2);
    expect(body.segments[0]).toMatchObject({
      language: 'hi',
      status: 'machine',
      provider: 'gemini',
      model: 'gemini-2.5-flash',
      speaker_label: 'SPK_1',
    });
    expect(body.segments[1].flags).toEqual(['number_missing']);
    expect(body.counts).toMatchObject({ segments: 2, machine: 1, flagged: 1, missing: 0 });
    expect(body.latest_run).toMatchObject({ status: 'succeeded', provider: 'gemini', cost_status: 'known' });
    expect(body.latest_run.cost_usd).toBeCloseTo(0.000081, 6);
  });

  it('marks a translation stale when the transcript text has been corrected since', async () => {
    await db.query(`update transcript_segments set text = 'Good morning, this is Priya calling.' where id = $1`, [
      String(segmentIds[0]),
    ]);

    const response = await callRoute(route(translationRoute), {
      token: tokenFor(alice),
      query: { project_id: String(projectId), language: 'hi' },
    });

    const segments = response.json().segments;
    expect(segments[0].stale).toBe(true); // its source text changed
    expect(segments[1].stale).toBe(false);
    expect(response.json().counts.stale).toBe(1);
  });

  it('accepts a language name and returns its canonical code', async () => {
    const response = await callRoute(route(translationRoute), {
      token: tokenFor(alice),
      query: { project_id: String(projectId), language: 'Hindi' },
    });

    expect(response.statusCode).toBe(200);
    expect(response.json().language).toBe('hi');
  });

  it('refuses a language the worker cannot translate into', async () => {
    const response = await callRoute(route(translationRoute), {
      token: tokenFor(alice),
      query: { project_id: String(projectId), language: 'klingon' },
    });

    expect(response.statusCode).toBe(422);
    const fields = response.json().error.details.fields;
    expect(fields[0].field).toBe('language');
    expect(fields[0].message).toContain('language must be one of');
  });

  it('never serves another tenant’s translation', async () => {
    const response = await callRoute(route(translationRoute), {
      token: tokenFor(bob),
      query: { project_id: String(projectId), language: 'hi' },
    });

    expect(response.statusCode).toBe(404);
  });
});

describe('editing a translated segment', () => {
  it('refuses a viewer', async () => {
    const response = await callRoute(route(translationRoute), {
      method: 'PATCH',
      token: tokenFor(viewer),
      body: { project_id: projectId, segment_id: segmentIds[1], language: 'hi', text: 'आपका ऑर्डर 48213 12 मार्च को भेजा गया।' },
    });

    expect(response.statusCode).toBe(403);
  });

  it('stores the correction, marks the row edited, keeps the flags and records the previous text', async () => {
    const corrected = 'आपका ऑर्डर 48213 12 मार्च को भेजा गया।';
    const response = await callRoute(route(translationRoute), {
      method: 'PATCH',
      token: tokenFor(alice),
      body: { project_id: projectId, segment_id: segmentIds[1], language: 'hi', text: corrected },
    });

    expect(response.statusCode).toBe(200);
    const segment = response.json().segment;
    expect(segment.text).toBe(corrected);
    expect(segment.status).toBe('edited');
    expect(segment.edit_count).toBe(1);
    expect(segment.flags).toEqual(['number_missing']); // the reason for the review is history, not erased

    const edits = await db.query<{ previous_text: string; actor: string; flags_after: unknown }>(
      `select previous_text, actor, flags_after from translation_edits
        where translation_segment_id = $1 order by id desc limit 1`,
      [String(segmentIds[1])],
    );
    expect(edits.rows[0].previous_text).toBe('आपका ऑर्डर भेज दिया गया था।');
    expect(edits.rows[0].actor).toBe(alice.id);
    expect(edits.rows[0].flags_after).toEqual(['number_missing']);
  });

  it('reports an unchanged edit as unchanged without writing a second history row', async () => {
    const read = await callRoute(route(translationRoute), {
      token: tokenFor(alice),
      query: { project_id: String(projectId), language: 'hi' },
    });
    const segment = read.json().segments[1];

    const response = await callRoute(route(translationRoute), {
      method: 'PATCH',
      token: tokenFor(alice),
      body: { project_id: projectId, segment_id: segmentIds[1], language: 'hi', text: segment.text },
    });

    expect(response.statusCode).toBe(200);
    expect(response.json().changed).toBe(false);
    const edits = await db.query<{ count: string }>(
      `select count(*)::text as count from translation_edits where translation_segment_id = $1`,
      [String(segmentIds[1])],
    );
    expect(edits.rows[0].count).toBe('1');
  });

  it('refuses an empty edit rather than storing a blank translation', async () => {
    const response = await callRoute(route(translationRoute), {
      method: 'PATCH',
      token: tokenFor(alice),
      body: { project_id: projectId, segment_id: segmentIds[0], language: 'hi', text: '   ' },
    });

    expect(response.statusCode).toBe(422);
  });
});

describe('requesting a translation', () => {
  it('queues a translate job with the requested languages and tone', async () => {
    const response = await callRoute(route(translationRequestRoute), {
      method: 'POST',
      token: tokenFor(alice),
      body: { project_id: projectId, target_languages: ['hi', 'ja'], tone: 'formal' },
    });

    expect(response.statusCode).toBe(202);
    const job = response.json().job;
    expect(job.status).toBe('queued');

    const stored = await db.query<{ kind: string; payload: Record<string, unknown> }>(
      `select kind, payload from dubbing_jobs where id = $1`,
      [job.id],
    );
    expect(stored.rows[0].kind).toBe('translate');
    expect(stored.rows[0].payload).toMatchObject({ kind: 'translate', target_languages: ['hi', 'ja'], tone: 'formal' });
  });

  it('refuses to queue when no translation provider is configured', async () => {
    config = { ...baseConfig, providers: { ...baseConfig.providers, mt: '' } };
    try {
      const response = await callRoute(route(translationRequestRoute), {
        method: 'POST',
        token: tokenFor(alice),
        body: { project_id: projectId, target_languages: ['hi'] },
      });

      expect(response.statusCode).toBe(503);
      expect(response.json().error.code).toBe('FEATURE_NOT_CONFIGURED');
      const jobs = await db.query<{ count: string }>(
        `select count(*)::text as count from dubbing_jobs where project_id = $1 and kind = 'translate'`,
        [String(projectId)],
      );
      expect(jobs.rows[0].count).toBe('1'); // only the job from the previous test
    } finally {
      config = { ...baseConfig };
    }
  });

  it('refuses a project with no transcript', async () => {
    const response = await callRoute(route(translationRequestRoute), {
      method: 'POST',
      token: tokenFor(alice),
      body: { project_id: projectWithoutTranscript, target_languages: ['hi'] },
    });

    expect(response.statusCode).toBe(422);
    expect(response.json().error.details.code).toBe('NO_TRANSCRIPT');
  });

  it('refuses a tone no provider declares, and an unknown key', async () => {
    const tone = await callRoute(route(translationRequestRoute), {
      method: 'POST',
      token: tokenFor(alice),
      body: { project_id: projectId, target_languages: ['hi'], tone: 'sarcastic' },
    });
    expect(tone.statusCode).toBe(422);

    const extra = await callRoute(route(translationRequestRoute), {
      method: 'POST',
      token: tokenFor(alice),
      body: { project_id: projectId, target_languages: ['hi'], canned_translation: 'नमस्ते' },
    });
    expect(extra.statusCode).toBe(422);
  });

  it('refuses a viewer', async () => {
    const response = await callRoute(route(translationRequestRoute), {
      method: 'POST',
      token: tokenFor(viewer),
      body: { project_id: projectId, target_languages: ['hi'] },
    });

    expect(response.statusCode).toBe(403);
  });
});

describe('selective regeneration', () => {
  it('queues only the named segments', async () => {
    const response = await callRoute(route(translationRegenerateRoute), {
      method: 'POST',
      token: tokenFor(alice),
      body: { project_id: projectId, language: 'hi', segment_ids: [segmentIds[1]], tone: 'formal' },
    });

    expect(response.statusCode).toBe(202);
    const job = await db.query<{ payload: Record<string, unknown> }>(
      `select payload from dubbing_jobs where id = $1`,
      [response.json().job.id],
    );
    expect(job.rows[0].payload).toMatchObject({
      kind: 'translate',
      target_languages: ['hi'],
      segment_ids: [Number(segmentIds[1])],
      intent: 'regenerate',
      tone: 'formal',
    });
  });

  it('queues only the flagged segments when asked', async () => {
    const response = await callRoute(route(translationRegenerateRoute), {
      method: 'POST',
      token: tokenFor(alice),
      body: { project_id: projectId, language: 'hi', only_flagged: true },
    });

    expect(response.statusCode).toBe(202);
    const job = await db.query<{ payload: Record<string, unknown> }>(
      `select payload from dubbing_jobs where id = $1`,
      [response.json().job.id],
    );
    expect(job.rows[0].payload).toMatchObject({ only_flagged: true });
  });

  it('refuses a regeneration that names nothing to regenerate', async () => {
    const response = await callRoute(route(translationRegenerateRoute), {
      method: 'POST',
      token: tokenFor(alice),
      body: { project_id: projectId, language: 'hi' },
    });

    expect(response.statusCode).toBe(422);
    expect(JSON.stringify(response.json())).toContain('segment_ids or set only_flagged');
  });
});
