/**
 * Subtitles.
 *
 * Subtitles are *evidence of what the speakers actually said*: they may only be produced by the
 * transcription/translation pipeline. The previous API let a browser POST arbitrary rows, which is
 * exactly how the canned translations were written into the database (D-01). Creation is therefore
 * refused; the owner may still correct the text or timing of existing cues.
 */
import { z } from 'zod';
import { requireProjectAccess } from '../tenancy.js';
import { arrayOf, okSchema, subtitleSchema } from '../contracts.js';
import { HttpError, notConfigured, notFound, unprocessable } from '../http.js';
import { parse, parseId, subtitleUpdateSchema } from '../validation.js';

const CLIENT_UPDATE_KEYS = ['id', 'translated_text', 'start_time', 'end_time'];

export const subtitlesRoute = {
  methods: ['GET', 'POST', 'PUT', 'DELETE'],
  response: z.union([subtitleSchema, arrayOf(subtitleSchema), okSchema]),

  async run(ctx) {
    const { req, repo, config, ownerEmail } = ctx;
    if (!config.databaseConfigured) throw notConfigured('Subtitles');

    if (req.method === 'GET') {
      const projectId = parseId(ctx.query.project_id, 'project_id');
      if (ctx.deps?.store) {
        await requireProjectAccess(ctx.deps.store, ctx.user.id, projectId, 'viewer');
        const rows = await ctx.deps.store.listSubtitles(ctx.user.id, projectId);
        return { body: rows.map((row) => ({ ...row, id: Number(row.id), project_id: projectId,
          start_time: Number(row.start_ms) / 1000, end_time: Number(row.end_ms) / 1000 })) };
      }
      const subtitles = await repo.listProjectSubtitles(projectId, ownerEmail);
      if (subtitles === null) throw notFound('Project not found');
      return { body: subtitles };
    }

    if (req.method === 'POST') {
      throw new HttpError(
        405,
        'SUBTITLE_WRITES_PIPELINE_OWNED',
        'Subtitles are produced by the dubbing pipeline only. Clients may edit existing cues but may not create them.',
      );
    }

    if (req.method === 'PUT') {
      const id = parseId(ctx.body?.id);
      const unknown = Object.keys(ctx.body ?? {}).filter((key) => !CLIENT_UPDATE_KEYS.includes(key));
      if (unknown.length > 0) {
        throw unprocessable(`Subtitle field(s) ${unknown.join(', ')} cannot be edited`, { attempted: unknown });
      }
      const patch = parse(subtitleUpdateSchema, {
        translated_text: ctx.body?.translated_text,
        start_time: ctx.body?.start_time,
        end_time: ctx.body?.end_time,
      });
      const defined = Object.fromEntries(Object.entries(patch).filter(([, value]) => value !== undefined));
      if (Object.keys(defined).length === 0) throw unprocessable('Nothing to update');
      if (
        defined.start_time !== undefined &&
        defined.end_time !== undefined &&
        defined.start_time >= defined.end_time
      ) {
        throw unprocessable('start_time must be earlier than end_time');
      }

      const updated = await repo.updateSubtitle(id, ownerEmail, defined);
      if (!updated) throw notFound('Subtitle not found');
      return { body: updated };
    }

    // DELETE
    const id = parseId(ctx.query.id ?? ctx.body?.id);
    const deleted = await repo.deleteSubtitle(id, ownerEmail);
    if (!deleted) throw notFound('Subtitle not found');
    return { body: { ok: true } };
  },
};
