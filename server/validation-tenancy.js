/**
 * Validation for the tenancy endpoints (SEC-006).
 *
 * Every schema uses `.strict()`: an unexpected field is a 422 rather than something silently ignored,
 * which is how ownership fields used to slip into requests (D-07).
 */
import { z } from 'zod';

export const uuidSchema = z.string().uuid();

export const slugSchema = z
  .string()
  .min(3)
  .max(62)
  .regex(/^[a-z0-9]([a-z0-9-]{1,60}[a-z0-9])$/, 'use lowercase letters, digits and hyphens (3–62 characters)');

export const workspaceCreateSchema = z
  .object({
    name: z.string().trim().min(1).max(120),
    slug: slugSchema.optional(),
  })
  .strict();

export const workspaceRenameSchema = z
  .object({
    workspace_id: uuidSchema,
    name: z.string().trim().min(1).max(120),
  })
  .strict();

export const assignableRoleSchema = z.enum(['admin', 'editor', 'viewer']);
export const workspaceRoleSchema = z.enum(['owner', 'admin', 'editor', 'viewer']);

export const memberRoleSchema = z
  .object({
    workspace_id: uuidSchema,
    profile_id: uuidSchema,
    role: assignableRoleSchema,
  })
  .strict();

export const memberRemoveSchema = z
  .object({ workspace_id: uuidSchema, profile_id: uuidSchema })
  .strict();

export const inviteCreateSchema = z
  .object({
    workspace_id: uuidSchema,
    email: z.string().trim().email().max(254),
    role: assignableRoleSchema.default('viewer'),
    expires_in_hours: z.number().int().min(1).max(336).default(72),
  })
  .strict();

export const inviteAcceptSchema = z.object({ token: z.string().min(32).max(256) }).strict();

export const projectCreateSchema = z
  .object({
    workspace_id: uuidSchema,
    title: z.string().trim().min(1).max(200),
    source_language: z
      .string()
      .regex(/^[a-z]{2,3}(-[A-Za-z]{2,4})?$/)
      .default('en'),
    target_language: z.string().regex(/^[a-z]{2,3}(-[A-Za-z]{2,4})?$/),
    consent_attested: z.boolean().default(false),
    /**
     * What the caller expects the dub to cost in minutes. It is an *estimate the server reserves
     * against*, not a charge: the worker settles the measured duration and the difference is
     * released. Omitted means "unknown", and then nothing is held.
     */
    estimated_minutes: z.number().positive().max(600).optional(),
  })
  .strict();

export const mediaCreateSchema = z
  .object({
    workspace_id: uuidSchema,
    project_id: z.number().int().positive().nullish(),
    kind: z.enum(['source', 'dubbed_video', 'dubbed_audio', 'thumbnail', 'consent']),
    bucket: z.enum(['media', 'artefacts']).default('media'),
    object_key: z.string().min(3).max(512),
    mime_type: z.string().min(3).max(120).nullish(),
    bytes: z.number().int().min(0).max(2_147_483_648).nullish(),
  })
  .strict();

export const profileUpdateSchema = z
  .object({
    display_name: z.string().trim().min(1).max(80).nullish(),
    locale: z.string().regex(/^[a-z]{2}(-[A-Za-z]{2,4})?$/).nullish(),
    avatar_url: z.string().url().max(2048).nullish(),
  })
  .strict();

/** Parse with zod and convert a failure into a field list the client can act on. */
export function parseOrThrow(schema, input) {
  const result = schema.safeParse(input ?? {});
  if (result.success) return result.data;
  const fieldErrors = result.error.issues.map((issue) => ({
    field: issue.path.join('.') || '(body)',
    message: issue.message,
  }));
  const error = new Error('Request validation failed');
  error.name = 'ValidationError';
  error.fieldErrors = fieldErrors;
  throw error;
}
