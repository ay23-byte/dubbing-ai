/**
 * Transcript routes (Phase 03).
 *
 * The product rule this file enforces: **a transcript is recognition output, never client input.**
 *
 *   - `GET`  returns the stored segments with their provenance (provider, model, language, confidence,
 *            word timings, speaker label) plus the latest transcription run;
 *   - `PATCH` corrects the text of one segment, marking it `source = 'edited'` and writing an audit row
 *            — the recognition output is not destroyed, the edit is layered on top and attributed;
 *   - `POST` asks for a re-transcription. It only enqueues a job; if no ASR provider can run, the worker
 *            puts the job back in the queue (rule R3). The API never invents a transcript.
 *
 * There is deliberately no endpoint that creates segments from a request body. That was the Phase 01
 * defect (D-01) that let canned translations be written into the database.
 */
import { z } from 'zod';
import { notConfigured, notFound, unprocessable } from '../http.js';
import { requireProjectAccess } from '../tenancy.js';
import { parseOrThrow } from '../validation-tenancy.js';
import {
  transcriptEditSchema,
  transcriptQuerySchema,
  transcriptRegenerateSchema,
} from '../validation-transcripts.js';

const segmentSchema = z.object({
  id: z.number(),
  sequence: z.number(),
  start_ms: z.number(),
  end_ms: z.number(),
  text: z.string(),
  language: z.string(),
  confidence: z.number().nullable(),
  speaker_label: z.string().nullable(),
  words: z.array(z.record(z.any())),
  source: z.enum(['asr', 'edited']),
  asr_provider: z.string().nullable(),
  asr_model: z.string().nullable(),
  edit_count: z.number(),
  edited_at: z.string().datetime().nullable(),
});

const runSchema = z.object({
  id: z.number(),
  status: z.enum(['queued', 'running', 'succeeded', 'empty', 'failed']),
  provider: z.string().nullable(),
  model: z.string().nullable(),
  language: z.string().nullable(),
  language_probability: z.number().nullable(),
  chunks: z.number(),
  segment_count: z.number(),
  word_count: z.number(),
  realtime_factor: z.number().nullable(),
  vad_detector: z.string().nullable(),
  silent_ratio: z.number().nullable(),
  error_code: z.string().nullable(),
  error_message: z.string().nullable(),
  created_at: z.string().datetime(),
});

const transcriptSchema = z.object({
  project_id: z.number(),
  segments: z.array(segmentSchema),
  latest_run: runSchema.nullable(),
  /** True when a segment was corrected by a human, so the UI can say so instead of implying ASR said it. */
  has_edits: z.boolean(),
});

function store(ctx) {
  if (!ctx.deps?.store) throw notConfigured('Transcript data');
  return ctx.deps.store;
}

/** Normalise numeric/decimal columns that pg returns as strings. */
function toNumber(value) {
  if (value === null || value === undefined) return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function segmentRow(row) {
  return {
    id: Number(row.id),
    sequence: Number(row.sequence),
    start_ms: Number(row.start_ms),
    end_ms: Number(row.end_ms),
    text: row.text,
    language: row.language,
    confidence: toNumber(row.confidence),
    speaker_label: row.speaker_label ?? null,
    words: Array.isArray(row.words) ? row.words : [],
    source: row.source,
    asr_provider: row.asr_provider ?? null,
    asr_model: row.asr_model ?? null,
    edit_count: Number(row.edit_count ?? 0),
    edited_at: row.edited_at ? new Date(row.edited_at).toISOString() : null,
  };
}

function runRow(row) {
  if (!row) return null;
  return {
    id: Number(row.id),
    status: row.status,
    provider: row.provider ?? null,
    model: row.model ?? null,
    language: row.language ?? null,
    language_probability: toNumber(row.language_probability),
    chunks: Number(row.chunks ?? 0),
    segment_count: Number(row.segment_count ?? 0),
    word_count: Number(row.word_count ?? 0),
    realtime_factor: toNumber(row.realtime_factor),
    vad_detector: row.vad_detector ?? null,
    silent_ratio: toNumber(row.silent_ratio),
    error_code: row.error_code ?? null,
    error_message: row.error_message ?? null,
    created_at: new Date(row.created_at).toISOString(),
  };
}

export const transcriptRoute = {
  methods: ['GET', 'PATCH'],
  response: z.union([transcriptSchema, z.object({ segment: segmentSchema, changed: z.boolean() })]),
  rateLimit: { limit: 600, windowSeconds: 3600, scope: 'user' },

  async run(ctx) {
    const db = store(ctx);
    const actor = ctx.user.id;

    if (ctx.req.method === 'GET') {
      const query = parseOrThrow(transcriptQuerySchema, ctx.query);
      await requireProjectAccess(db, actor, query.project_id, 'viewer');

      const segments = (await db.listTranscriptSegments(actor, query.project_id)).map(segmentRow);
      const latestRun = query.include_runs ? runRow(await db.latestTranscriptionRun(actor, query.project_id)) : null;

      return {
        body: {
          project_id: query.project_id,
          segments,
          latest_run: latestRun,
          has_edits: segments.some((segment) => segment.source === 'edited'),
        },
        headers: { 'Cache-Control': 'no-store' },
      };
    }

    const input = parseOrThrow(transcriptEditSchema, ctx.body);
    await requireProjectAccess(db, actor, input.project_id, 'editor');

    const result = await db.editTranscriptSegment(
      actor,
      { projectId: input.project_id, segmentId: input.segment_id, text: input.text },
      ctx.requestId,
    );
    if (!result) throw notFound('Transcript segment not found');

    ctx.log.info('transcript.edited', {
      projectId: input.project_id,
      segmentId: input.segment_id,
      changed: result.changed,
    });

    return { body: { segment: segmentRow(result.segment), changed: result.changed } };
  },
};

export const transcriptRegenerateRoute = {
  methods: ['POST'],
  response: z.object({
    job: z.object({
      id: z.string(),
      status: z.string(),
      created_at: z.string().datetime(),
    }),
    message: z.string(),
  }),
  rateLimit: { limit: 30, windowSeconds: 3600, scope: 'user' },

  async run(ctx) {
    const db = store(ctx);
    const actor = ctx.user.id;
    const input = parseOrThrow(transcriptRegenerateSchema, ctx.body);

    await requireProjectAccess(db, actor, input.project_id, 'editor');

    if (!ctx.config.pipelineConfigured) {
      // Fail closed and say why: nothing was queued, nothing will be produced.
      throw notConfigured('Re-transcription', 'no ASR provider is configured on this deployment');
    }

    let job;
    try {
      job = await db.queueTranscription(
        actor,
        { projectId: input.project_id, language: input.language, diarize: input.diarize },
        ctx.requestId,
      );
    } catch (error) {
      if (error?.code === 'NO_SOURCE_MEDIA') {
        throw unprocessable('This project has no source media to transcribe', { code: 'NO_SOURCE_MEDIA' });
      }
      throw error;
    }
    if (!job) throw notFound('Project not found');

    return {
      status: 202,
      body: {
        job: { id: job.id, status: job.status, created_at: new Date(job.created_at).toISOString() },
        message: 'Re-transcription queued. The worker will replace the transcript when the run completes.',
      },
    };
  },
};
