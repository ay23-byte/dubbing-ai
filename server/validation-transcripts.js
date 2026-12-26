/**
 * Validation for Phase 03 routes: transcripts, transcript edits and resumable uploads.
 *
 * Strict objects everywhere: an unknown key is a 422, not something silently ignored. Text limits match
 * the database constraint (`char_length(text) between 1 and 4000`), so a payload that passes here cannot
 * fail on a constraint afterwards.
 */
import { z } from 'zod';

export const projectIdSchema = z.object({ project_id: z.coerce.number().int().positive() }).strict();

export const transcriptQuerySchema = z
  .object({
    project_id: z.coerce.number().int().positive(),
    include_runs: z.coerce.boolean().optional().default(false),
  })
  .strict();

export const transcriptEditSchema = z
  .object({
    project_id: z.coerce.number().int().positive(),
    segment_id: z.coerce.number().int().positive(),
    text: z.string().trim().min(1).max(4000),
  })
  .strict();

export const transcriptRegenerateSchema = z
  .object({
    project_id: z.coerce.number().int().positive(),
    language: z
      .string()
      .regex(/^[a-z]{2,3}(-[A-Za-z0-9]{2,8})?$/, 'language must be a BCP-47 tag such as "en" or "hi-Latn"')
      .optional(),
    diarize: z.boolean().optional(),
  })
  .strict();

export const uploadCreateSchema = z
  .object({
    project_id: z.coerce.number().int().positive(),
    filename: z.string().trim().min(1).max(260),
    mime_type: z.string().trim().max(120).optional(),
    bytes: z.number().int().positive().max(2_147_483_648),
  })
  .strict();

export const uploadProgressSchema = z
  .object({
    session_id: z.string().uuid(),
    received_bytes: z.number().int().min(0).max(2_147_483_648),
    checksum_sha256: z
      .string()
      .regex(/^[0-9a-f]{64}$/i, 'checksum_sha256 must be a hex sha256 digest')
      .optional(),
  })
  .strict();

export const uploadCompleteSchema = z
  .object({
    session_id: z.string().uuid(),
    bytes: z.number().int().positive().max(2_147_483_648),
    detected_mime: z.string().trim().max(120).optional(),
    checksum_sha256: z.string().regex(/^[0-9a-f]{64}$/i).optional(),
  })
  .strict();

export const uploadQuerySchema = z.object({ session_id: z.string().uuid() }).strict();
