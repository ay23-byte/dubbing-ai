/**
 * Validation for Phase 05 voice routes: synthesis requests and selective regeneration.
 *
 * Like `validation-translations.js`, the language, tone and emotion lists are **not** written here by hand.
 * They are read from `server/tts-capabilities.json`, which the worker's capability registry exports
 * (`python -m dubverse_worker.tts.export_capabilities`), and `tests/voice-api.test.ts` fails if that file is
 * stale. A request for a language no configured voice can speak is therefore rejected *before* a job is
 * queued, instead of burning a model load to discover it.
 *
 * Strict objects everywhere: an unknown key is a 422, not something quietly ignored.
 */
import { readFileSync } from 'node:fs';
import { z } from 'zod';

export const CAPABILITIES = JSON.parse(readFileSync(new URL('./tts-capabilities.json', import.meta.url), 'utf8'));

export const VOICE_LANGUAGES = Object.freeze(CAPABILITIES.languages.map((entry) => entry.code));
export const VOICE_TONES = Object.freeze([...CAPABILITIES.tones]);
export const VOICE_EMOTIONS = Object.freeze([...CAPABILITIES.emotions]);
export const VOICE_PROVIDERS = Object.freeze(Object.keys(CAPABILITIES.providers));
export const VOICE_IDS = Object.freeze(CAPABILITIES.voices.map((voice) => voice.id));

/** Canonical code for a language tag the API accepts, or null when no voice in this build speaks it. */
export function canonicalVoiceLanguage(value) {
  if (typeof value !== 'string') return null;
  const key = value.trim().toLowerCase().replace(/_/g, '-');
  const found = CAPABILITIES.languages.find(
    (entry) =>
      entry.code.toLowerCase() === key ||
      entry.spoken_language.toLowerCase() === key ||
      entry.code.toLowerCase().split('-')[0] === key,
  );
  return found ? found.code : null;
}

/**
 * A voice is named `provider:id` everywhere. The provider prefix is not cosmetic: it is what makes the worker
 * render the line with *that* engine, and what stops a request from silently falling back to a different voice
 * that a client did not audition.
 */
const voiceIdSchema = z
  .string()
  .trim()
  .min(3)
  .max(80)
  .regex(/^[a-z0-9_]+\:[a-z0-9_]+$/, 'voice ids look like "kokoro:af_heart"');

const segmentIdsSchema = z.array(z.number().int().positive()).max(2000);

export const synthesisRequestSchema = z
  .object({
    project_id: z.number().int().positive(),
    language: z.string().trim().min(2).max(12),
    tone: z.enum(VOICE_TONES).optional(),
    emotion: z.enum(VOICE_EMOTIONS).optional(),
    rate: z.number().min(0.8).max(1.2).optional(),
    voices: z.record(voiceIdSchema).optional(),
    segment_ids: segmentIdsSchema.optional(),
    regeneration_rounds: z.number().int().min(0).max(2).optional(),
    pronounce: z.boolean().optional(),
    // Cloning is refused outright until a provider that can do it is enabled and consented; naming it here is
    // an explicit error, not a field that quietly does nothing.
    clone: z.boolean().optional(),
  })
  .strict()
  .superRefine((value, ctx) => {
    if (!canonicalVoiceLanguage(value.language)) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ['language'],
        message: `no verified voice speaks ${value.language}; supported: ${VOICE_LANGUAGES.join(', ')}`,
      });
    }
    if (value.clone) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ['clone'],
        message: 'voice cloning is not enabled on this deployment: no consented cloning provider is configured',
      });
    }
    for (const [speaker, voice] of Object.entries(value.voices ?? {})) {
      const known = CAPABILITIES.voices.find((entry) => entry.id === voice);
      if (!known) {
        ctx.addIssue({
          code: z.ZodIssueCode.custom,
          path: ['voices', speaker],
          message: `${voice} is not a stock voice in this build`,
        });
      }
    }
  });

export const voiceQuerySchema = z
  .object({
    project_id: z.coerce.number().int().positive(),
    language: z.string().trim().min(2).max(12),
    include_runs: z
      .union([z.boolean(), z.enum(['true', 'false', '1', '0'])])
      .optional()
      .transform((value) => value === true || value === 'true' || value === '1'),
  })
  .strict();

export const voiceRegenerateSchema = z
  .object({
    project_id: z.number().int().positive(),
    language: z.string().trim().min(2).max(12),
    segment_ids: segmentIdsSchema.optional(),
    only_flagged: z.boolean().optional(),
    tone: z.enum(VOICE_TONES).optional(),
    emotion: z.enum(VOICE_EMOTIONS).optional(),
  })
  .strict()
  .superRefine((value, ctx) => {
    if (!canonicalVoiceLanguage(value.language)) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ['language'],
        message: `no verified voice speaks ${value.language}`,
      });
    }
    if (!value.segment_ids?.length && !value.only_flagged) {
      ctx.addIssue({
        code: z.ZodIssueCode.custom,
        path: ['segment_ids'],
        message: 'name segment_ids or set only_flagged: a regeneration must target something',
      });
    }
  });

export const pronunciationSchema = z
  .object({
    project_id: z.number().int().positive(),
    language: z.string().trim().min(2).max(12),
    term: z.string().trim().min(1).max(160),
    spoken: z.string().trim().min(1).max(400),
    kind: z.enum(['term', 'phoneme', 'literal']).optional(),
    note: z.string().trim().max(400).optional(),
  })
  .strict();
