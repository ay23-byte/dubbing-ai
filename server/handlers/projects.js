/**
 * Projects: the unit of dubbing work.
 *
 * Ownership rules:
 *   - identity and ownership key always come from the verified token (ctx.ownerEmail), never from
 *     the request body or a query parameter (D-07, D-09);
 *   - `status`, `progress`, `stage`, `credits_used` and transcripts are server-owned: a client that
 *     sends them gets 422 instead of silently advancing a job (D-02);
 *   - creation fails closed with 503 while no dubbing provider is configured, because a job that
 *     cannot be processed must never appear to be processing (rule R3).
 */
import { z } from 'zod';
import { arrayOf, okSchema, projectSchema } from '../contracts.js';
import { conflict, HttpError, notConfigured, notFound, unprocessable } from '../http.js';
import {
  assertOnlyKeys,
  parse,
  parseId,
  parseProjectListQuery,
  projectCreateSchema,
  projectUpdateSchema,
  rejectServerOwnedFields,
} from '../validation.js';

const CLIENT_CREATE_KEYS = [
  'title',
  'target_language',
  'source_language',
  'video_url',
  'duration_seconds',
  'voice_id',
  'consent_attested',
];

const CLIENT_UPDATE_KEYS = ['id', 'title', 'voice_id'];

function pipelineNotConfiguredError() {
  return new HttpError(
    503,
    'PIPELINE_NOT_CONFIGURED',
    'Dubbing is not enabled on this deployment: no transcription, translation or voice provider is configured, ' +
      'so no dubbed output could be produced. Nothing was created and nothing was charged.',
  );
}

// GET returns a list or one project; POST/PUT return one project; DELETE returns {ok:true}.
const projectResponse = z.union([projectSchema, arrayOf(projectSchema), okSchema]);

export const projectsRoute = {
  methods: ['GET', 'POST', 'PUT', 'DELETE'],
  response: projectResponse,

  async run(ctx) {
    const { req, repo, config, ownerEmail } = ctx;
    if (!config.databaseConfigured) throw notConfigured('Projects');

    if (req.method === 'GET') {
      const { id, status } = parseProjectListQuery(ctx.query);
      if (id !== null) {
        const project = await repo.getProject(id, ownerEmail);
        if (!project) throw notFound('Project not found');
        return { body: project };
      }
      return { body: await repo.listProjects(ownerEmail, status) };
    }

    if (req.method === 'POST') {
      if (!config.pipelineConfigured) throw pipelineNotConfiguredError();
      rejectServerOwnedFields(ctx.body);
      assertOnlyKeys(ctx.body, CLIENT_CREATE_KEYS);
      const payload = parse(projectCreateSchema, ctx.body);

      const active = await repo.countActiveProjects(ownerEmail);
      if (active >= config.maxConcurrentJobsPerUser) {
        throw conflict(
          `You already have ${active} job(s) in progress; the limit on this deployment is ${config.maxConcurrentJobsPerUser}.`,
          { limit: config.maxConcurrentJobsPerUser, active },
        );
      }

      const project = await repo.createProject({
        title: payload.title,
        source_language: payload.source_language ?? 'en',
        target_language: payload.target_language,
        // 0 means "not measured yet"; ingest fills it in and billing settles against the measurement.
        duration_seconds: payload.duration_seconds ?? 0,
        video_url: payload.video_url,
        thumbnail_url: payload.video_url,
        voice_id: payload.voice_id ?? null,
        user_email: ownerEmail,
        status: 'queued',
        progress: 0,
        stage: 'Queued — waiting for the dubbing worker',
        credits_used: 0,
      });

      // Hand the work to the durable queue. The worker is the only consumer and the only writer of
      // job progress, so a created project cannot be "advanced" by the browser (D-02).
      let job;
      try {
        job = await repo.enqueueJob({
          projectId: project.id,
          ownerEmail,
          correlationId: ctx.correlationId,
          payload: {
            project_id: project.id,
            target_language: payload.target_language,
            source_language: payload.source_language ?? 'en',
            voice_id: payload.voice_id ?? null,
            video_url: payload.video_url,
          },
        });
      } catch (error) {
        ctx.log?.error('job.enqueue_failed', { projectId: project.id, error });
        throw new HttpError(
          502,
          'QUEUE_UNAVAILABLE',
          `The project was saved (id ${project.id}) but could not be queued, so it will not be processed. ` +
            'Operator action: apply db/migrations and check the queue (see /api/ready).',
          { projectId: project.id },
        );
      }

      return {
        status: 201,
        body: project,
        headers: job?.id ? { 'X-Job-Id': String(job.id), 'X-Correlation-Id': ctx.correlationId } : undefined,
      };
    }

    if (req.method === 'PUT') {
      const id = parseId(ctx.query.id ?? ctx.body?.id);
      rejectServerOwnedFields(ctx.body);
      assertOnlyKeys(ctx.body, CLIENT_UPDATE_KEYS);
      const patch = parse(projectUpdateSchema, { ...ctx.body, ...(ctx.body?.id ? {} : {}) });
      if (Object.keys(patch).length === 0) throw unprocessable('Nothing to update');

      const updated = await repo.updateProject(id, ownerEmail, patch);
      if (!updated) throw notFound('Project not found');
      return { body: updated };
    }

    // DELETE
    const id = parseId(ctx.query.id ?? ctx.body?.id);
    const deleted = await repo.deleteProject(id, ownerEmail);
    if (!deleted) throw notFound('Project not found');
    return { status: 200, body: { ok: true } };
  },
};
