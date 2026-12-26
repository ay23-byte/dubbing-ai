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
                duration_seconds, created_at, updated_at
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
                duration_seconds, consent_attested, created_at, updated_at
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

    async listExports(actor, workspaceId) {
      await requireActor(actor);
      return run(
        `select id, project_id, kind, bucket, object_key, bytes, created_at, expires_at
           from exports
          where workspace_id = $1 and deleted_at is null
          order by created_at desc`,
        [workspaceId],
      );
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
        `select id, workspace_id, project_id, bucket, object_key, kind
           from ${table} where id = $1`,
        [id],
      );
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
