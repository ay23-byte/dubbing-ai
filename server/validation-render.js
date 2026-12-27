/**
 * Phase 07 render-export input validation.
 *
 * The renderer is the only writer of these rows, but "the renderer is trusted" is not a schema: the shapes
 * below are what the API accepts, and every field that a verification claim depends on is required rather
 * than optional. A `video` export without a frame size, or a verified export without gate results, is refused
 * with a 422 instead of being stored and quietly believed later.
 */
import { z } from 'zod';

export const EXPORT_KINDS = /** @type {const} */ ([
  'video',
  'audio',
  'mp3',
  'wav',
  'srt',
  'vtt',
  'ass',
  'txt',
  'transcript',
]);

export const RENDER_PROFILES = /** @type {const} */ ([
  'source',
  '720p',
  '1080p',
  '4k',
  'vertical_720p',
  'vertical_1080p',
  'square_1080p',
]);

export const EXPORT_STATUSES = /** @type {const} */ (['pending', 'ready', 'verified', 'failed', 'cancelled']);

/** Gate names the renderer reports. A key outside this list is rejected rather than passed through. */
export const GATE_NAMES = /** @type {const} */ ([
  'file_integrity',
  'streams_present',
  'codec_and_resolution',
  'duration_consistency',
  'audio_synchronisation',
  'subtitle_validity',
  'burned_in_visible',
  'decode_clean',
]);

const sha256 = z.string().regex(/^[0-9a-f]{64}$/, 'sha256 must be 64 lowercase hex characters');

//: Every gate the renderer reports, keyed by name. An unknown key is a 422: a verifier that invents a gate is
//: reporting something the API cannot interpret, and silently storing it would make "all gates passed" a lie.
const gatesSchema = z.record(z.string(), z.boolean()).superRefine((value, ctx) => {
  for (const name of Object.keys(value)) {
    if (!GATE_NAMES.includes(name)) {
      ctx.addIssue({ code: 'custom', message: `unknown gate "${name}"` });
    }
  }
});

export const verificationSchema = z
  .object({
    gates: gatesSchema,
    passed: z.boolean(),
    render_seconds: z.number().nonnegative().optional(),
    verified_at: z.string().datetime().optional(),
  })
  .strict();

export const exportCreateSchema = z
  .object({
    workspace_id: z.string().uuid(),
    project_id: z.coerce.number().int().positive(),
    kind: z.enum(EXPORT_KINDS),
    object_key: z.string().min(1),
    bucket: z.enum(['media', 'artefacts']).default('artefacts'),
    bytes: z.number().int().nonnegative().optional(),
    language: z.string().min(2).max(35).optional(),
    profile: z.enum(RENDER_PROFILES).optional(),
    width: z.number().int().positive().max(16384).optional(),
    height: z.number().int().positive().max(16384).optional(),
    duration_ms: z.number().int().positive().optional(),
    sha256: sha256.optional(),
    batch_id: z.string().uuid().optional(),
    status: z.enum(EXPORT_STATUSES).default('ready'),
    verification: verificationSchema.optional(),
    error_code: z.string().min(1).max(64).optional(),
  })
  .strict()
  .superRefine((value, ctx) => {
    // A verified artefact must carry evidence, and the evidence must agree with the verdict. This is the rule
    // the phase brief states as "verified means the gates ran and passed", not "the renderer said so".
    if (value.status === 'verified') {
      if (!value.verification) {
        ctx.addIssue({ code: 'custom', path: ['verification'], message: 'a verified export needs gate results' });
      } else if (value.verification.passed !== true) {
        ctx.addIssue({ code: 'custom', path: ['verification', 'passed'], message: 'verified export reports failing gates' });
      } else if (Object.values(value.verification.gates).some((passed) => passed === false)) {
        ctx.addIssue({ code: 'custom', path: ['verification', 'gates'], message: 'verified export has a failed gate' });
      }
    }
    if (value.status === 'failed' && !value.error_code) {
      ctx.addIssue({ code: 'custom', path: ['error_code'], message: 'a failed export needs an error code' });
    }
    if (value.kind === 'video' && (!value.width || !value.height)) {
      ctx.addIssue({ code: 'custom', path: ['width'], message: 'a video export needs its frame size' });
    }
    if (value.kind === 'audio' || value.kind === 'mp3' || value.kind === 'wav') {
      if (!value.duration_ms) {
        ctx.addIssue({ code: 'custom', path: ['duration_ms'], message: 'an audio export needs its duration' });
      }
    }
  });

export const projectCompleteSchema = z
  .object({
    workspace_id: z.string().uuid(),
    project_id: z.coerce.number().int().positive(),
  })
  .strict();
