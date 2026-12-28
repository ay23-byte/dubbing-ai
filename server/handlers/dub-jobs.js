import { z } from 'zod';
import { conflict, notConfigured, unprocessable } from '../http.js';
import { requireProjectAccess } from '../tenancy.js';
import { parseOrThrow, uuidSchema } from '../validation-tenancy.js';
import { assertCanStartJob } from '../entitlements.js';

export const dubJobsRoute = {
  methods: ['POST'],
  response: z.object({ id: uuidSchema, status: z.string() }),
  rateLimit: { limit: 30, windowSeconds: 3600, scope: 'user' },
  async run(ctx) {
    if (!ctx.deps?.store || !ctx.config.pipelineConfigured || !ctx.config.storageConfigured) {
      throw notConfigured('Private dubbing pipeline');
    }
    const input = parseOrThrow(z.object({
      project_id: z.number().int().positive(), source_asset_id: uuidSchema,
    }).strict(), ctx.body);
    const db = ctx.deps.store;
    const actor = ctx.user.id;
    const { project } = await requireProjectAccess(db, actor, input.project_id, 'editor');
    const existing = await db.getActiveDubJob(actor, input.project_id, project.workspace_id);
    if (existing) {
      if (existing.source_asset_id !== input.source_asset_id) throw conflict('A different source is already being dubbed in this project.');
      return { body: { id: existing.id, status: existing.status } };
    }
    const running = await db.countActiveDubJobs(actor, project.workspace_id);
    await assertCanStartJob(db, project.workspace_id, { running });
    const result = await db.queuePrivateDub(actor, input.project_id, project.workspace_id, input.source_asset_id, ctx.requestId);
    if (!result) throw unprocessable('A completed private source upload and explicit project consent are required.');
    if (result.source_asset_id !== input.source_asset_id) throw conflict('A different source is already being dubbed in this project.');
    if (!['queued', 'running', 'paused'].includes(result.status)) {
      throw conflict('This source has already been processed or exhausted its retries. Upload a new source to start another dub.');
    }
    return { status: 201, body: { id: result.id, status: result.status } };
  },
};
