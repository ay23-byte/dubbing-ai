/**
 * Resumable uploads (Phase 03).
 *
 * Why a control plane rather than an upload endpoint: bytes never pass through this API. The client
 * uploads to object storage with a short-lived signed URL, and the API owns the *state* — how many bytes
 * the session has accepted, whether it is complete, and which asset it became. That gives resumability
 * (ask for the session, continue from `received_bytes`) without buffering gigabyte bodies in a serverless
 * function.
 *
 * The four endpoints:
 *   POST   create    → session + upload target (signed URL when storage is configured)
 *   GET    status    → the resume token: received/declared bytes and the remaining range
 *   PUT    progress  → record how many bytes are stored (monotonic; a replayed report is a no-op)
 *   POST   complete  → verify the size, register the media asset, and let the worker validate the bytes
 *
 * Validation split (see `server/upload-policy.js`): declarations are checked here; magic numbers, codecs,
 * duration and decodability are checked by the worker against the actual bytes before any ASR runs.
 */
import { randomUUID } from 'node:crypto';
import { z } from 'zod';
import { badRequest, notConfigured, notFound, unprocessable } from '../http.js';
import { assertUploadWithinPlan } from '../entitlements.js';
import { requireProjectAccess } from '../tenancy.js';
import { parseOrThrow } from '../validation-tenancy.js';
import {
  uploadCompleteSchema,
  uploadCreateSchema,
  uploadProgressSchema,
  uploadQuerySchema,
} from '../validation-transcripts.js';
import { UploadPolicyError, assertUploadDeclaration, sourceObjectKey } from '../upload-policy.js';

const sessionSchema = z.object({
  id: z.string().uuid(),
  project_id: z.number(),
  object_key: z.string(),
  filename: z.string(),
  declared_mime: z.string(),
  declared_bytes: z.number(),
  received_bytes: z.number(),
  status: z.enum(['open', 'completed', 'aborted', 'failed']),
  expires_at: z.string().datetime(),
  created_at: z.string().datetime(),
  upload: z
    .object({
      method: z.literal('PUT'),
      url: z.string().url().nullable(),
      headers: z.record(z.string()),
      resumable: z.boolean(),
    })
    .optional(),
});

function store(ctx) {
  if (!ctx.deps?.store) throw notConfigured('Uploads');
  return ctx.deps.store;
}

function sessionRow(row, extra) {
  return {
    id: row.id,
    project_id: Number(row.project_id),
    object_key: row.object_key,
    filename: row.filename,
    declared_mime: row.declared_mime,
    declared_bytes: Number(row.declared_bytes),
    received_bytes: Number(row.received_bytes),
    status: row.status,
    expires_at: new Date(row.expires_at).toISOString(),
    created_at: new Date(row.created_at).toISOString(),
    ...(extra ? { upload: extra } : {}),
  };
}

/** Re-throw a policy rejection as the API's 422 envelope. */
function policyError(error) {
  if (error instanceof UploadPolicyError) {
    return unprocessable(error.message, { code: error.code, ...error.details });
  }
  return error;
}

export const uploadsRoute = {
  methods: ['GET', 'POST', 'PUT'],
  response: z.union([sessionSchema, z.object({ session: sessionSchema, asset_id: z.string().uuid() })]),
  rateLimit: { limit: 240, windowSeconds: 3600, scope: 'user' },

  async run(ctx) {
    const db = store(ctx);
    const actor = ctx.user.id;

    if (ctx.req.method === 'GET') {
      const query = parseOrThrow(uploadQuerySchema, ctx.query);
      const session = await db.getUploadSession(actor, query.session_id);
      if (!session) throw notFound('Upload session not found');
      await requireProjectAccess(db, actor, session.project_id, 'viewer');
      return {
        body: sessionRow(session, {
          method: 'PUT',
          url: null,
          headers: {},
          resumable: true,
        }),
        headers: { 'Cache-Control': 'no-store' },
      };
    }

    if (ctx.req.method === 'POST') {
      const input = parseOrThrow(uploadCreateSchema, ctx.body);
      const { project } = await requireProjectAccess(db, actor, input.project_id, 'editor');

      // Plan ceilings are enforced here, on the server, before a session exists (P10 / ENT-002). A
      // deployment without commerce tables (older schema) simply has no ceiling to apply.
      if (db.billing) await assertUploadWithinPlan(db, project.workspace_id, input.bytes);

      let declaration;
      let objectKey;
      try {
        declaration = assertUploadDeclaration({
          filename: input.filename,
          mimeType: input.mime_type,
          bytes: input.bytes,
        });
        objectKey = sourceObjectKey({
          workspaceId: project.workspace_id,
          projectId: input.project_id,
          extension: declaration.extension,
          uuid: randomUUID(),
        });
      } catch (error) {
        throw policyError(error);
      }

      const session = await db.createUploadSession(actor, {
        projectId: input.project_id,
        objectKey,
        filename: input.filename,
        mimeType: declaration.mimeType,
        bytes: input.bytes,
      });

      // A signed upload URL is issued when storage is configured; without it the client cannot upload,
      // and the session is still created so progress/resume semantics are testable and observable.
      let upload = { method: 'PUT', url: null, headers: {}, resumable: true };
      if (ctx.deps?.storage?.signUpload) {
        const signed = await ctx.deps.storage.signUpload({ bucket: 'media', objectKey, ttlSeconds: 3600 });
        upload = {
          method: 'PUT',
          url: signed.url,
          headers: { 'Content-Type': declaration.mimeType },
          resumable: true,
        };
      }

      ctx.log.info('upload.created', { sessionId: session.id, bytes: input.bytes, kind: declaration.extension });
      return { status: 201, body: sessionRow(session, upload) };
    }

    // PUT = progress report (the resume token's other half).
    const input = parseOrThrow(uploadProgressSchema, ctx.body);
    const existing = await db.getUploadSession(actor, input.session_id);
    if (!existing) throw notFound('Upload session not found');
    await requireProjectAccess(db, actor, existing.project_id, 'editor');

    if (existing.status !== 'open') {
      throw unprocessable('This upload session is no longer open', { status: existing.status });
    }
    if (input.received_bytes > Number(existing.declared_bytes)) {
      throw unprocessable('received_bytes exceeds the declared size', {
        received_bytes: input.received_bytes,
        declared_bytes: Number(existing.declared_bytes),
      });
    }

    const session = await db.advanceUploadSession(
      actor,
      {
        sessionId: input.session_id,
        receivedBytes: input.received_bytes,
        checksumSha256: input.checksum_sha256,
      },
      ctx.requestId,
    );
    if (!session) throw badRequest('Progress could not be recorded for this session');

    return {
      body: sessionRow(session, {
        method: 'PUT',
        url: null,
        headers: {},
        resumable: true,
      }),
    };
  },
};

export const uploadCompleteRoute = {
  methods: ['POST'],
  response: z.object({
    session: sessionSchema,
    asset: z.object({ id: z.string().uuid(), project_id: z.number().nullable(), bytes: z.number().nullable() }),
    next: z.string(),
  }),
  rateLimit: { limit: 120, windowSeconds: 3600, scope: 'user' },

  async run(ctx) {
    const db = store(ctx);
    const actor = ctx.user.id;
    const input = parseOrThrow(uploadCompleteSchema, ctx.body);

    const existing = await db.getUploadSession(actor, input.session_id);
    if (!existing) throw notFound('Upload session not found');
    await requireProjectAccess(db, actor, existing.project_id, 'editor');

    if (existing.status !== 'open') {
      throw unprocessable('This upload session is no longer open', { status: existing.status });
    }
    if (input.bytes !== Number(existing.declared_bytes)) {
      throw unprocessable('The uploaded size does not match the declared size', {
        declared_bytes: Number(existing.declared_bytes),
        bytes: input.bytes,
      });
    }

    const result = await db.completeUploadSession(
      actor,
      {
        sessionId: input.session_id,
        detectedMime: input.detected_mime,
        bytes: input.bytes,
        checksumSha256: input.checksum_sha256,
      },
      ctx.requestId,
    );
    if (!result) throw unprocessable('The upload could not be completed in its current state');

    ctx.log.info('upload.completed', { sessionId: input.session_id, assetId: result.asset.id });
    return {
      status: 201,
      body: {
        session: sessionRow(result.session, {
          method: 'PUT',
          url: null,
          headers: {},
          resumable: false,
        }),
        asset: {
          id: result.asset.id,
          project_id: result.asset.project_id === null ? null : Number(result.asset.project_id),
          bytes: result.asset.bytes === null ? null : Number(result.asset.bytes),
        },
        next: 'POST /api/workspace/transcript/regenerate to transcribe the uploaded source',
      },
    };
  },
};
