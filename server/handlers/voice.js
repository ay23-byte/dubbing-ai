/**
 * Voice routes (Phase 05).
 *
 * The product rules this file enforces:
 *
 *   - **Audio is not writable input.** `POST` only enqueues a `synthesize` job. No endpoint accepts audio
 *     bytes from a client, which is what keeps a dub traceable to a provider, a model and a voice.
 *   - **A clip carries its evidence.** The response reports the status (`pending|ok|flagged|failed|
 *     skipped`), the measured numbers (peak, RMS, clipping, silence, WER, consistency), the SHA-256 of the
 *     exact bytes and whether the clip came from the cache. "Generated" and "verified" are different facts
 *     and the API never conflates them.
 *   - **A run that left segments unresolved is failed, and says which.** A dub with a silent line is not a
 *     successful dub, so `unresolved` is part of the contract rather than a log line.
 *   - **Nothing here claims a language is verified.** Verification is a measurement recorded in
 *     `docs/phase05/`; the API reports what the worker measured for *this* project and nothing more.
 */
import { z } from 'zod';
import { notConfigured, notFound, unprocessable } from '../http.js';
import { requireProjectAccess } from '../tenancy.js';
import { parseOrThrow } from '../validation-tenancy.js';
import {
  CAPABILITIES,
  pronunciationSchema,
  synthesisRequestSchema,
  voiceQuerySchema,
  voiceRegenerateSchema,
} from '../validation-voice.js';

const clipSchema = z.object({
  id: z.number(),
  sequence: z.number().nullable(),
  start_ms: z.number(),
  end_ms: z.number(),
  text: z.string(),
  spoken_text: z.string().nullable(),
  speaker_label: z.string().nullable(),
  voice_label: z.string().nullable(),
  provider: z.string().nullable(),
  model: z.string().nullable(),
  language: z.string().nullable(),
  sample_rate: z.number().nullable(),
  status: z.enum(['pending', 'ok', 'flagged', 'failed', 'skipped']),
  flags: z.array(z.string()),
  qa: z.record(z.any()),
  peak: z.number().nullable(),
  rms: z.number().nullable(),
  clipping_ratio: z.number().nullable(),
  silence_ratio: z.number().nullable(),
  wer: z.number().nullable(),
  consistency: z.number().nullable(),
  clip_sha256: z.string().nullable(),
  bytes: z.number().nullable(),
  cached: z.boolean(),
  attempts: z.number(),
  regenerated: z.number(),
  /** True only when the clip is verified: `ok`, or `flagged` with every flag shown to the reviewer. */
  verified: z.boolean(),
});

const runSchema = z.object({
  id: z.number(),
  status: z.enum(['running', 'succeeded', 'flagged', 'failed']),
  language: z.string(),
  spoken_language: z.string().nullable(),
  tone: z.string(),
  emotion: z.string(),
  rate: z.number(),
  provider: z.string().nullable(),
  model: z.string().nullable(),
  voice_ids: z.array(z.string()),
  segment_count: z.number(),
  ok_count: z.number(),
  flagged_count: z.number(),
  failed_count: z.number(),
  chars: z.number(),
  audio_ms: z.number(),
  cache_hits: z.number(),
  requests: z.number(),
  retries: z.number(),
  latency_ms: z.number().nullable(),
  cost_usd: z.number().nullable(),
  cost_status: z.enum(['known', 'unknown', 'free']),
  quality: z.record(z.any()),
  notes: z.array(z.string()),
  unresolved: z.array(z.number()),
  error_code: z.string().nullable(),
  error_message: z.string().nullable(),
  created_at: z.string().datetime(),
});

const voiceSchema = z.object({
  project_id: z.number(),
  language: z.string(),
  clips: z.array(clipSchema),
  latest_run: runSchema.nullable(),
  counts: z.object({
    clips: z.number(),
    ok: z.number(),
    flagged: z.number(),
    failed: z.number(),
    cached: z.number(),
    unverified: z.number(),
  }),
});

const jobResponse = z.object({
  job: z.object({ id: z.string(), status: z.string(), created_at: z.string().datetime() }),
  message: z.string(),
});

const pronunciationResponse = z.object({
  entry: pronunciationSchema.omit({ project_id: true }).extend({ id: z.number() }),
  message: z.string(),
});

function store(ctx) {
  if (!ctx.deps?.store) throw notConfigured('Voice data');
  return ctx.deps.store;
}

function toNumber(value) {
  if (value === null || value === undefined) return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function toArray(value) {
  if (Array.isArray(value)) return value;
  return [];
}

/** Fail closed when no voice provider is configured: nothing is queued, and the reason is given. */
function requireVoiceProvider(ctx) {
  const provider = ctx.config?.providers?.tts;
  if (!provider) {
    throw notConfigured('Synthesis', 'no voice provider is configured on this deployment');
  }
  return provider;
}

export function clipRow(row) {
  return {
    id: Number(row.id),
    sequence: row.sequence === null || row.sequence === undefined ? null : Number(row.sequence),
    start_ms: Number(row.start_ms),
    end_ms: Number(row.end_ms),
    text: row.text ?? '',
    spoken_text: row.spoken_text ?? null,
    speaker_label: row.speaker_label ?? null,
    voice_label: row.voice_label ?? null,
    provider: row.provider ?? null,
    model: row.model ?? null,
    language: row.language ?? null,
    sample_rate: toNumber(row.sample_rate),
    status: row.status ?? 'pending',
    flags: toArray(row.flags),
    qa: row.qa && typeof row.qa === 'object' ? row.qa : {},
    peak: toNumber(row.peak),
    rms: toNumber(row.rms),
    clipping_ratio: toNumber(row.clipping_ratio),
    silence_ratio: toNumber(row.silence_ratio),
    wer: toNumber(row.wer),
    consistency: toNumber(row.consistency),
    clip_sha256: row.clip_sha256 ?? null,
    bytes: toNumber(row.bytes),
    cached: Boolean(row.cached),
    attempts: Number(row.attempts ?? 0),
    regenerated: Number(row.regenerated ?? 0),
    // Verified means a machine measured it and it passed; a flagged clip is *inspectable*, not approved.
    verified: row.status === 'ok',
  };
}

export function voiceRunRow(row) {
  if (!row) return null;
  return {
    id: Number(row.id),
    status: row.status,
    language: row.language,
    spoken_language: row.spoken_language ?? null,
    tone: row.tone,
    emotion: row.emotion,
    rate: toNumber(row.rate) ?? 1,
    provider: row.provider ?? null,
    model: row.model ?? null,
    voice_ids: toArray(row.voice_ids),
    segment_count: Number(row.segment_count ?? 0),
    ok_count: Number(row.ok_count ?? 0),
    flagged_count: Number(row.flagged_count ?? 0),
    failed_count: Number(row.failed_count ?? 0),
    chars: Number(row.chars ?? 0),
    audio_ms: Number(row.audio_ms ?? 0),
    cache_hits: Number(row.cache_hits ?? 0),
    requests: Number(row.requests ?? 0),
    retries: Number(row.retries ?? 0),
    latency_ms: toNumber(row.latency_ms),
    cost_usd: toNumber(row.cost_usd),
    cost_status: row.cost_status ?? 'unknown',
    quality: row.quality && typeof row.quality === 'object' ? row.quality : {},
    notes: toArray(row.notes),
    unresolved: toArray(row.unresolved).map(Number),
    error_code: row.error_code ?? null,
    error_message: row.error_message ?? null,
    created_at: new Date(row.created_at).toISOString(),
  };
}

function countClips(clips) {
  return {
    clips: clips.length,
    ok: clips.filter((clip) => clip.status === 'ok').length,
    flagged: clips.filter((clip) => clip.status === 'flagged').length,
    failed: clips.filter((clip) => clip.status === 'failed').length,
    cached: clips.filter((clip) => clip.cached).length,
    unverified: clips.filter((clip) => !clip.verified && clip.status !== 'ok').length,
  };
}

export const voiceRoute = {
  methods: ['GET'],
  response: voiceSchema,
  rateLimit: { limit: 600, windowSeconds: 3600, scope: 'user' },

  async run(ctx) {
    const db = store(ctx);
    const query = parseOrThrow(voiceQuerySchema, ctx.query);
    await requireProjectAccess(db, ctx.user.id, query.project_id, 'viewer');

    const clips = (await db.listVoiceClips(ctx.user.id, query.project_id, query.language)).map(clipRow);
    const latestRun = query.include_runs
      ? voiceRunRow(await db.latestVoiceRun(ctx.user.id, query.project_id, query.language))
      : null;

    return {
      body: {
        project_id: query.project_id,
        language: query.language,
        clips,
        latest_run: latestRun,
        counts: countClips(clips),
      },
      headers: { 'Cache-Control': 'no-store' },
    };
  },
};

export const voiceRequestRoute = {
  methods: ['POST'],
  response: jobResponse,
  rateLimit: { limit: 60, windowSeconds: 3600, scope: 'user' },

  async run(ctx) {
    const db = store(ctx);
    const input = parseOrThrow(synthesisRequestSchema, ctx.body);

    await requireProjectAccess(db, ctx.user.id, input.project_id, 'editor');
    const provider = requireVoiceProvider(ctx);

    let job;
    try {
      job = await db.queueVoiceRun(
        ctx.user.id,
        {
          projectId: input.project_id,
          language: input.language,
          tone: input.tone,
          emotion: input.emotion,
          rate: input.rate,
          voices: input.voices,
          segmentIds: input.segment_ids,
          regenerationRounds: input.regeneration_rounds,
          pronounce: input.pronounce,
        },
        ctx.requestId,
      );
    } catch (error) {
      if (error?.code === 'NO_TRANSCRIPT') {
        throw unprocessable('This project has no transcript to speak', { code: 'NO_TRANSCRIPT' });
      }
      if (error?.code === 'NO_TRANSLATION') {
        throw unprocessable('This project has no translation in that language yet', { code: 'NO_TRANSLATION' });
      }
      throw error;
    }
    if (!job) throw notFound('Project not found');

    return {
      status: 202,
      body: {
        job: { id: job.id, status: job.status, created_at: new Date(job.created_at).toISOString() },
        message:
          `Synthesis in ${input.language} queued with provider ${provider}. ` +
          'Each clip is re-transcribed and measured before the run is reported complete; segments that fail ' +
          'after regeneration fail the run rather than shipping silently.',
      },
    };
  },
};

export const voiceRegenerateRoute = {
  methods: ['POST'],
  response: jobResponse,
  rateLimit: { limit: 60, windowSeconds: 3600, scope: 'user' },

  async run(ctx) {
    const db = store(ctx);
    const input = parseOrThrow(voiceRegenerateSchema, ctx.body);

    await requireProjectAccess(db, ctx.user.id, input.project_id, 'editor');
    const provider = requireVoiceProvider(ctx);

    const job = await db.queueVoiceRun(
      ctx.user.id,
      {
        projectId: input.project_id,
        language: input.language,
        tone: input.tone,
        emotion: input.emotion,
        segmentIds: input.segment_ids,
        onlyFlagged: input.only_flagged,
        regenerationRounds: 1,
      },
      ctx.requestId,
      { intent: 'regenerate' },
    );
    if (!job) throw notFound('Project not found');

    return {
      status: 202,
      body: {
        job: { id: job.id, status: job.status, created_at: new Date(job.created_at).toISOString() },
        message:
          `Re-rendering queued with provider ${provider}. Clips you did not name keep the audio a reviewer ` +
          'already heard, including their stored checksum.',
      },
    };
  },
};

/**
 * The capability report the UI reads: which voices exist, what they are licensed for, and what this
 * deployment can currently run. `configured` is not `verified`, and the response says so.
 */
export const voiceCapabilitiesRoute = {
  methods: ['GET'],
  response: z.object({
    languages: z.array(z.string()),
    tones: z.array(z.string()),
    emotions: z.array(z.string()),
    providers: z.array(
      z.object({
        id: z.string(),
        configured: z.boolean(),
        detail: z.string(),
        voices: z.number(),
        licence: z.string().nullable(),
      }),
    ),
    voices: z.array(
      z.object({
        id: z.string(),
        name: z.string(),
        language: z.string(),
        gender: z.string(),
        licence: z.string(),
        commercial_use: z.enum(['allowed', 'requires_review', 'not_allowed']),
      }),
    ),
    cloning: z.object({ status: z.string(), detail: z.string() }),
    note: z.string(),
  }),
  rateLimit: { limit: 600, windowSeconds: 3600, scope: 'user' },

  async run() {
    return {
      body: {
        languages: CAPABILITIES.languages.map((entry) => entry.code),
        tones: [...CAPABILITIES.tones],
        emotions: [...CAPABILITIES.emotions],
        providers: Object.entries(CAPABILITIES.providers).map(([id, entry]) => ({
          id,
          configured: Boolean(entry.configured),
          detail: entry.configured_detail ?? '',
          voices: Array.isArray(entry.voices) ? entry.voices.length : 0,
          licence: entry.licence ?? entry.models?.[0]?.licence ?? null,
        })),
        voices: CAPABILITIES.voices.map((voice) => ({
          id: voice.id,
          name: voice.name,
          language: voice.language,
          gender: voice.gender,
          licence: voice.licence,
          commercial_use: voice.commercial_use,
        })),
        cloning: CAPABILITIES.cloning,
        note:
          'Configured means this deployment could try; it is not a claim that output was measured. ' +
          'Language verification lives in docs/phase05/ and is never inferred from this list.',
      },
      headers: { 'Cache-Control': 'private, max-age=60' },
    };
  },
};

export const pronunciationRoute = {
  methods: ['POST'],
  response: pronunciationResponse,
  rateLimit: { limit: 120, windowSeconds: 3600, scope: 'user' },

  async run(ctx) {
    const db = store(ctx);
    if (!ctx.deps?.store?.upsertPronunciation) throw notConfigured('Pronunciation data');
    const input = parseOrThrow(pronunciationSchema, ctx.body);
    const projectId = input.project_id;
    await requireProjectAccess(db, ctx.user.id, projectId, 'editor');

    const entry = await db.upsertPronunciation(ctx.user.id, {
      projectId,
      language: input.language,
      term: input.term,
      spoken: input.spoken,
      kind: input.kind ?? 'term',
      note: input.note,
    });
    if (!entry) throw notFound('Project not found');

    ctx.log.info('voice.pronunciation_saved', { projectId, language: input.language, term: input.term });

    return {
      status: 201,
      body: {
        entry: {
          id: Number(entry.id),
          language: input.language,
          term: input.term,
          spoken: input.spoken,
          kind: input.kind ?? 'term',
          note: input.note,
        },
        message: 'Saved. The next synthesis in this language will use it.',
      },
    };
  },
};
