/**
 * Response contracts for the tenancy endpoints.
 *
 * The kernel validates every response against its contract and answers 500 CONTRACT_VIOLATION if it
 * does not match, so a handler that starts leaking a column (a token hash, another tenant's id) fails
 * in tests and in production rather than quietly shipping it.
 */
import { z } from 'zod';

export const workspaceSchema = z.object({
  id: z.string().uuid(),
  name: z.string(),
  slug: z.string(),
  role: z.enum(['owner', 'admin', 'editor', 'viewer']),
  credit_balance: z.number().nullable(),
  created_at: z.string().datetime(),
});

export const memberSchema = z.object({
  profile_id: z.string().uuid(),
  email: z.string(),
  display_name: z.string().nullable(),
  role: z.enum(['owner', 'admin', 'editor', 'viewer']),
  created_at: z.string().datetime(),
});

export const inviteSchema = z.object({
  id: z.string().uuid(),
  email: z.string(),
  role: z.enum(['admin', 'editor', 'viewer']),
  expires_at: z.string().datetime(),
  accepted_at: z.string().datetime().nullable(),
  revoked_at: z.string().datetime().nullable(),
  created_at: z.string().datetime(),
});

export const auditSchema = z.object({
  id: z.number(),
  actor_id: z.string().uuid().nullable(),
  action: z.string(),
  target_type: z.string().nullable(),
  target_id: z.string().nullable(),
  outcome: z.enum(['success', 'failure', 'denied']),
  metadata: z.record(z.string(), z.unknown()),
  request_id: z.string().nullable(),
  created_at: z.string().datetime(),
});

export const projectSchema = z.object({
  id: z.number(),
  workspace_id: z.string().uuid().nullable(),
  title: z.string(),
  source_language: z.string(),
  target_language: z.string(),
  status: z.enum(['queued', 'processing', 'completed', 'failed', 'cancelled']),
  stage: z.string().nullable(),
  progress: z.number(),
  duration_seconds: z.number(),
  consent_attested: z.boolean(),
  created_at: z.string().datetime(),
  updated_at: z.string().datetime(),
});

export const mediaSchema = z.object({
  id: z.string().uuid(),
  project_id: z.number().nullable(),
  kind: z.enum(['source', 'dubbed_video', 'dubbed_audio', 'thumbnail', 'consent']),
  bucket: z.enum(['media', 'artefacts']),
  object_key: z.string(),
  mime_type: z.string().nullable(),
  bytes: z.number().nullable(),
  duration_seconds: z.number().nullable(),
  created_at: z.string().datetime(),
});

export const exportSchema = z.object({
  id: z.string().uuid(),
  project_id: z.number(),
  kind: z.enum(['video', 'audio', 'srt', 'vtt', 'ass', 'txt', 'transcript', 'mp3', 'wav']),
  status: z.enum(['pending', 'ready', 'verified', 'failed', 'cancelled']),
  language: z.string().nullable(),
  verified_at: z.string().datetime().nullable(),
  bucket: z.enum(['media', 'artefacts']),
  object_key: z.string(),
  bytes: z.number().nullable(),
  created_at: z.string().datetime(),
  expires_at: z.string().datetime(),
});

export const subtitleSchema = z.object({
  id: z.number(),
  sequence: z.number(),
  start_ms: z.number(),
  end_ms: z.number(),
  language: z.string(),
  source_text: z.string(),
  translated_text: z.string(),
});

export const profileSchema = z.object({
  id: z.string().uuid(),
  email: z.string(),
  display_name: z.string().nullable(),
  avatar_url: z.string().nullable(),
  locale: z.string(),
  status: z.enum(['active', 'deletion_requested', 'deleted']),
  created_at: z.string().datetime(),
});

export const okSchema = z.object({ ok: z.literal(true) });

export const arrayOf = (schema) => z.array(schema);

/** Union used by routes that answer with a collection, a single item or a bare `ok`. */
export const listOrItem = (schema) => z.union([schema, arrayOf(schema), okSchema]);
