/**
 * Request validation (SEC-006).
 *
 * Two classes of bug are prevented here:
 *   1. Malformed/oversized input reaching the database or a provider.
 *   2. The client writing state it does not own. The old API accepted `status`, `progress`,
 *      `stage`, `credits_minutes` and `user_email` from the browser (defects D-02, D-06, D-07);
 *      those keys are now rejected loudly instead of being silently honoured.
 */
import { z } from 'zod';
import { badRequest, unprocessable } from './http.js';

const languageCode = z.string().regex(/^[a-z]{2,3}$/, 'must be a two- or three-letter language code');
const identifier = z.number().int().positive();
const identifierFromString = z
  .string()
  .regex(/^\d{1,12}$/, 'must be a numeric id')
  .transform((value) => Number(value));

/** Fields that belong to the server, a worker or the billing provider. */
export const SERVER_OWNED_PROJECT_FIELDS = [
  'status',
  'progress',
  'stage',
  'user_email',
  'user_id',
  'credits_used',
  'reserved_minutes',
  'consumed_minutes',
  'translated_transcript',
  'original_transcript',
  'dubbed_video_url',
  'dubbed_audio_url',
  'error_code',
];

const httpsUrl = z
  .string()
  .max(2048)
  .refine((value) => {
    try {
      const url = new URL(value);
      return url.protocol === 'https:';
    } catch {
      return false;
    }
  }, 'must be an https URL');

export const projectCreateSchema = z.object({
  title: z.string().trim().min(2).max(200),
  target_language: languageCode,
  source_language: languageCode.optional(),
  video_url: httpsUrl,
  // Duration is measured by the ingest stage (ffprobe). A client may send it as a hint for
  // pre-flight feedback, but the pipeline never bills or schedules on it (D-22).
  duration_seconds: z.number().int().min(1).max(7200).optional(),
  voice_id: identifier.nullable().optional(),
  consent_attested: z.literal(true, {
    errorMap: () => ({ message: 'consent_attested must be true: you must own or be authorized to dub this media' }),
  }),
});

export const projectUpdateSchema = z.object({
  title: z.string().trim().min(2).max(200).optional(),
  voice_id: identifier.nullable().optional(),
});

export const subtitleUpdateSchema = z.object({
  translated_text: z.string().trim().min(1).max(2000).optional(),
  start_time: z.number().min(0).max(86400).optional(),
  end_time: z.number().min(0).max(86400).optional(),
});

const FILTER_KEYS = ['language_code', 'gender', 'category', 'search'];

export function parse(schema, input) {
  const result = schema.safeParse(input ?? {});
  if (!result.success) {
    const details = result.error.issues.map((issue) => ({
      path: issue.path.join('.') || '(root)',
      message: issue.message,
    }));
    throw badRequest('Invalid request payload', details);
  }
  return result.data;
}

/** Rejects unknown keys outright instead of silently dropping them (a dropped typo hides bugs). */
export function assertOnlyKeys(input, allowedKeys, label = 'body') {
  const unknown = Object.keys(input ?? {}).filter((key) => !allowedKeys.includes(key));
  if (unknown.length > 0) {
    throw badRequest(`Unknown ${label} field(s): ${unknown.join(', ')}`, { allowed: allowedKeys });
  }
}

/** Rejects attempts to write server-owned state, with a message that explains why. */
export function rejectServerOwnedFields(input, fields = SERVER_OWNED_PROJECT_FIELDS, label = 'project') {
  const attempted = Object.keys(input ?? {}).filter((key) => fields.includes(key));
  if (attempted.length > 0) {
    throw unprocessable(
      `${label} field(s) ${attempted.join(', ')} are server-owned and cannot be set by a client`,
      { attempted },
    );
  }
}

export function parseId(value, label = 'id') {
  const result = identifierFromString.safeParse(String(value ?? ''));
  if (!result.success) throw badRequest(`${label} must be a numeric id`);
  return result.data;
}

export function parseOptionalId(value, label = 'id') {
  if (value === undefined || value === null || value === '') return null;
  return parseId(value, label);
}

export function parseVoicesQuery(query = {}) {
  assertOnlyKeys(query, FILTER_KEYS, 'query');
  const filters = {};
  if (query.language_code !== undefined) filters.language_code = parse(languageCode, query.language_code);
  if (query.gender !== undefined) filters.gender = parse(z.enum(['male', 'female', 'neutral']), query.gender);
  if (query.category !== undefined) filters.category = parse(z.string().max(40), query.category);
  if (query.search !== undefined) filters.search = parse(z.string().max(80), query.search);
  return filters;
}

export const projectStatus = z.enum(['queued', 'processing', 'completed', 'failed', 'cancelled']);

export function parseProjectListQuery(query = {}) {
  assertOnlyKeys(query, ['id', 'status'], 'query');
  const status = query.status === undefined ? undefined : parse(projectStatus, query.status);
  return { id: parseOptionalId(query.id), status };
}
