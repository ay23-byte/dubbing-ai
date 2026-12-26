/**
 * Authorization: the role matrix and the single gate every workspace-scoped handler goes through
 * (SEC-003, D-07).
 *
 * Why this module exists rather than checks sprinkled in handlers: the previous code trusted
 * `?email=` from the caller, so any request could read any project. Authorization now has exactly
 * three inputs — the verified user id, the resource id, and the minimum role — and it always asks the
 * database whose row it is. There is no code path where a caller supplies the owner.
 */

export const ROLES = ['viewer', 'editor', 'admin', 'owner'];

/** Numeric rank so "at least editor" is one comparison instead of a permission table per route. */
const RANK = { viewer: 1, editor: 2, admin: 3, owner: 4 };

/** Capability names used by the UI to grey out buttons; the server re-checks, always. */
export const CAPABILITIES = {
  'workspace:read': 'viewer',
  'workspace:update': 'admin',
  'workspace:delete': 'owner',
  'member:invite': 'admin',
  'member:remove': 'admin',
  'member:role': 'admin',
  'audit:read': 'admin',
  'project:read': 'viewer',
  'project:create': 'editor',
  'project:update': 'editor',
  'project:delete': 'editor',
  'media:read': 'viewer',
  'media:upload': 'editor',
  'media:delete': 'editor',
  'export:read': 'viewer',
  'export:create': 'editor',
  'billing:read': 'admin',
  'billing:manage': 'owner',
};

export function roleSatisfies(role, minimum) {
  return (RANK[role] ?? 0) >= (RANK[minimum] ?? Number.POSITIVE_INFINITY);
}

export function can(role, capability) {
  const minimum = CAPABILITIES[capability];
  if (!minimum) throw new Error(`Unknown capability: ${capability}`);
  return roleSatisfies(role, minimum);
}

/** Thrown by the gates; the kernel maps it to a 403 with a stable code and no internals. */
export class AccessDenied extends Error {
  constructor(message = 'You do not have access to this resource') {
    super(message);
    this.name = 'AccessDenied';
    this.status = 403;
    this.code = 'FORBIDDEN';
  }
}

export class NotFound extends Error {
  constructor(message = 'Resource not found') {
    super(message);
    this.name = 'NotFound';
    this.status = 404;
    this.code = 'NOT_FOUND';
  }
}

/**
 * Resolve the caller's membership, or fail. A workspace the caller is not in is reported as *not
 * found* rather than *forbidden*, so the API does not confirm that someone else's workspace exists.
 *
 * @param {{ getMembership: (userId: string, workspaceId: string) => Promise<{role: string}|null> }} store
 */
export async function requireMembership(store, userId, workspaceId, minimum = 'viewer') {
  if (!workspaceId || typeof workspaceId !== 'string') throw new NotFound('Workspace not found');
  const membership = await store.getMembership(userId, workspaceId);
  if (!membership) throw new NotFound('Workspace not found');
  if (!roleSatisfies(membership.role, minimum)) {
    throw new AccessDenied(`This action requires the ${minimum} role`);
  }
  return membership;
}

/**
 * Project-scoped access. Ownership is derived from `projects.workspace_id` — never from a field in
 * the request — and the workspace role is then checked.
 *
 * @param {{ getProject: (projectId: string|number) => Promise<any>, getMembership: Function }} store
 */
export async function requireProjectAccess(store, userId, projectId, minimum = 'viewer') {
  const project = await store.getProjectForAccess(projectId);
  if (!project) throw new NotFound('Project not found');
  const membership = await store.getMembership(userId, project.workspace_id);
  if (!membership) throw new NotFound('Project not found');
  if (!roleSatisfies(membership.role, minimum)) {
    throw new AccessDenied(`This action requires the ${minimum} role`);
  }
  return { project, role: membership.role };
}

/**
 * Ownership predicate shared by media and exports: the row must belong to the same workspace as the
 * project, and the caller must be a member of that workspace. Returns the row or throws 404.
 */
export async function requireObjectAccess(store, userId, { table, id }, minimum = 'viewer') {
  const row = await store.getOwnedObject(table, id);
  if (!row) throw new NotFound('File not found');
  const membership = await store.getMembership(userId, row.workspace_id);
  if (!membership) throw new NotFound('File not found');
  if (!roleSatisfies(membership.role, minimum)) throw new AccessDenied(`This action requires the ${minimum} role`);
  return { row, role: membership.role };
}
