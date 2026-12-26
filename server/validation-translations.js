/**
 * Validation for Phase 04 routes: translations, translation edits and selective regeneration.
 *
 * The language and tone lists are **not** written here by hand. They are read from
 * `server/translation-capabilities.json`, which the worker's capability registry exports
 * (`python -m dubverse_worker.mt.export_capabilities`), and `tests/translations-api.test.ts` fails if that
 * file is stale. The API therefore rejects a language the worker cannot translate into *before* a job is
 * queued, instead of queuing a job that is guaranteed to fail.
 *
 * Strict objects everywhere: an unknown key is a 422, not something ignored.
 */
import { readFileSync } from 'node:fs';
import { z } from 'zod';

export const CAPABILITIES = JSON.parse(
  readFileSync(new URL('./translation-capabilities.json', import.meta.url), 'utf8'),
);

export const TRANSLATION_LANGUAGES = Object.freeze(CAPABILITIES.languages.map((entry) => entry.code));
export const TRANSLATION_TONES = Object.freeze([...CAPABILITIES.tones]);
export const TRANSLATION_PROVIDERS = Object.freeze(Object.keys(CAPABILITIES.providers));

/** Canonical code for a language tag the API accepts, or null when it is not one we can produce. */
export function canonicalLanguage(value) {
  if (typeof value !== 'string') return null;
  const key = value.trim().toLowerCase().replace(/_/g, '-');
  const found = CAPABILITIES.languages.find(
    (entry) =>
      entry.code.toLowerCase() === key ||
      entry.english_name.toLowerCase() === key ||
      entry.code.toLowerCase().split('-')[0] === key,
  );
  return found ? found.code : null;
}

const languageSchema = z
  .string()
  .trim()
  .min(2)
  .max(16)
  .transform((value, ctx) => {
    const canonical = canonicalLanguage(value);
    if (!canonical) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        message: `language must be one of: ${TRANSLATION_LANGUAGES.join(', ')}`,
      });
      return z.NEVER;
    }
    return canonical;
  });

export const translationQuerySchema = z
  .object({
    project_id: z.coerce.number().int().positive(),
    language: languageSchema,
    include_runs: z.coerce.boolean().optional().default(false),
  })
  .strict();

export const translationRequestSchema = z
  .object({
    project_id: z.coerce.number().int().positive(),
    target_languages: z.array(languageSchema).min(1).max(4),
    source_language: languageSchema.optional(),
    tone: z.enum(TRANSLATION_TONES).optional().default('neutral'),
    glossary_id: z.coerce.number().int().positive().optional(),
    back_translate: z.boolean().optional().default(false),
  })
  .strict();

export const translationEditSchema = z
  .object({
    project_id: z.coerce.number().int().positive(),
    segment_id: z.coerce.number().int().positive(),
    language: languageSchema,
    // Matches `translation_segments_text_check`: text may be empty only when the row is missing/rejected,
    // and an edit can never make a row missing, so an edit of empty text is refused here.
    text: z.string().trim().min(1).max(4000),
  })
  .strict();

export const translationRegenerateSchema = z
  .object({
    project_id: z.coerce.number().int().positive(),
    language: languageSchema,
    segment_ids: z.array(z.coerce.number().int().positive()).min(1).max(500).optional(),
    only_flagged: z.boolean().optional().default(false),
    tone: z.enum(TRANSLATION_TONES).optional(),
    glossary_id: z.coerce.number().int().positive().optional(),
  })
  .strict()
  .refine((value) => Boolean(value.segment_ids?.length) || value.only_flagged, {
    message: 'name segment_ids or set only_flagged: a regeneration must say what to regenerate',
    path: ['segment_ids'],
  });
