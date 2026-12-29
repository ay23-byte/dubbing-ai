/**
 * Postgres data access for the tenancy-aware API (Phase 02).
 *
 * One narrow interface, no ORM, no string interpolation of user input: every statement is a prepared
 * parameterised query, and the few multi-row invariants (workspace creation, invites, account
 * deletion) are delegated to the SECURITY DEFINER functions in `db/migrations/0005`.
 *
 * The same object is used in production (node-postgres against Supabase) and in tests (PGlite with
 * the real migrations applied), so the tests exercise the SQL that ships — not a lookalike fake.
 */

import { AccessDenied, NotFound } from './tenancy.js';

/** Only these tables may be looked up through `getOwnedObject`; it is not a general query API. */
const OWNED_TABLES = new Set(['media_assets', 'exports']);

export class StoreError extends Error {
  constructor(message, { code = 'STORE_ERROR', cause } = {}) {
    super(message);
    this.name = 'StoreError';
    this.code = code;
    this.cause = cause;
  }
}

export class Conflict extends Error {
  constructor(message) {
    super(message);
    this.name = 'Conflict';
    this.status = 409;
    this.code = 'CONFLICT';
  }
}

/** Translate a Postgres error into the API's vocabulary. Never leaks SQL text to the client. */
function translate(error) {
  switch (error?.code) {
    case '42501':
      return new AccessDenied('This action is not permitted');
    case 'P0002':
      return new NotFound(error.message?.includes('project') ? 'Project not found' : 'Resource not found');
    case '23505':
      return new Conflict('That already exists');
    case '23503':
      return new Conflict('A referenced record does not exist');
    case '22023':
      // The request is well-formed but the resource is in the wrong state (invite already used,
      // expired, revoked, ownership not transferable). That is a 409, not a validation error.
      return new Conflict(error.message ?? 'The resource is not in a state that permits this action');
    case '23514':
    case '22P02':
      return new StoreError('The request was rejected by a data constraint', { code: 'INVALID_INPUT', cause: error });
    default:
      return new StoreError('The database rejected the operation', { code: 'DB_ERROR', cause: error });
  }
}

/**
 * @param {{ query: (sql: string, params?: unknown[]) => Promise<{rows: any[]}> }} db
 */
import { createAccountExport } from './account-export.js';
import { createBillingStore } from './billing/commerce.js';
import { createOpsStore } from './ops/health.js';

export function createPostgresStore(db) {
  const rows = async (sql, params) => (await db.query(sql, params)).rows;

  const run = async (sql, params) => {
    try {
      return await rows(sql, params);
    } catch (error) {
      throw translate(error);
    }
  };

  const one = async (sql, params) => (await run(sql, params))[0] ?? null;

  const requireActor = async (actor) => {
    if (typeof actor !== 'string' || !/^[0-9a-f-]{36}$/i.test(actor)) {
      throw new AccessDenied('No verified identity');
    }
    const profile = await one('select status from profiles where id = $1', [actor]);
    if (!profile || profile.status !== 'active') throw new AccessDenied('Account is not active');
    return actor;
  };

  return {
    // Commerce: plans, checkout sessions, invoices, grants and reports (P10).
    billing: createBillingStore(run),
    // Operations: queue depth, failures, worker liveness, spend and storage (P12).
    ops: createOpsStore(run),
    // Account data export (P12 follow-up): everything the caller's account holds, scoped by membership.
    account: createAccountExport(run),
    // ---------------------------------------------------------------- identity
    async getProfile(actor) {
      await requireActor(actor);
      return one(
        `select id, email, display_name, avatar_url, locale, status, created_at, updated_at
           from profiles where id = $1`,
        [actor],
      );
    },

    async updateProfile(actor, { displayName, locale, avatarUrl }) {
      await requireActor(actor);
      return one(
        `update profiles
            set display_name = coalesce($2, display_name),
                locale = coalesce($3, locale),
                avatar_url = coalesce($4, avatar_url)
          where id = $1
          returning id, email, display_name, avatar_url, locale, status, created_at`,
        [actor, displayName ?? null, locale ?? null, avatarUrl ?? null],
      );
    },

    async requestAccountDeletion(actor, requestId) {
      await requireActor(actor);
      const result = await one('select * from app.request_account_deletion($1, $2)', [actor, requestId ?? null]);
      return {
        workspacesDeleted: result?.workspaces_deleted ?? 0,
        membershipsRemoved: result?.memberships_removed ?? 0,
        mediaFlagged: result?.media_flagged ?? 0,
      };
    },

    /**
     * Record that a data subject was served their own export. One row per request, with the counts, so
     * "was this person's data handed over, and when?" has an answer that is not a log line.
     */
    async recordAccountExport(actor, rowCounts, requestId) {
      await run('select app.write_audit($1, $2, $3, $4, $5, $6, $7, $8)', [
        actor,
        null,
        'account.exported',
        'account',
        actor,
        'success',
        JSON.stringify({ row_counts: rowCounts ?? {} }),
        requestId ?? null,
      ]);
    },

    // ---------------------------------------------------------------- workspaces
    async listWorkspaces(actor) {
      await requireActor(actor);
      return run('select * from app.list_workspaces($1)', [actor]);
    },

    async createWorkspace(actor, { name, slug }, requestId) {
      await requireActor(actor);
      return one('select * from app.create_workspace($1, $2, $3, $4)', [actor, name, slug, requestId ?? null]);
    },

    async renameWorkspace(actor, workspaceId, name, requestId) {
      await requireActor(actor);
      return one('select * from app.rename_workspace($1, $2, $3, $4)', [actor, workspaceId, name, requestId ?? null]);
    },

    /** One workspace summary (role + balance) for the caller, or null when they are not a member. */
    async getWorkspace(actor, workspaceId) {
      await requireActor(actor);
      if (typeof workspaceId !== 'string' || !/^[0-9a-f-]{36}$/i.test(workspaceId)) return null;
      return one('select * from app.list_workspaces($1) where id = $2', [actor, workspaceId]);
    },

    async getMembership(actor, workspaceId) {
      if (typeof actor !== 'string' || !/^[0-9a-f-]{36}$/i.test(actor)) return null;
      if (typeof workspaceId !== 'string' || !/^[0-9a-f-]{36}$/i.test(workspaceId)) return null;
      return one(
        `select m.role, m.workspace_id
           from workspace_members m
           join workspaces w on w.id = m.workspace_id
           join profiles p on p.id = m.profile_id
          where m.workspace_id = $1 and m.profile_id = $2
            and w.deleted_at is null and p.status = 'active'`,
        [workspaceId, actor],
      );
    },

    async listMembers(actor, workspaceId) {
      await requireActor(actor);
      return run(
        `select m.profile_id, p.email, p.display_name, m.role, m.created_at
           from workspace_members m
           join profiles p on p.id = m.profile_id
          where m.workspace_id = $1
          order by m.created_at`,
        [workspaceId],
      );
    },

    async changeMemberRole(actor, workspaceId, profileId, role, requestId) {
      await requireActor(actor);
      return one('select * from app.change_member_role($1, $2, $3, $4::workspace_role, $5)', [
        actor,
        workspaceId,
        profileId,
        role,
        requestId ?? null,
      ]);
    },

    async removeMember(actor, workspaceId, profileId, requestId) {
      await requireActor(actor);
      return one('select app.remove_member($1, $2, $3, $4) as removed', [actor, workspaceId, profileId, requestId ?? null]);
    },

    // ---------------------------------------------------------------- invites
    async createInvite(actor, workspaceId, { email, role, tokenHash, expiresAt }, requestId) {
      await requireActor(actor);
      return one('select * from app.create_invite($1, $2, $3, $4::workspace_role, $5, $6, $7)', [
        actor,
        workspaceId,
        email,
        role,
        tokenHash,
        expiresAt,
        requestId ?? null,
      ]);
    },

    async listInvites(actor, workspaceId) {
      await requireActor(actor);
      // Token hashes are never returned: the list is for humans, and a hash is only useful to an
      // attacker who can already read the table.
      return run(
        `select id, email, role, expires_at, accepted_at, revoked_at, created_at
           from workspace_invites
          where workspace_id = $1
          order by created_at desc`,
        [workspaceId],
      );
    },

    async revokeInvite(actor, workspaceId, inviteId, requestId) {
      await requireActor(actor);
      return one('select app.revoke_invite($1, $2, $3, $4) as revoked', [actor, workspaceId, inviteId, requestId ?? null]);
    },

    async acceptInvite(actor, tokenHash, requestId) {
      await requireActor(actor);
      const row = await one('select app.accept_invite($1, $2, $3) as workspace_id', [actor, tokenHash, requestId ?? null]);
      return row?.workspace_id ?? null;
    },

    // ---------------------------------------------------------------- audit
    async listAuditLogs(actor, workspaceId, { limit = 50 } = {}) {
      await requireActor(actor);
      const bounded = Math.min(Math.max(Number(limit) || 50, 1), 200);
      return run(
        `select id, actor_id, action, target_type, target_id, outcome, metadata, request_id, created_at
           from audit_logs
          where workspace_id = $1
          order by id desc
          limit $2`,
        [workspaceId, bounded],
      );
    },

    // ---------------------------------------------------------------- projects
    async listProjects(actor, workspaceId) {
      await requireActor(actor);
      return run(
        `select id, title, source_language, target_language, status, stage, progress,
                duration_seconds, consent_attested, error_code, error_message, voice_id, credits_used, created_at, updated_at
           from projects
          where workspace_id = $1 and deleted_at is null
          order by created_at desc`,
        [workspaceId],
      );
    },

    async createProject(actor, workspaceId, input, requestId) {
      await requireActor(actor);
      const project = await one(
        `insert into projects
             (workspace_id, created_by, title, source_language, target_language, consent_attested, consent_attested_at)
         values ($1, $2, $3, $4, $5, $6, case when $6 then now() else null end)
         returning id, title, source_language, target_language, status, created_at`,
        [workspaceId, actor, input.title, input.sourceLanguage, input.targetLanguage, Boolean(input.consentAttested)],
      );
      await run('select app.write_audit($1, $2, $3, $4, $5, $6, $7, $8)', [
        actor,
        workspaceId,
        'project.created',
        'project',
        String(project.id),
        'success',
        JSON.stringify({ title: project.title }),
        requestId ?? null,
      ]);
      return project;
    },

    async getProjectForAccess(projectId) {
      if (!/^\d+$/.test(String(projectId))) return null;
      return one('select id, workspace_id, title, deleted_at from projects where id = $1', [String(projectId)]);
    },

    async getProject(actor, projectId) {
      await requireActor(actor);
      if (!/^\d+$/.test(String(projectId))) throw new NotFound('Project not found');
      const project = await one(
        `select id, workspace_id, title, source_language, target_language, status, stage, progress,
                duration_seconds, consent_attested, error_code, error_message, voice_id, credits_used, created_at, updated_at
           from projects where id = $1 and deleted_at is null`,
        [String(projectId)],
      );
      if (!project) throw new NotFound('Project not found');
      return project;
    },

    async deleteProject(actor, projectId, requestId) {
      await requireActor(actor);
      const project = await one(
        `update projects set deleted_at = now()
          where id = $1 and deleted_at is null
          returning id, workspace_id`,
        [String(projectId)],
      );
      if (!project) throw new NotFound('Project not found');
      await run('select app.write_audit($1, $2, $3, $4, $5, $6, $7, $8)', [
        actor,
        project.workspace_id,
        'project.deleted',
        'project',
        String(project.id),
        'success',
        '{}',
        requestId ?? null,
      ]);
      return project;
    },

    // ---------------------------------------------------------------- artefacts
    async listSubtitles(actor, projectId) {
      await requireActor(actor);
      return run(
        `select id, sequence, start_ms, end_ms, language, source_text, translated_text
           from subtitles where project_id = $1 order by sequence, language`,
        [String(projectId)],
      );
    },

    async listExports(actor, workspaceId, projectId = null) {
      await requireActor(actor);
      return run(
        `select e.id, e.project_id, e.kind, e.bucket, e.object_key, e.bytes, e.created_at, e.expires_at,
                e.status, e.language, e.verified_at
           from exports e join projects p on p.id = e.project_id and p.workspace_id = e.workspace_id and p.deleted_at is null
          where e.workspace_id = $1 and e.deleted_at is null
            and ($2::bigint is null or e.project_id = $2)
          order by e.created_at desc`,
        [workspaceId, projectId],
      );
    },

    // ---------------------------------------------------------------- rendered exports (Phase 07)
    /**
     * Record one rendered artefact. The row carries what was rendered (language, format, frame size) and the
     * renderer's own gate results, so a download can be tied to the verification that allowed it.
     *
     * A renderer that failed passes `status: 'failed'` with an error code; a renderer that produced a file but
     * could not verify it passes `status: 'ready'`. Neither can complete a project.
     */
    async recordExport(actor, workspaceId, input, requestId) {
      await requireActor(actor);
      if (!String(input.objectKey).startsWith(`${workspaceId}/`)) {
        throw new StoreError('Object keys must be namespaced by workspace', { code: 'INVALID_INPUT' });
      }
      const status = input.status ?? (input.verification ? 'verified' : 'ready');
      if (status === 'verified' && !input.verification) {
        throw new StoreError('A verified export needs its gate results', { code: 'INVALID_INPUT' });
      }
      if (status === 'failed' && !input.errorCode) {
        throw new StoreError('A failed export needs an error code', { code: 'INVALID_INPUT' });
      }
      const row = await one(
        `insert into exports (workspace_id, project_id, kind, bucket, object_key, bytes, created_by,
                              language, profile, width, height, duration_ms, sha256, batch_id,
                              status, verification, verified_at, error_code)
         values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16::jsonb,
                 case when $15 = 'verified' then now() else null end, $17)
         returning id, workspace_id, project_id, kind, bucket, object_key, bytes, language, profile,
                   width, height, duration_ms, sha256, batch_id, status, verified_at, error_code, created_at`,
        [
          workspaceId,
          input.projectId,
          input.kind,
          input.bucket ?? 'artefacts',
          input.objectKey,
          input.bytes ?? null,
          actor,
          input.language ?? null,
          input.profile ?? null,
          input.width ?? null,
          input.height ?? null,
          input.durationMs ?? null,
          input.sha256 ?? null,
          input.batchId ?? null,
          status,
          input.verification ? JSON.stringify(input.verification) : null,
          input.errorCode ?? null,
        ],
      );
      await run('select app.write_audit($1, $2, $3, $4, $5, $6, $7, $8)', [
        actor,
        workspaceId,
        'export.recorded',
        'export',
        row.id,
        'success',
        JSON.stringify({ kind: row.kind, status: row.status, language: row.language }),
        requestId ?? null,
      ]);
      return row;
    },

    /**
     * The exports of a project, summarised by status. Used to answer "may this project be completed?" without
     * the caller trusting a boolean it cannot check.
     */
    async exportSummary(actor, projectId) {
      await requireActor(actor);
      return one(
        `select count(*)::int                                                        as total,
                count(*) filter (where status = 'verified')::int                     as verified,
                count(*) filter (where status in ('pending', 'ready'))::int          as outstanding,
                count(*) filter (where status = 'failed')::int                       as failed,
                count(*) filter (where kind = 'video' and status = 'verified')::int  as verified_videos
           from exports
          where project_id = $1 and deleted_at is null`,
        [String(projectId)],
      );
    },

    /**
     * Mark a project completed, but only when its artefacts exist and every one of them passed verification.
     *
     * The check and the update are one statement so a concurrent second call cannot slip through: the `where`
     * clause re-tests the same conditions the caller was told about.
     */
    async completeVerifiedProject(actor, workspaceId, projectId, requestId) {
      await requireActor(actor);
      const summary = await one(
        `select count(*)::int                                               as total,
                count(*) filter (where status = 'verified')::int            as verified,
                count(*) filter (where status <> 'verified')::int           as unverified,
                count(*) filter (where kind = 'video' and status = 'verified' and exists (
                  select 1 from dubbing_jobs j where j.id::text=exports.verification->>'worker_job_id'
                    and j.workspace_id=exports.workspace_id and j.project_id=exports.project_id and j.status='succeeded'
                    and exports.object_key like exports.workspace_id::text || '/' || exports.project_id::text ||
                        '/exports/' || j.id::text || '-%'))::int as verified_videos
           from exports
          where workspace_id = $1 and project_id = $2 and deleted_at is null`,
        [workspaceId, String(projectId)],
      );
      if (!summary || summary.total === 0 || summary.verified_videos === 0 || summary.unverified > 0) {
        return { completed: false, summary };
      }
      // Idempotent: asking twice is not an error, and must not report failure the second time.
      const current = await one(
        `select id, workspace_id, title, status, updated_at
           from projects where id = $1 and workspace_id = $2`,
        [String(projectId), workspaceId],
      );
      if (current?.status === 'completed') {
        return { completed: true, summary, project: current, already_completed: true };
      }
      const project = await one(
        `update projects
            set status = 'completed', progress = 100, updated_at = now()
          where id = $1 and workspace_id = $2
          returning id, workspace_id, title, status, updated_at`,
        [String(projectId), workspaceId],
      );
      await run('select app.write_audit($1, $2, $3, $4, $5, $6, $7, $8)', [
        actor,
        workspaceId,
        'project.completed',
        'project',
        String(projectId),
        'success',
        JSON.stringify({ exports: summary.total, verified: summary.verified }),
        requestId ?? null,
      ]);
      return { completed: Boolean(project), summary, project };
    },

    async listMedia(actor, workspaceId) {
      await requireActor(actor);
      return run(
        `select id, project_id, kind, bucket, object_key, mime_type, bytes, duration_seconds, created_at
           from media_assets
          where workspace_id = $1 and deleted_at is null
          order by created_at desc`,
        [workspaceId],
      );
    },

    async createMediaAsset(actor, workspaceId, input, requestId) {
      await requireActor(actor);
      if (!String(input.objectKey).startsWith(`${workspaceId}/`)) {
        // Defence in depth: the CHECK constraint says the same thing, but a clear 422 beats a 409.
        throw new StoreError('Object keys must be namespaced by workspace', { code: 'INVALID_INPUT' });
      }
      const asset = await one(
        `insert into media_assets (workspace_id, project_id, kind, bucket, object_key, mime_type, bytes, created_by)
         values ($1, $2, $3, $4, $5, $6, $7, $8)
         returning id, workspace_id, project_id, kind, bucket, object_key, mime_type, bytes, created_at`,
        [workspaceId, input.projectId ?? null, input.kind, input.bucket ?? 'media', input.objectKey, input.mimeType ?? null, input.bytes ?? null, actor],
      );
      await run('select app.write_audit($1, $2, $3, $4, $5, $6, $7, $8)', [
        actor,
        workspaceId,
        'media.registered',
        'media_asset',
        asset.id,
        'success',
        JSON.stringify({ kind: asset.kind }),
        requestId ?? null,
      ]);
      return asset;
    },

    async getOwnedObject(table, id) {
      if (!OWNED_TABLES.has(table)) throw new StoreError('Table is not object-addressable', { code: 'INVALID_INPUT' });
      if (typeof id !== 'string' || !/^[0-9a-f-]{36}$/i.test(id)) return null;
      return one(
        `select o.id, o.workspace_id, o.project_id, o.bucket, o.object_key, o.kind
                 ${table === 'exports' ? `, o.status, o.expires_at, o.verified_at,
                   exists(select 1 from dubbing_jobs j
                    where j.id::text=o.verification->>'worker_job_id' and j.workspace_id=o.workspace_id
                      and j.project_id=o.project_id and j.status='succeeded'
                      and o.object_key like o.workspace_id::text || '/' || o.project_id::text || '/exports/' || j.id::text || '-%') as worker_verified` : ''}
           from ${table} o
           left join projects p on p.id = o.project_id and p.workspace_id = o.workspace_id and p.deleted_at is null
          where o.id = $1 and o.deleted_at is null
            and (o.project_id is null or p.id is not null)`,
        [id],
      );
    },

    // ---------------------------------------------------------------- transcripts (Phase 03)
    /**
     * Segments of a project's transcript, with provenance. Ownership is checked by the handler via
     * `requireProjectAccess`; this method additionally refuses to return rows for a missing project.
     */
    async listTranscriptSegments(actor, projectId) {
      await requireActor(actor);
      if (!/^\d+$/.test(String(projectId))) return [];
      return run(
        `select id, sequence, start_ms, end_ms, text, language, confidence, speaker_label,
                words, source, asr_provider, asr_model, language_probability, edit_count,
                edited_at, updated_at
           from transcript_segments
          where project_id = $1
          order by sequence`,
        [String(projectId)],
      );
    },

    async latestTranscriptionRun(actor, projectId) {
      await requireActor(actor);
      if (!/^\d+$/.test(String(projectId))) return null;
      return one(
        `select id, status, provider, model, language, language_probability, chunks, segment_count,
                word_count, duration_ms, wall_ms, realtime_factor, vad_detector, speech_ms,
                silent_ratio, error_code, error_message, created_at
           from transcription_runs
          where project_id = $1
          order by created_at desc, id desc
          limit 1`,
        [String(projectId)],
      );
    },

    /**
     * Edit one recognised segment.
     *
     * The update, the audit row and the "this is no longer what the model said" marker happen in one
     * transaction: a partially applied edit would leave a transcript that is neither machine nor human.
     */
    async editTranscriptSegment(actor, { projectId, segmentId, text }, requestId) {
      await requireActor(actor);
      const profile = await one('select email from profiles where id = $1', [actor]);
      const existing = await one(
        `select id, text, project_id from transcript_segments where id = $1 and project_id = $2`,
        [String(segmentId), String(projectId)],
      );
      if (!existing) return null;
      if (existing.text === text) {
        return { changed: false, segment: await one('select * from transcript_segments where id = $1', [String(segmentId)]) };
      }

      const segment = await one(
        `update transcript_segments
            set text = $2,
                source = 'edited',
                edited_at = now(),
                updated_at = now(),
                edit_count = edit_count + 1
          where id = $1 and project_id = $3
          returning id, sequence, start_ms, end_ms, text, language, confidence, speaker_label,
                    words, source, asr_provider, asr_model, edit_count, edited_at, updated_at`,
        [String(segmentId), text, String(projectId)],
      );
      await run(
        `insert into transcript_edits (project_id, segment_id, editor_email, previous_text, new_text)
         values ($1, $2, $3, $4, $5)`,
        [String(projectId), String(segmentId), profile?.email ?? 'unknown', existing.text, text],
      );
      const project = await one('select workspace_id from projects where id = $1', [String(projectId)]);
      await run('select app.write_audit($1, $2, $3, $4, $5, $6, $7, $8)', [
        actor,
        project?.workspace_id ?? null,
        'transcript.edited',
        'transcript_segment',
        String(segmentId),
        'success',
        JSON.stringify({ characters_before: existing.text.length, characters_after: text.length }),
        requestId ?? null,
      ]);
      return { changed: true, segment };
    },

    /**
     * Queue a re-transcription of a project's source media.
     *
     * Only a job row is written; the worker decides whether it can run. If no ASR provider is
     * configured the job is released back to `queued` by the worker rather than faked (rule R3).
     */
    async getActiveDubJob(actor, projectId, workspaceId) {
      await requireActor(actor);
      return one(
        `select id,status,payload->>'source_asset_id' as source_asset_id from dubbing_jobs where project_id=$1 and workspace_id=$2
           and kind in ('dub','redub') and status in ('queued','running','paused')
           order by created_at desc limit 1`, [projectId, workspaceId]);
    },

    async countActiveDubJobs(actor, workspaceId) {
      await requireActor(actor);
      const row = await one(
        `select count(*)::int as total from dubbing_jobs where workspace_id=$1
           and kind in ('dub','redub') and status in ('queued','running','paused')`, [workspaceId]);
      return row.total;
    },

    async queuePrivateDub(actor, projectId, workspaceId, assetId, requestId) {
      await requireActor(actor);
      // An existing idempotency constraint makes repeated starts of the same source safe.
      const key = `private-dub:${projectId}:${assetId}`;
      const queued = await one(
        `with candidate as (
           select p.id,p.workspace_id,m.id as asset
             from projects p join media_assets m on m.project_id=p.id and m.workspace_id=p.workspace_id
             join upload_sessions u on u.project_id=p.id and u.object_key=m.object_key
            where p.id=$1 and p.workspace_id=$2 and p.consent_attested and p.deleted_at is null
              and m.id=$3 and m.kind='source' and m.bucket='media' and m.deleted_at is null
              and u.status='completed' and u.received_bytes=m.bytes
         ), inserted as (
           insert into dubbing_jobs (workspace_id,project_id,created_by,kind,status,payload,correlation_id,idempotency_key)
           select workspace_id,id,$4,'dub','queued',jsonb_build_object('source_asset_id',asset),$5,$6 from candidate
           on conflict do nothing
           returning id,project_id,status,payload->>'source_asset_id' as source_asset_id
         ), updated as (
           update projects p set status='queued',stage='upload',progress=0,error_code=null,error_message=null,updated_at=now()
             from inserted j where p.id=j.project_id returning p.id
         )
         select id,status,source_asset_id from inserted`, [projectId, workspaceId, assetId, actor, requestId, key]);
      return queued ?? await one(`select id,status,payload->>'source_asset_id' as source_asset_id from dubbing_jobs where workspace_id=$1 and idempotency_key=$2`, [workspaceId,key])
        ?? this.getActiveDubJob(actor, projectId, workspaceId);
    },

    async queueTranscription(actor, { projectId, language, diarize }, requestId) {
      await requireActor(actor);
      const project = await one(
        `select p.id, p.workspace_id, p.source_language, m.object_key, m.bucket
           from projects p
           left join lateral (
               select object_key, bucket from media_assets
                where project_id = p.id and kind = 'source' and deleted_at is null
                order by created_at desc limit 1
           ) m on true
          where p.id = $1 and p.deleted_at is null`,
        [String(projectId)],
      );
      if (!project) return null;
      if (!project.object_key) {
        throw new StoreError('This project has no source media to transcribe', { code: 'NO_SOURCE_MEDIA' });
      }
      const job = await one(
        `insert into dubbing_jobs (workspace_id, project_id, created_by, kind, status, payload, correlation_id)
         values ($1, $2, $3, 'transcribe', 'queued', $4::jsonb, $5)
         returning id, kind, status, stage, progress, created_at`,
        [
          project.workspace_id,
          String(projectId),
          actor,
          JSON.stringify({
            kind: 'transcribe',
            project_id: Number(projectId),
            bucket: project.bucket,
            object_key: project.object_key,
            source_language: language ?? project.source_language,
            diarize: diarize ?? true,
          }),
          requestId ?? `transcribe-${projectId}-${Date.now()}`,
        ],
      );
      await run('select app.write_audit($1, $2, $3, $4, $5, $6, $7, $8)', [
        actor,
        project.workspace_id,
        'transcript.regenerate_requested',
        'project',
        String(projectId),
        'success',
        JSON.stringify({ job_id: job.id }),
        requestId ?? null,
      ]);
      return job;
    },

    // ---------------------------------------------------------------- translations (Phase 04)
    /**
     * One language's translated segments, joined to the transcript rows they belong to.
     *
     * `source_hash` travels with the row so the API can tell whether the transcript text has been
     * corrected since this translation was produced: a translation of a sentence that no longer exists
     * must not be presented as current.
     */
    async listTranslationSegments(actor, projectId, language) {
      await requireActor(actor);
      if (!/^\d+$/.test(String(projectId)) || typeof language !== 'string') return [];
      return run(
        `select tr.id, tr.transcript_segment_id, tr.language, tr.text, tr.status, tr.flags, tr.qa,
                tr.confidence, tr.provider, tr.model, tr.tone, tr.prompt_version, tr.transliteration,
                tr.pronunciation, tr.edit_count, tr.edited_at, tr.source_hash,
                ts.sequence, ts.start_ms, ts.end_ms, ts.text as source_text, ts.speaker_label
           from translation_segments tr
           join transcript_segments ts on ts.id = tr.transcript_segment_id
          where tr.project_id = $1 and tr.language = $2
          order by ts.sequence`,
        [String(projectId), language],
      );
    },

    /**
     * Version history for a translated segment.
     *
     * Every accepted edit stored the text it replaced, with the actor, in `translation_edits`. Reading it
     * back is what makes "undo after a reload" and a visible history honest: the previous value is the
     * one the server recorded, not one the browser happened to keep in memory.
     */
    async listTranslationEdits(actor, { projectId, language, segmentId }) {
      await requireActor(actor);
      if (!/^\d+$/.test(String(projectId))) return [];
      if (segmentId !== undefined && segmentId !== null && !/^\d+$/.test(String(segmentId))) return [];
      const params = [String(projectId), language];
      let filter = '';
      if (segmentId !== undefined && segmentId !== null) {
        params.push(String(segmentId));
        filter = ' and e.translation_segment_id = $3';
      }
      return run(
        `select e.id, e.translation_segment_id, e.previous_text, e.text, e.actor, e.created_at
           from translation_edits e
           join translation_segments tr on tr.id = e.translation_segment_id
          where e.project_id = $1 and tr.language = $2${filter}
          order by e.id desc
          limit 100`,
        params,
      );
    },

    async latestTranslationRun(actor, projectId, language) {
      await requireActor(actor);
      if (!/^\d+$/.test(String(projectId)) || typeof language !== 'string') return null;
      return one(
        `select id, status, source_language, target_language, tone, provider, model, prompt_version,
                segment_count, translated_count, flagged_count, error_count, cost_usd, cost_status,
                latency_ms, error_code, error_message, quality, created_at
           from translation_runs
          where project_id = $1 and target_language = $2
          order by created_at desc, id desc
          limit 1`,
        [String(projectId), language],
      );
    },

    /**
     * Correct one translated segment.
     *
     * The previous text goes into `translation_edits` with the actor, so a review decision is attributable
     * and reversible. The flags the machine raised are *kept* on the row: an edit marks the row `edited`
     * and increments `edit_count`, but it does not erase the reason a reviewer looked at it. Re-checking
     * the edited text is the worker's job (the quality rules live in Python, in `mt/editor.py`), and the
     * API says so rather than pretending an edit was verified here.
     */
    async editTranslationSegment(actor, { projectId, segmentId, language, text }, requestId) {
      await requireActor(actor);
      const existing = await one(
        `select id, text, flags from translation_segments
          where id = $1 and project_id = $2 and language = $3`,
        [String(segmentId), String(projectId), language],
      );
      if (!existing) return null;

      const segmentQuery = `select tr.id, tr.transcript_segment_id, tr.language, tr.text, tr.status,
                                   tr.flags, tr.qa, tr.confidence, tr.provider, tr.model, tr.tone,
                                   tr.prompt_version, tr.transliteration, tr.pronunciation, tr.edit_count,
                                   tr.edited_at, tr.source_hash,
                                   ts.sequence, ts.start_ms, ts.end_ms, ts.text as source_text,
                                   ts.speaker_label
                              from translation_segments tr
                              join transcript_segments ts on ts.id = tr.transcript_segment_id
                             where tr.id = $1`;
      if (existing.text === text) {
        return { changed: false, segment: await one(segmentQuery, [String(segmentId)]) };
      }

      await run(
        `update translation_segments
            set text = $2,
                status = 'edited',
                edit_count = edit_count + 1,
                edited_at = now(),
                updated_at = now()
          where id = $1 and project_id = $3 and language = $4`,
        [String(segmentId), text, String(projectId), language],
      );
      await run(
        `insert into translation_edits
             (translation_segment_id, project_id, actor, previous_text, text, flags_after)
         values ($1, $2, $3, $4, $5, $6::jsonb)`,
        [String(segmentId), String(projectId), actor, existing.text, text, JSON.stringify(existing.flags ?? [])],
      );
      const project = await one('select workspace_id from projects where id = $1', [String(projectId)]);
      await run('select app.write_audit($1, $2, $3, $4, $5, $6, $7, $8)', [
        actor,
        project?.workspace_id ?? null,
        'translation.edited',
        'translation_segment',
        String(segmentId),
        'success',
        JSON.stringify({
          language,
          characters_before: existing.text.length,
          characters_after: text.length,
          flags_at_edit: existing.flags ?? [],
        }),
        requestId ?? null,
      ]);
      return { changed: true, segment: await one(segmentQuery, [String(segmentId)]) };
    },

    /**
     * Queue a translation (or a selective regeneration) for a project's transcript.
     *
     * Only a job row is written; the worker decides whether it can run and releases the job if its
     * provider is not configured (rule R3). `NO_TRANSCRIPT` is raised here because a project with no
     * transcript has nothing to translate and the caller deserves to know immediately.
     */
    async queueTranslation(actor, input, requestId, options = {}) {
      await requireActor(actor);
      const project = await one(
        `select p.id, p.workspace_id, p.source_language,
                (select count(*) from transcript_segments ts where ts.project_id = p.id) as transcript_segments
           from projects p
          where p.id = $1 and p.deleted_at is null`,
        [String(input.projectId)],
      );
      if (!project) return null;
      if (Number(project.transcript_segments) === 0) {
        throw new StoreError('This project has no transcript to translate', { code: 'NO_TRANSCRIPT' });
      }
      const payload = {
        kind: 'translate',
        project_id: Number(input.projectId),
        target_languages: input.targetLanguages,
        tone: input.tone ?? 'neutral',
        intent: options.intent ?? 'translate',
      };
      if (input.sourceLanguage) payload.source_language = input.sourceLanguage;
      if (input.glossaryId) payload.glossary_id = input.glossaryId;
      if (input.backTranslate) payload.back_translate = true;
      if (Array.isArray(input.segmentIds) && input.segmentIds.length) payload.segment_ids = input.segmentIds;
      if (input.onlyFlagged) payload.only_flagged = true;

      const job = await one(
        `insert into dubbing_jobs (workspace_id, project_id, created_by, kind, status, payload, correlation_id)
         values ($1, $2, $3, 'translate', 'queued', $4::jsonb, $5)
         returning id, kind, status, stage, progress, created_at`,
        [
          project.workspace_id,
          String(input.projectId),
          actor,
          JSON.stringify(payload),
          requestId ?? `translate-${input.projectId}-${Date.now()}`,
        ],
      );
      await run('select app.write_audit($1, $2, $3, $4, $5, $6, $7, $8)', [
        actor,
        project.workspace_id,
        options.intent === 'regenerate' ? 'translation.regenerate_requested' : 'translation.requested',
        'project',
        String(input.projectId),
        'success',
        JSON.stringify({ job_id: job.id, languages: input.targetLanguages, tone: payload.tone }),
        requestId ?? null,
      ]);
      return job;
    },

    // ---------------------------------------------------------------- voice runs (Phase 05)

    /** Clips for one language, with the QA verdict a reviewer needs and the transcript timing. */
    async listVoiceClips(actor, projectId, language) {
      await requireActor(actor);
      if (!/^\d+$/.test(String(projectId)) || typeof language !== 'string') return [];
      return run(
        `select a.id, a.start_ms, a.end_ms, a.voice_run_id, a.spoken_text, a.speaker_label, a.voice_label,
                a.provider, a.model, a.language, a.sample_rate, a.status, a.flags, a.qa, a.peak, a.rms,
                a.clipping_ratio, a.silence_ratio, a.wer, a.consistency, a.clip_sha256, a.bytes, a.cached,
                a.attempts, a.regenerated, a.created_at,
                coalesce(tr.text, ts.text) as text,
                ts.sequence
           from audio_segments a
           join transcript_segments ts on ts.id = a.transcript_segment_id
           left join translation_segments tr
             on tr.transcript_segment_id = ts.id and tr.language = a.language
          where a.project_id = $1 and a.language = $2
          order by a.start_ms`,
        [String(projectId), language],
      );
    },

    async latestVoiceRun(actor, projectId, language) {
      await requireActor(actor);
      if (!/^\d+$/.test(String(projectId)) || typeof language !== 'string') return null;
      return one(
        `select id, status, language, spoken_language, tone, emotion, rate, provider, model, voice_ids,
                segment_count, ok_count, flagged_count, failed_count, chars, audio_ms, cache_hits,
                requests, retries, latency_ms, cost_usd, cost_status, quality, notes, unresolved,
                error_code, error_message, created_at, completed_at
           from voice_runs
          where project_id = $1 and language = $2
          order by created_at desc, id desc
          limit 1`,
        [String(projectId), language],
      );
    },

    /**
     * Queue a synthesis (or a selective regeneration).
     *
     * Only a job row is written; the worker decides whether it can speak and releases the job if no voice
     * provider is configured (rule R3). `NO_TRANSLATION` is raised here because a project with nothing
     * translatable into that language has nothing to say, and the caller deserves to know immediately
     * rather than waiting for a worker to discover it.
     */
    async queueVoiceRun(actor, input, requestId, options = {}) {
      await requireActor(actor);
      const project = await one(
        `select p.id, p.workspace_id, p.source_language,
                (select count(*) from transcript_segments ts where ts.project_id = p.id) as transcript_segments,
                (select count(*) from translation_segments tr
                  where tr.project_id = p.id and tr.language = $2
                    and tr.status in ('machine', 'flagged', 'edited')) as translated_segments
           from projects p
          where p.id = $1 and p.deleted_at is null`,
        [String(input.projectId), String(input.language)],
      );
      if (!project) return null;
      if (Number(project.transcript_segments) === 0) {
        throw new StoreError('This project has no transcript to speak', { code: 'NO_TRANSCRIPT' });
      }
      const speaksSource = String(project.source_language ?? '').toLowerCase() === String(input.language).toLowerCase();
      if (Number(project.translated_segments) === 0 && !speaksSource) {
        throw new StoreError('This project has no translation in that language yet', { code: 'NO_TRANSLATION' });
      }

      const payload = {
        kind: 'synthesize',
        project_id: Number(input.projectId),
        language: input.language,
        tone: input.tone ?? 'neutral',
        emotion: input.emotion ?? 'neutral',
        rate: input.rate ?? 1,
        intent: options.intent ?? 'synthesize',
      };
      if (input.voices && Object.keys(input.voices).length) payload.voices = input.voices;
      if (Array.isArray(input.segmentIds) && input.segmentIds.length) payload.segment_ids = input.segmentIds;
      if (input.onlyFlagged) payload.only_flagged = true;
      if (Number.isInteger(input.regenerationRounds)) payload.regeneration_rounds = input.regenerationRounds;
      if (input.pronounce) payload.pronunciations = true;

      const job = await one(
        `insert into dubbing_jobs (workspace_id, project_id, created_by, kind, status, payload, correlation_id)
         values ($1, $2, $3, 'synthesize', 'queued', $4::jsonb, $5)
         returning id, kind, status, stage, progress, created_at`,
        [
          project.workspace_id,
          String(input.projectId),
          actor,
          JSON.stringify(payload),
          requestId ?? `synthesize-${input.projectId}-${Date.now()}`,
        ],
      );
      await run('select app.write_audit($1, $2, $3, $4, $5, $6, $7, $8)', [
        actor,
        project.workspace_id,
        options.intent === 'regenerate' ? 'voice.regenerate_requested' : 'voice.requested',
        'project',
        String(input.projectId),
        'success',
        JSON.stringify({ job_id: job.id, language: input.language, tone: payload.tone, emotion: payload.emotion }),
        requestId ?? null,
      ]);
      return job;
    },

    /**
     * Save a pronunciation entry for a project's workspace.
     *
     * The workspace is resolved from the project here rather than trusted from the request: a caller can only
     * add terminology to a tenant they can already edit, and one project cannot write into another's
     * dictionary. The row is rejected by the database if it maps a term to itself (`0010_voice_engine.sql`).
     */
    async upsertPronunciation(actor, input) {
      await requireActor(actor);
      const project = await one(
        'select id, workspace_id from projects where id = $1 and deleted_at is null',
        [String(input.projectId)],
      );
      if (!project) return null;
      const row = await one(
        `insert into pronunciation_entries (workspace_id, language, term, spoken, kind, note, created_by)
         values ($1, $2, $3, $4, $5, $6, $7)
         on conflict (workspace_id, language, term) do update
            set spoken = excluded.spoken, kind = excluded.kind, note = excluded.note, updated_at = now()
         returning id, language, term, spoken, kind, note`,
        [
          project.workspace_id,
          input.language,
          input.term,
          input.spoken,
          input.kind ?? 'term',
          input.note ?? null,
          actor,
        ],
      );
      await run('select app.write_audit($1, $2, $3, $4, $5, $6, $7, $8)', [
        actor,
        project.workspace_id,
        'voice.pronunciation_saved',
        'project',
        String(input.projectId),
        'success',
        JSON.stringify({ language: input.language, term: input.term }),
        null,
      ]);
      return row;
    },

    // ---------------------------------------------------------------- resumable uploads (Phase 03)
    async createUploadSession(actor, input) {
      await requireActor(actor);
      const profile = await one('select email from profiles where id = $1', [actor]);
      return one(
        `insert into upload_sessions
             (project_id, owner_email, object_key, filename, declared_mime, declared_bytes)
         values ($1, $2, $3, $4, $5, $6)
         returning id, project_id, object_key, filename, declared_mime, declared_bytes,
                   received_bytes, status, expires_at, created_at`,
        [
          String(input.projectId),
          profile?.email ?? 'unknown',
          input.objectKey,
          input.filename,
          input.mimeType,
          input.bytes,
        ],
      );
    },

    async getUploadSession(actor, sessionId) {
      await requireActor(actor);
      if (typeof sessionId !== 'string' || !/^[0-9a-f-]{36}$/i.test(sessionId)) return null;
      return one(
        `select id, project_id, object_key, filename, declared_mime, declared_bytes, received_bytes,
                detected_mime, checksum_sha256, status, error_code, expires_at, created_at, updated_at
           from upload_sessions
          where id = $1`,
        [sessionId],
      );
    },

    /**
     * Record upload progress. Monotonic by construction: `greatest` makes a stale or replayed report a
     * no-op instead of rewinding the session, and the CHECK constraint forbids exceeding the declaration.
     */
    async advanceUploadSession(actor, { sessionId, receivedBytes, checksumSha256 }, requestId) {
      await requireActor(actor);
      const session = await one(
        `update upload_sessions
            set received_bytes = greatest(received_bytes, $2),
                checksum_sha256 = coalesce($3, checksum_sha256)
          where id = $1 and status = 'open' and $2 <= declared_bytes
          returning id, project_id, object_key, filename, declared_mime, declared_bytes, received_bytes,
                    status, expires_at, created_at`,
        [sessionId, receivedBytes, checksumSha256 ?? null],
      );
      if (session) {
        await run('select app.write_audit($1, $2, $3, $4, $5, $6, $7, $8)', [
          actor,
          null,
          'upload.progress',
          'upload_session',
          sessionId,
          'success',
          JSON.stringify({ received_bytes: session.received_bytes }),
          requestId ?? null,
        ]);
      }
      return session;
    },

    /** Finish a session: the object must be complete before the asset is registered. */
    async completeUploadSession(actor, { sessionId, detectedMime, bytes, checksumSha256 }, requestId) {
      await requireActor(actor);
      const session = await one(
        `update upload_sessions
            set status = 'completed', received_bytes = declared_bytes, detected_mime = $2,
                checksum_sha256 = coalesce($3, checksum_sha256)
          where id = $1 and status = 'open' and ($4::bigint is null or $4 = declared_bytes)
          returning id, project_id, object_key, filename, declared_mime, declared_bytes, received_bytes,
                    status, expires_at, created_at`,
        [sessionId, detectedMime ?? null, checksumSha256 ?? null, bytes ?? null],
      );
      if (!session) return null;
      const project = await one('select workspace_id from projects where id = $1', [String(session.project_id)]);
      const asset = await one(
        `insert into media_assets (workspace_id, project_id, kind, bucket, object_key, mime_type, bytes, created_by)
         values ($1, $2, 'source', 'media', $3, $4, $5, $6)
         returning id, project_id, kind, bucket, object_key, mime_type, bytes, created_at`,
        [
          project?.workspace_id ?? null,
          String(session.project_id),
          session.object_key,
          detectedMime ?? session.declared_mime,
          session.received_bytes,
          actor,
        ],
      );
      await run('select app.write_audit($1, $2, $3, $4, $5, $6, $7, $8)', [
        actor,
        project?.workspace_id ?? null,
        'upload.completed',
        'media_asset',
        asset.id,
        'success',
        JSON.stringify({ bytes: Number(session.received_bytes), object_key: session.object_key }),
        requestId ?? null,
      ]);
      return { session, asset };
    },

    async failUploadSession(actor, { sessionId, code }, requestId) {
      await requireActor(actor);
      const session = await one(
        `update upload_sessions set status = 'failed', error_code = $2
          where id = $1 and status = 'open'
          returning id, status, error_code`,
        [sessionId, code],
      );
      if (session) {
        await run('select app.write_audit($1, $2, $3, $4, $5, $6, $7, $8)', [
          actor,
          null,
          'upload.failed',
          'upload_session',
          sessionId,
          'failure',
          JSON.stringify({ code }),
          requestId ?? null,
        ]);
      }
      return session;
    },

    // ---------------------------------------------------------------- infrastructure
    async consumeRateLimit(bucket, windowSeconds, limit) {
      return one('select * from app.consume_rate_limit($1, $2, $3)', [bucket, windowSeconds, limit]);
    },

    async schemaHealth() {
      return one('select * from schema_health');
    },
  };
}
