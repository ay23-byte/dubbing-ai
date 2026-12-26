/**
 * Workspace, membership, invitation, audit and account endpoints.
 *
 * Every one of them resolves the caller's role from the database (never from the request) and passes
 * the minimum role the operation needs. The kernel has already rejected anonymous or expired tokens,
 * so `ctx.user.id` here is a verified identity.
 */
import { z } from 'zod';
import { arrayOf, auditSchema, inviteSchema, memberSchema, okSchema, profileSchema, workspaceSchema } from '../contracts-tenancy.js';
import { forbidden, notConfigured, unauthorized } from '../http.js';
import { createInviteToken, hashInviteToken, inviteExpiryFromNow, maskEmail } from '../invites.js';
import { auditRow, inviteRow, memberRow, profileRow, workspaceRow } from '../serialize.js';
import { requireMembership } from '../tenancy.js';
import { parseOrThrow, inviteAcceptSchema, inviteCreateSchema, memberRemoveSchema, memberRoleSchema, profileUpdateSchema, workspaceCreateSchema, workspaceRenameSchema, uuidSchema } from '../validation-tenancy.js';

const workspacesResponse = z.union([arrayOf(workspaceSchema), workspaceSchema, okSchema]);

function store(ctx) {
  if (!ctx.deps?.store) throw notConfigured('Workspace data');
  return ctx.deps.store;
}

function slugify(name, randomSuffix) {
  const base = name
    .toLowerCase()
    .normalize('NFKD')
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 48);
  const stem = base.length >= 3 ? base : 'workspace';
  return `${stem}-${randomSuffix}`.slice(0, 62).replace(/-+$/g, '');
}

const SLUG_SUFFIX = () => globalThis.crypto.randomUUID().slice(0, 6);

// ------------------------------------------------------------------ /api/workspaces
export const workspacesRoute = {
  methods: ['GET', 'POST'],
  response: workspacesResponse,
  rateLimit: { limit: 60, windowSeconds: 3600, scope: 'user' },

  async run(ctx) {
    const db = store(ctx);
    const actor = ctx.user.id;

    if (ctx.req.method === 'GET') {
      const workspaces = await db.listWorkspaces(actor);
      return { body: workspaces.map(workspaceRow) };
    }

    const input = parseOrThrow(workspaceCreateSchema, ctx.body);
    const slug = input.slug ?? slugify(input.name, SLUG_SUFFIX());
    const created = await db.createWorkspace(actor, { name: input.name, slug }, ctx.requestId);
    ctx.log.info('workspace.created', { workspaceId: created.id, slug });
    return { status: 201, body: { ...workspaceRow({ ...created, role: 'owner' }), credit_balance: 15 } };
  },
};

// ------------------------------------------------------------------ /api/workspace
export const workspaceRoute = {
  methods: ['GET', 'PATCH'],
  response: workspaceResponseForSingle(),
  rateLimit: { limit: 120, windowSeconds: 3600, scope: 'user' },

  async run(ctx) {
    const db = store(ctx);
    const actor = ctx.user.id;

    if (ctx.req.method === 'PATCH') {
      const input = parseOrThrow(workspaceRenameSchema, ctx.body);
      await requireMembership(db, actor, input.workspace_id, 'admin');
      await db.renameWorkspace(actor, input.workspace_id, input.name, ctx.requestId);
      return { body: workspaceRow(await db.getWorkspace(actor, input.workspace_id)) };
    }

    const workspaceId = parseOrThrow(z.object({ id: uuidSchema }).strict(), ctx.query).id;
    await requireMembership(db, actor, workspaceId, 'viewer');
    const workspace = await db.getWorkspace(actor, workspaceId);
    return { body: workspaceRow(workspace) };
  },
};

function workspaceResponseForSingle() {
  return z.union([workspaceSchema, okSchema]);
}

// ------------------------------------------------------------------ /api/workspace/members
export const membersRoute = {
  methods: ['GET', 'PATCH', 'DELETE'],
  response: z.union([arrayOf(memberSchema), okSchema]),
  rateLimit: { limit: 120, windowSeconds: 3600, scope: 'user' },

  async run(ctx) {
    const db = store(ctx);
    const actor = ctx.user.id;

    if (ctx.req.method === 'GET') {
      const workspaceId = parseOrThrow(z.object({ workspace_id: uuidSchema }).strict(), ctx.query).workspace_id;
      await requireMembership(db, actor, workspaceId, 'viewer');
      const members = await db.listMembers(actor, workspaceId);
      return { body: members.map(memberRow) };
    }

    if (ctx.req.method === 'PATCH') {
      const input = parseOrThrow(memberRoleSchema, ctx.body);
      await requireMembership(db, actor, input.workspace_id, 'admin');
      await db.changeMemberRole(actor, input.workspace_id, input.profile_id, input.role, ctx.requestId);
      return { body: { ok: true } };
    }

    const input = parseOrThrow(memberRemoveSchema, ctx.body);
    // A member may always leave; removing someone else needs admin.
    const minimum = input.profile_id === actor ? 'viewer' : 'admin';
    await requireMembership(db, actor, input.workspace_id, minimum);
    await db.removeMember(actor, input.workspace_id, input.profile_id, ctx.requestId);
    return { body: { ok: true } };
  },
};

// ------------------------------------------------------------------ /api/workspace/invites
export const invitesRoute = {
  methods: ['GET', 'POST', 'DELETE'],
  response: z.union([arrayOf(inviteSchema), inviteSchema, okSchema]),
  rateLimit: { limit: 40, windowSeconds: 3600, scope: 'user' },

  async run(ctx) {
    const db = store(ctx);
    const actor = ctx.user.id;

    if (ctx.req.method === 'GET') {
      const workspaceId = parseOrThrow(z.object({ workspace_id: uuidSchema }).strict(), ctx.query).workspace_id;
      await requireMembership(db, actor, workspaceId, 'admin');
      return { body: (await db.listInvites(actor, workspaceId)).map(inviteRow) };
    }

    if (ctx.req.method === 'DELETE') {
      const { workspace_id: workspaceId, id } = parseOrThrow(
        z.object({ workspace_id: uuidSchema, id: uuidSchema }).strict(),
        ctx.query,
      );
      await requireMembership(db, actor, workspaceId, 'admin');
      await db.revokeInvite(actor, workspaceId, id, ctx.requestId);
      return { body: { ok: true } };
    }

    const input = parseOrThrow(inviteCreateSchema, ctx.body);
    await requireMembership(db, actor, input.workspace_id, 'admin');

    const { token } = createInviteToken();
    const invite = await db.createInvite(
      actor,
      input.workspace_id,
      {
        email: input.email,
        role: input.role,
        tokenHash: hashInviteToken(token),
        expiresAt: inviteExpiryFromNow(input.expires_in_hours),
      },
      ctx.requestId,
    );

    // The raw token is returned exactly once, to the inviter, who delivers it out of band (e-mail in
    // Phase 03). It is never stored and never included in list responses.
    ctx.log.info('invite.created', { workspaceId: input.workspace_id, email: maskEmail(input.email), role: input.role });
    return {
      status: 201,
      body: {
        ...inviteRow(invite),
        token,
        accept_url: `/invite?token=${encodeURIComponent(token)}`,
      },
    };
  },
};

// ------------------------------------------------------------------ /api/invites/accept
export const inviteAcceptRoute = {
  methods: ['POST'],
  response: z.object({ ok: z.literal(true), workspace_id: uuidSchema }),
  rateLimit: { limit: 20, windowSeconds: 3600, scope: 'user' },

  async run(ctx) {
    const db = store(ctx);
    const actor = ctx.user.id;
    if (!actor) throw unauthorized('A verified session is required to accept an invitation');

    const input = parseOrThrow(inviteAcceptSchema, ctx.body);
    const workspaceId = await db.acceptInvite(actor, hashInviteToken(input.token), ctx.requestId);
    ctx.log.info('invite.accepted', { workspaceId });
    return { body: { ok: true, workspace_id: workspaceId } };
  },
};

// ------------------------------------------------------------------ /api/workspace/audit-logs
export const auditRoute = {
  methods: ['GET'],
  response: arrayOf(auditSchema),
  rateLimit: { limit: 120, windowSeconds: 3600, scope: 'user' },

  async run(ctx) {
    const db = store(ctx);
    const query = parseOrThrow(
      z.object({ workspace_id: uuidSchema, limit: z.coerce.number().int().min(1).max(200).optional() }).strict(),
      ctx.query,
    );
    await requireMembership(db, ctx.user.id, query.workspace_id, 'admin');
    const logs = await db.listAuditLogs(ctx.user.id, query.workspace_id, { limit: query.limit ?? 50 });
    return { body: logs.map(auditRow) };
  },
};

// ------------------------------------------------------------------ /api/auth/session
export const sessionRoute = {
  methods: ['GET'],
  response: z.object({ user: profileSchema, workspaces: arrayOf(workspaceSchema) }),

  async run(ctx) {
    const db = store(ctx);
    const actor = ctx.user.id;
    const profile = await db.getProfile(actor);
    if (!profile) {
      // Authenticated by Supabase but no profile row: the trigger has not run or the account was
      // deleted. Fail closed rather than inventing a profile.
      throw forbidden('No active profile for this account');
    }
    const workspaces = await db.listWorkspaces(actor);
    return { body: { user: profileRow(profile), workspaces: workspaces.map(workspaceRow) } };
  },
};

// ------------------------------------------------------------------ /api/account
export const accountRoute = {
  methods: ['GET', 'PATCH', 'DELETE'],
  response: z.union([
    profileSchema,
    okSchema,
    z.object({
      ok: z.literal(true),
      deletion: z.object({
        workspaces_deleted: z.number(),
        memberships_removed: z.number(),
        media_flagged: z.number(),
        retention_days: z.number(),
      }),
    }),
  ]),

  async run(ctx) {
    const db = store(ctx);
    const actor = ctx.user.id;

    if (ctx.req.method === 'GET') {
      return { body: profileRow(await db.getProfile(actor)) };
    }

    if (ctx.req.method === 'PATCH') {
      const input = parseOrThrow(profileUpdateSchema, ctx.body);
      return {
        body: profileRow(
          await db.updateProfile(actor, {
            displayName: input.display_name ?? null,
            locale: input.locale ?? null,
            avatarUrl: input.avatar_url ?? null,
          }),
        ),
      };
    }

    // DELETE = request deletion. The profile is marked immediately (sessions stop working), media is
    // flagged, and physical deletion + storage purge is performed by the retention worker.
    const result = await db.requestAccountDeletion(actor, ctx.requestId);
    ctx.log.info('account.deletion_requested', {
      workspacesDeleted: result.workspacesDeleted,
      membershipsRemoved: result.membershipsRemoved,
      mediaFlagged: result.mediaFlagged,
    });
    return {
      body: {
        ok: true,
        deletion: {
          workspaces_deleted: result.workspacesDeleted,
          memberships_removed: result.membershipsRemoved,
          media_flagged: result.mediaFlagged,
          retention_days: 30,
        },
      },
    };
  },
};
