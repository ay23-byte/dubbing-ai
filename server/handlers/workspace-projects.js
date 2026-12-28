/**
 * Workspace-scoped projects, subtitles, exports and media (SEC-003, SEC-008).
 *
 * These endpoints replace the e-mail-keyed legacy routes for new clients. The difference that
 * matters is where ownership comes from: the project's own `workspace_id`, joined to the caller's
 * membership. Nothing in the request can name an owner, and a row belonging to another tenant is
 * indistinguishable from a row that does not exist.
 */
import { z } from 'zod';
import {
  arrayOf,
  exportSchema,
  mediaSchema,
  okSchema,
  projectSchema,
  subtitleSchema,
} from '../contracts-tenancy.js';
import { notConfigured, notFound, unprocessable } from '../http.js';
import { exportRow, mediaRow, projectRow, subtitleRow } from '../serialize.js';
import { isNamespacedKey } from '../storage.js';
import { assertCanStartJob, availableMinutes, quotaExceeded } from '../entitlements.js';
import { requireMembership, requireObjectAccess, requireProjectAccess } from '../tenancy.js';
import { exportCreateSchema, projectCompleteSchema } from '../validation-render.js';
import { mediaCreateSchema, parseOrThrow, projectCreateSchema, uuidSchema } from '../validation-tenancy.js';

function store(ctx) {
  if (!ctx.deps?.store) throw notConfigured('Workspace data');
  return ctx.deps.store;
}

const projectIdSchema = z.object({ id: z.coerce.number().int().positive() }).strict();

// ------------------------------------------------------------------ /api/workspace/projects
export const workspaceProjectsRoute = {
  methods: ['GET', 'POST'],
  response: z.union([arrayOf(projectSchema), projectSchema, okSchema]),
  rateLimit: { limit: 300, windowSeconds: 3600, scope: 'user' },

  async run(ctx) {
    const db = store(ctx);
    const actor = ctx.user.id;

    if (ctx.req.method === 'GET') {
      const workspaceId = parseOrThrow(z.object({ workspace_id: uuidSchema }).strict(), ctx.query).workspace_id;
      await requireMembership(db, actor, workspaceId, 'viewer');
      return { body: (await db.listProjects(actor, workspaceId)).map(projectRow) };
    }

    const input = parseOrThrow(projectCreateSchema, ctx.body);
    const membership = await requireMembership(db, actor, input.workspace_id, 'editor');

    // Entitlements are checked here, before a row exists: the plan's concurrency ceiling, a live
    // subscription, and enough minutes for what the caller says the job will cost (P10 / ENT-003).
    // A deployment without the commerce tables has no plan to enforce.
    if (db.billing) {
      const running = await db.billing.runningJobs(input.workspace_id);
      const plan = await assertCanStartJob(db, input.workspace_id, { running });
      const estimate = input.estimated_minutes ?? 0;
      if (estimate > 0) {
        const options = await availableMinutes(db, input.workspace_id);
        if (options < estimate) {
          throw quotaExceeded(
            `This job needs about ${estimate} minutes and ${options.toFixed(2)} are available on the ` +
              `${plan.plan_name} plan. Nothing was charged; buy a top-up pack or wait for renewal.`,
            { requested_minutes: estimate, available_minutes: options, plan: plan.plan_code },
          );
        }
      }
      void membership;
    }

    const project = await db.createProject(
      actor,
      input.workspace_id,
      {
        title: input.title,
        sourceLanguage: input.source_language,
        targetLanguage: input.target_language,
        consentAttested: input.consent_attested,
      },
      ctx.requestId,
    );
    // Hold the estimate atomically. `reserve_credits` re-checks the balance inside the transaction,
    // so two requests racing for the last minutes cannot both be admitted.
    if (db.billing && input.estimated_minutes) {
      await db.billing.reserveCredits({
        workspaceId: input.workspace_id,
        jobId: String(project.id),
        minutes: input.estimated_minutes,
        note: 'reserved at job creation',
        actor,
      });
    }

    return { status: 201, body: projectRow({ ...project, workspace_id: input.workspace_id, updated_at: project.created_at }) };
  },
};

// ------------------------------------------------------------------ /api/workspace/project
export const workspaceProjectRoute = {
  methods: ['GET', 'DELETE'],
  response: z.union([projectSchema, okSchema]),
  rateLimit: { limit: 300, windowSeconds: 3600, scope: 'user' },

  async run(ctx) {
    const db = store(ctx);
    const actor = ctx.user.id;

    if (ctx.req.method === 'GET') {
      const { id } = parseOrThrow(projectIdSchema, ctx.query);
      const { project } = await requireProjectAccess(db, actor, id, 'viewer');
      return { body: projectRow(project) };
    }

    const { id } = parseOrThrow(projectIdSchema, ctx.body ?? ctx.query);
    await requireProjectAccess(db, actor, id, 'editor');
    await db.deleteProject(actor, id, ctx.requestId);
    return { body: { ok: true } };
  },
};

// ------------------------------------------------------------------ /api/workspace/subtitles
export const workspaceSubtitlesRoute = {
  methods: ['GET'],
  response: arrayOf(subtitleSchema),
  rateLimit: { limit: 300, windowSeconds: 3600, scope: 'user' },

  async run(ctx) {
    const db = store(ctx);
    const { id } = parseOrThrow(projectIdSchema, ctx.query);
    await requireProjectAccess(db, ctx.user.id, id, 'viewer');
    return { body: (await db.listSubtitles(ctx.user.id, id)).map(subtitleRow) };
  },
};

// ------------------------------------------------------------------ /api/workspace/exports
export const workspaceExportsRoute = {
  methods: ['GET', 'POST'],
  response: z.union([arrayOf(exportSchema), okSchema]),
  rateLimit: { limit: 300, windowSeconds: 3600, scope: 'user' },

  async run(ctx) {
    const db = store(ctx);
    const actor = ctx.user.id;

    if (ctx.req.method === 'GET') {
      const query = parseOrThrow(z.union([
        z.object({ workspace_id: uuidSchema }).strict(),
        z.object({ project_id: z.coerce.number().int().positive() }).strict(),
      ]), ctx.query);
      if ('project_id' in query) {
        const { project } = await requireProjectAccess(db, actor, query.project_id, 'viewer');
        return { body: (await db.listExports(actor, project.workspace_id, query.project_id)).map(exportRow) };
      }
      await requireMembership(db, actor, query.workspace_id, 'viewer');
      return { body: (await db.listExports(actor, query.workspace_id)).map(exportRow) };
    }

    // Recording a rendered artefact is an editor action: a viewer may download a render, never register one.
    const input = parseOrThrow(exportCreateSchema, ctx.body);
    await requireMembership(db, actor, input.workspace_id, 'editor');
    const { project } = await requireProjectAccess(db, actor, input.project_id, 'editor');
    if (project.workspace_id !== input.workspace_id) throw notFound('Project not found');
    if (!isNamespacedKey(input.workspace_id, input.object_key)) {
      throw unprocessable('object_key must be <workspace_id>/<project>/<kind>/<file>', {
        expected_prefix: `${input.workspace_id}/`,
      });
    }
    if (input.status === 'verified') {
      throw unprocessable('Verified exports can only be registered by the delivery worker.');
    }
    const recorded = await db.recordExport(
      actor,
      input.workspace_id,
      {
        projectId: input.project_id,
        kind: input.kind,
        bucket: input.bucket,
        objectKey: input.object_key,
        bytes: input.bytes ?? null,
        language: input.language ?? null,
        profile: input.profile ?? null,
        width: input.width ?? null,
        height: input.height ?? null,
        durationMs: input.duration_ms ?? null,
        sha256: input.sha256 ?? null,
        batchId: input.batch_id ?? null,
        status: input.status,
        verification: input.verification ?? null,
        errorCode: input.error_code ?? null,
      },
      ctx.requestId,
    );
    ctx.log.info('render.export_recorded', {
      exportId: recorded.id,
      status: recorded.status,
      kind: recorded.kind,
    });
    return {
      status: 201,
      body: { ok: true, export_id: recorded.id, status: recorded.status },
      headers: { 'Cache-Control': 'no-store' },
    };
  },
};

// ------------------------------------------------------------------ /api/workspace/projects/:id/complete
export const projectCompleteRoute = {
  methods: ['POST'],
  response: z.union([okSchema, z.object({ ok: z.boolean(), completed: z.boolean() })]),
  rateLimit: { limit: 120, windowSeconds: 3600, scope: 'user' },

  async run(ctx) {
    const db = store(ctx);
    const actor = ctx.user.id;
    const input = parseOrThrow(projectCompleteSchema, ctx.body ?? {});
    const projectId = input.project_id;
    await requireMembership(db, actor, input.workspace_id, 'editor');
    await requireProjectAccess(db, actor, projectId, 'editor');

    const result = await db.completeVerifiedProject(actor, input.workspace_id, projectId, ctx.requestId);
    if (!result.completed) {
      // The project stays where it is: a render that failed, was cancelled, is still running, or produced no
      // video has not delivered a dub, and marking it complete would tell the customer it had.
      throw unprocessable('Project cannot be completed until every export is verified', {
        exports: {
          total: Number(result.summary?.total ?? 0),
          verified: Number(result.summary?.verified ?? 0),
          unverified: Number(result.summary?.unverified ?? 0),
          verified_videos: Number(result.summary?.verified_videos ?? 0),
        },
      });
    }
    return { body: { ok: true, completed: true }, headers: { 'Cache-Control': 'no-store' } };
  },
};

// ------------------------------------------------------------------ /api/media
export const mediaRoute = {
  methods: ['GET', 'POST'],
  response: z.union([arrayOf(mediaSchema), mediaSchema, okSchema]),
  rateLimit: { limit: 120, windowSeconds: 3600, scope: 'user' },

  async run(ctx) {
    const db = store(ctx);
    const actor = ctx.user.id;

    if (ctx.req.method === 'GET') {
      const workspaceId = parseOrThrow(z.object({ workspace_id: uuidSchema }).strict(), ctx.query).workspace_id;
      await requireMembership(db, actor, workspaceId, 'viewer');
      return { body: (await db.listMedia(actor, workspaceId)).map(mediaRow) };
    }

    const input = parseOrThrow(mediaCreateSchema, ctx.body);
    await requireMembership(db, actor, input.workspace_id, 'editor');
    if (!isNamespacedKey(input.workspace_id, input.object_key)) {
      throw unprocessable('object_key must be <workspace_id>/<project>/<kind>/<file>', {
        expected_prefix: `${input.workspace_id}/`,
      });
    }
    const asset = await db.createMediaAsset(
      actor,
      input.workspace_id,
      {
        projectId: input.project_id ?? null,
        kind: input.kind,
        bucket: input.bucket,
        objectKey: input.object_key,
        mimeType: input.mime_type ?? null,
        bytes: input.bytes ?? null,
      },
      ctx.requestId,
    );
    return { status: 201, body: mediaRow(asset) };
  },
};

// ------------------------------------------------------------------ /api/media/signed-url
export const signedUrlRoute = {
  methods: ['POST'],
  response: z.object({
    url: z.string().url(),
    expires_at: z.string().datetime(),
    ttl_seconds: z.number(),
    bucket: z.enum(['media', 'artefacts']),
  }),
  rateLimit: { limit: 120, windowSeconds: 3600, scope: 'user' },

  async run(ctx) {
    const db = store(ctx);
    if (!ctx.deps?.storage) throw notConfigured('Signed media URLs');

    const input = parseOrThrow(
      z
        .object({
          asset_id: uuidSchema.optional(),
          export_id: uuidSchema.optional(),
          ttl_seconds: z.number().int().min(30).max(900).optional(),
        })
        .strict()
        .refine((value) => Boolean(value.asset_id) !== Boolean(value.export_id), {
          message: 'provide exactly one of asset_id or export_id',
        }),
      ctx.body,
    );

    const table = input.asset_id ? 'media_assets' : 'exports';
    const id = input.asset_id ?? input.export_id;
    const { row } = await requireObjectAccess(db, ctx.user.id, { table, id }, 'viewer');

    // Belt and braces: the key must still be namespaced by the row's own workspace, so an inconsistent
    // row (bad migration, manual edit) cannot be turned into a cross-tenant link.
    if (!isNamespacedKey(row.workspace_id, row.object_key)) {
      throw unprocessable('Stored object key is not namespaced by its workspace');
    }

    let ttl = input.ttl_seconds ?? 300;
    if (input.export_id) {
      const remaining = Math.floor((new Date(row.expires_at).getTime() - Date.now()) / 1000);
      if (row.status !== 'verified' || !row.verified_at || !row.worker_verified || !Number.isFinite(remaining) || remaining < 30) {
        throw notFound('Verified export not available');
      }
      ttl = Math.min(ttl, remaining);
    }
    const signed = await ctx.deps.storage.signDownload({
      bucket: row.bucket,
      objectKey: row.object_key,
      ttlSeconds: ttl,
    });

    ctx.log.info('media.signed_url', { assetId: row.id, bucket: row.bucket, ttl: signed.ttlSeconds });
    return {
      body: {
        url: signed.url,
        expires_at: signed.expiresAt,
        ttl_seconds: signed.ttlSeconds,
        bucket: row.bucket,
      },
      headers: { 'Cache-Control': 'no-store' },
    };
  },
};
