/**
 * Response contracts (FND-004 / API versioning).
 *
 * Request bodies are validated before a handler runs (`server/validation.js`). This module does the
 * other half: it declares the shape each success response must have, so a handler that starts
 * returning a different shape fails loudly in the API layer instead of silently breaking a client.
 *
 * Schemas are deliberately *loose* about unknown columns — Supabase rows carry extra fields and
 * adding a column must not be a breaking change — but strict about the fields the frontend depends
 * on. A violation is a 500 `CONTRACT_VIOLATION` and is logged: it is a server bug, never a user
 * error.
 */
import { z } from 'zod';

export const API_VERSION = '1';

const id = z.number().int().positive();
const isoish = z.string().min(1);
const progress = z.number().min(0).max(100);

export const languageSchema = z.looseObject({
  id,
  code: z.string().min(2),
  name: z.string().min(1),
});

export const voiceSchema = z.looseObject({
  id,
  name: z.string().min(1),
  language_code: z.string().min(2),
});

export const planSchema = z.looseObject({
  id,
  name: z.string().min(1),
  price_monthly: z.union([z.number(), z.string()]),
  credits_per_month: z.number(),
});

export const creditPackSchema = z.looseObject({
  id,
  name: z.string().min(1),
  minutes: z.number(),
  price: z.union([z.number(), z.string()]),
});

export const testimonialSchema = z.looseObject({ id, name: z.string().min(1) });

export const projectSchema = z.looseObject({
  id,
  title: z.string(),
  status: z.enum(['queued', 'processing', 'completed', 'failed', 'cancelled']),
  progress,
  target_language: z.string().min(2),
  source_language: z.string().min(2),
  user_email: z.string().min(3),
});

export const subtitleSchema = z.looseObject({
  id,
  project_id: id,
  start_time: z.number().nonnegative(),
  end_time: z.number().nonnegative(),
  translated_text: z.string(),
});

export const walletSchema = z.looseObject({
  email: z.string().min(3),
  credits_minutes: z.union([z.number(), z.string()]),
});

export const purchaseSchema = z.looseObject({
  id,
  item_name: z.string(),
  status: z.string().min(1),
});

export const okSchema = z.looseObject({ ok: z.literal(true) });

export const capabilitiesSchema = z.looseObject({
  auth: z.boolean(),
  database: z.boolean(),
  billing: z.boolean(),
  pipeline: z.boolean(),
  providers: z.looseObject({
    asr: z.string(),
    mt: z.string(),
    tts: z.string(),
    separation: z.string(),
  }),
  spendCapUsd: z.number(),
});

export const systemStatusSchema = z.looseObject({
  service: z.string().min(1),
  version: z.string().min(1),
  time: isoish,
  capabilities: capabilitiesSchema,
});

/** Prometheus text exposition. Declared so the route keeps a contract even though the body is not JSON. */
export const metricsScrapeSchema = z.string().min(1);

export const healthSchema = z.looseObject({
  status: z.literal('ok'),
  service: z.string().min(1),
  version: z.string().min(1),
  uptimeSeconds: z.number().nonnegative(),
  time: isoish,
});

export const readinessSchema = z.looseObject({
  status: z.enum(['ready', 'not_ready']),
  checks: z.record(z.string(), z.looseObject({ ok: z.boolean(), detail: z.string() })),
  time: isoish,
});

export const checkoutSessionSchema = z.looseObject({ url: z.string().url() });

export const arrayOf = (schema) => z.array(schema);

/**
 * Validate a response body against a schema. Returns a list of human-readable violations
 * (empty when valid) so the caller can log them without throwing.
 *
 * @param {import('zod').ZodTypeAny} schema
 * @param {unknown} body
 * @returns {string[]}
 */
export function contractViolations(schema, body) {
  const result = schema.safeParse(body);
  if (result.success) return [];
  return result.error.issues.map((issue) => `${issue.path.join('.') || '(root)'}: ${issue.message}`);
}
