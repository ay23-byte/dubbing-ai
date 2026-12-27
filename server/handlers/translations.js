/**
 * Translation routes (Phase 04).
 *
 * The product rules this file enforces:
 *
 *   - **A translation is not writable input.** `POST` only enqueues a `translate` job; no endpoint accepts
 *     translated text for storage except the review edit below, which is attributed to a person and
 *     re-checked by the worker's rules. This is what stops the Phase 01 defect (D-01, canned translations)
 *     from coming back through a new door.
 *   - **A flagged segment says why.** The response carries `status` (`machine|flagged|edited|missing|
 *     rejected`), the flags and the QA detail, so the UI can show a reviewer what to look at instead of a
 *     pass/fail badge.
 *   - **Staleness is visible.** Each row carries the hash of the source text it was translated from; when
 *     the transcript has since been corrected, the API reports the row as `stale` so nobody ships a dub of
 *     a sentence that no longer exists.
 *   - **Editing is attributed, and does not erase the reason for the review.** An edit stores the reviewer's
 *     text, marks the row `edited`, keeps the machine's flags on the row (they are history, not a verdict to
 *     be wiped) and writes the previous text plus who changed it into `translation_edits`. Re-running the
 *     quality rules on edited text is the worker's job — the rules live in Python (`mt/editor.py`) — and the
 *     API says so rather than implying an edit was verified here.
 */
import { createHash } from 'node:crypto';
import { z } from 'zod';
import { notConfigured, notFound, unprocessable } from '../http.js';
import { parseId } from '../validation.js';
import { requireProjectAccess } from '../tenancy.js';
import { parseOrThrow } from '../validation-tenancy.js';
import {
  translationEditSchema,
  translationQuerySchema,
  translationRegenerateSchema,
  translationRequestSchema,
} from '../validation-translations.js';

const segmentSchema = z.object({
  id: z.number(),
  transcript_segment_id: z.number(),
  sequence: z.number(),
  start_ms: z.number(),
  end_ms: z.number(),
  source_text: z.string(),
  text: z.string(),
  language: z.string(),
  speaker_label: z.string().nullable(),
  status: z.enum(['machine', 'flagged', 'edited', 'missing', 'rejected']),
  flags: z.array(z.string()),
  qa: z.record(z.any()),
  confidence: z.number().nullable(),
  provider: z.string().nullable(),
  model: z.string().nullable(),
  tone: z.string().nullable(),
  prompt_version: z.string().nullable(),
  transliteration: z.string().nullable(),
  pronunciation: z.string().nullable(),
  edit_count: z.number(),
  edited_at: z.string().datetime().nullable(),
  /** True when the transcript text has changed since this row was translated. */
  stale: z.boolean(),
});

const runSchema = z.object({
  id: z.number(),
  status: z.enum(['running', 'succeeded', 'flagged', 'failed']),
  source_language: z.string(),
  target_language: z.string(),
  tone: z.string(),
  provider: z.string().nullable(),
  model: z.string().nullable(),
  prompt_version: z.string().nullable(),
  segment_count: z.number(),
  translated_count: z.number(),
  flagged_count: z.number(),
  error_count: z.number(),
  cost_usd: z.number().nullable(),
  cost_status: z.enum(['known', 'unknown', 'free']),
  latency_ms: z.number().nullable(),
  error_code: z.string().nullable(),
  error_message: z.string().nullable(),
  quality: z.record(z.any()),
  created_at: z.string().datetime(),
});

const translationSchema = z.object({
  project_id: z.number(),
  language: z.string(),
  segments: z.array(segmentSchema),
  latest_run: runSchema.nullable(),
  counts: z.object({
    segments: z.number(),
    machine: z.number(),
    flagged: z.number(),
    edited: z.number(),
    missing: z.number(),
    stale: z.number(),
  }),
});

function store(ctx) {
  if (!ctx.deps?.store) throw notConfigured('Translation data');
  return ctx.deps.store;
}

/**
 * SHA-256 of the exact text, hex — the same digest the worker stores in `translation_segments.source_hash`
 * (`mt/types.py: TranslationSegment.source_hash`). Comparing here is what turns "the transcript was
 * corrected after this translation" into a visible `stale` flag instead of a silent mismatch.
 */
export function sourceHash(text) {
  return createHash('sha256').update(String(text ?? ''), 'utf8').digest('hex');
}

function isStale(row) {
  if (!row.source_hash) return false;
  return row.source_hash !== sourceHash(row.source_text);
}

function toNumber(value) {
  if (value === null || value === undefined) return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

export function segmentRow(row) {
  return {
    id: Number(row.id),
    transcript_segment_id: Number(row.transcript_segment_id),
    sequence: Number(row.sequence),
    start_ms: Number(row.start_ms),
    end_ms: Number(row.end_ms),
    source_text: row.source_text ?? '',
    text: row.text ?? '',
    language: row.language,
    speaker_label: row.speaker_label ?? null,
    status: row.status,
    flags: Array.isArray(row.flags) ? row.flags : [],
    qa: row.qa && typeof row.qa === 'object' ? row.qa : {},
    confidence: toNumber(row.confidence),
    provider: row.provider ?? null,
    model: row.model ?? null,
    tone: row.tone ?? null,
    prompt_version: row.prompt_version ?? null,
    transliteration: row.transliteration ?? null,
    pronunciation: row.pronunciation ?? null,
    edit_count: Number(row.edit_count ?? 0),
    edited_at: row.edited_at ? new Date(row.edited_at).toISOString() : null,
    stale: Boolean(row.stale),
  };
}

export function runRow(row) {
  if (!row) return null;
  return {
    id: Number(row.id),
    status: row.status,
    source_language: row.source_language,
    target_language: row.target_language,
    tone: row.tone,
    provider: row.provider ?? null,
    model: row.model ?? null,
    prompt_version: row.prompt_version ?? null,
    segment_count: Number(row.segment_count ?? 0),
    translated_count: Number(row.translated_count ?? 0),
    flagged_count: Number(row.flagged_count ?? 0),
    error_count: Number(row.error_count ?? 0),
    cost_usd: toNumber(row.cost_usd),
    cost_status: row.cost_status ?? 'unknown',
    latency_ms: toNumber(row.latency_ms),
    error_code: row.error_code ?? null,
    error_message: row.error_message ?? null,
    quality: row.quality && typeof row.quality === 'object' ? row.quality : {},
    created_at: new Date(row.created_at).toISOString(),
  };
}

function countSegments(segments) {
  return {
    segments: segments.length,
    machine: segments.filter((segment) => segment.status === 'machine').length,
    flagged: segments.filter((segment) => segment.status === 'flagged').length,
    edited: segments.filter((segment) => segment.status === 'edited').length,
    missing: segments.filter((segment) => segment.status === 'missing' || segment.status === 'rejected').length,
    stale: segments.filter((segment) => segment.stale).length,
  };
}

/**
 * One recorded edit, as the history view shows it.
 *
 * Phase 11 added this schema: the route returned `{ project_id, language, edits }` with no declared
 * response, so the OpenAPI document described the endpoint as returning anything at all while the client
 * relied on these exact fields. A contract test now fails on any handler without a response schema.
 */
const translationEditsResponse = z
  .object({
    project_id: z.number().int().positive(),
    language: z.string(),
    edits: z.array(
      z.object({
        id: z.number().int(),
        translation_segment_id: z.number().int(),
        previous_text: z.string(),
        text: z.string(),
        actor: z.string().nullable(),
        created_at: z.union([z.string(), z.date()]),
      }),
    ),
  })
  .strict();

export const translationHistoryRoute = {
  methods: ['GET'],
  response: translationEditsResponse,
  async run(ctx) {
    const data = store(ctx);
    const projectId = parseId(ctx.query.project_id, 'project_id');
    const language = String(ctx.query.language ?? '').trim();
    if (!language) throw unprocessable('language is required');
    const segmentId = ctx.query.segment_id ? parseId(ctx.query.segment_id, 'segment_id') : undefined;
    const edits = await data.listTranslationEdits(ctx.user?.id, { projectId, language, segmentId });
    return { body: { project_id: projectId, language, edits } };
  },
};

export const translationRoute = {
  methods: ['GET', 'PATCH'],
  response: z.union([translationSchema, z.object({ segment: segmentSchema, changed: z.boolean() })]),
  rateLimit: { limit: 600, windowSeconds: 3600, scope: 'user' },

  async run(ctx) {
    const db = store(ctx);
    const actor = ctx.user.id;

    if (ctx.req.method === 'GET') {
      const query = parseOrThrow(translationQuerySchema, ctx.query);
      await requireProjectAccess(db, actor, query.project_id, 'viewer');

      const segments = (await db.listTranslationSegments(actor, query.project_id, query.language)).map((row) =>
        segmentRow({ ...row, stale: isStale(row) }),
      );
      const latestRun = query.include_runs
        ? runRow(await db.latestTranslationRun(actor, query.project_id, query.language))
        : null;

      return {
        body: {
          project_id: query.project_id,
          language: query.language,
          segments,
          latest_run: latestRun,
          counts: countSegments(segments),
        },
        headers: { 'Cache-Control': 'no-store' },
      };
    }

    const input = parseOrThrow(translationEditSchema, ctx.body);
    await requireProjectAccess(db, actor, input.project_id, 'editor');

    const result = await db.editTranslationSegment(
      actor,
      {
        projectId: input.project_id,
        segmentId: input.segment_id,
        language: input.language,
        text: input.text,
      },
      ctx.requestId,
    );
    if (!result) throw notFound('Translated segment not found');

    ctx.log.info('translation.edited', {
      projectId: input.project_id,
      segmentId: input.segment_id,
      language: input.language,
      changed: result.changed,
    });

    return {
      body: { segment: segmentRow({ ...result.segment, stale: isStale(result.segment) }), changed: result.changed },
    };
  },
};

const jobResponse = z.object({
  job: z.object({ id: z.string(), status: z.string(), created_at: z.string().datetime() }),
  message: z.string(),
});

/** Fail closed when no translation provider is configured: nothing is queued, and the reason is given. */
function requireTranslationProvider(ctx) {
  const provider = ctx.config?.providers?.mt;
  if (!provider) {
    throw notConfigured('Translation', 'no translation provider is configured on this deployment');
  }
  return provider;
}

export const translationRequestRoute = {
  methods: ['POST'],
  response: jobResponse,
  rateLimit: { limit: 60, windowSeconds: 3600, scope: 'user' },

  async run(ctx) {
    const db = store(ctx);
    const actor = ctx.user.id;
    const input = parseOrThrow(translationRequestSchema, ctx.body);

    await requireProjectAccess(db, actor, input.project_id, 'editor');
    const provider = requireTranslationProvider(ctx);

    let job;
    try {
      job = await db.queueTranslation(
        actor,
        {
          projectId: input.project_id,
          targetLanguages: input.target_languages,
          sourceLanguage: input.source_language,
          tone: input.tone,
          glossaryId: input.glossary_id,
          backTranslate: input.back_translate,
        },
        ctx.requestId,
      );
    } catch (error) {
      if (error?.code === 'NO_TRANSCRIPT') {
        throw unprocessable('This project has no transcript to translate', { code: 'NO_TRANSCRIPT' });
      }
      throw error;
    }
    if (!job) throw notFound('Project not found');

    return {
      status: 202,
      body: {
        job: { id: job.id, status: job.status, created_at: new Date(job.created_at).toISOString() },
        message:
          `Translation into ${input.target_languages.join(', ')} queued with provider ${provider}. ` +
          'The worker will store translated segments and a quality report when the run completes.',
      },
    };
  },
};

export const translationRegenerateRoute = {
  methods: ['POST'],
  response: jobResponse,
  rateLimit: { limit: 60, windowSeconds: 3600, scope: 'user' },

  async run(ctx) {
    const db = store(ctx);
    const actor = ctx.user.id;
    const input = parseOrThrow(translationRegenerateSchema, ctx.body);

    await requireProjectAccess(db, actor, input.project_id, 'editor');
    const provider = requireTranslationProvider(ctx);

    const job = await db.queueTranslation(
      actor,
      {
        projectId: input.project_id,
        targetLanguages: [input.language],
        tone: input.tone,
        glossaryId: input.glossary_id,
        segmentIds: input.segment_ids,
        onlyFlagged: input.only_flagged,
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
          'Selective regeneration queued with provider ' +
          `${provider}. Segments you edited by hand are preserved unless you named them explicitly.`,
      },
    };
  },
};
