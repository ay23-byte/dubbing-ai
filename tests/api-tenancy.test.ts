import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { createTokenVerifier } from '../server/jwt.js';
import { makeRoute } from '../server/kernel.js';
import { createPostgresStore } from '../server/store-postgres.js';
import { accountRoute, auditRoute, inviteAcceptRoute, invitesRoute, membersRoute, sessionRoute, workspaceRoute, workspacesRoute } from '../server/handlers/workspaces.js';
import { mediaRoute, signedUrlRoute, workspaceProjectRoute, workspaceProjectsRoute, workspaceSubtitlesRoute } from '../server/handlers/workspace-projects.js';
import { callRoute } from './fakes/http';
import { createTestDatabase, seedUser, type SeededUser, type TestDatabase } from './support/database';
import { signToken, TEST_ISSUER, TEST_JWT_SECRET, TEST_PROJECT_URL } from './support/tokens';

/**
 * End-to-end acceptance: two independent users register, create workspaces and projects, and neither
 * can reach the other's data.
 *
 * Everything below runs through the real route kernel, the real handler code, the real SQL store and
 * the real migrations — only the transport (a request/response double) and the storage provider are
 * substituted, because they are an HTTP server and a vendor API respectively.
 */

let db: TestDatabase;
let alice: SeededUser;
let bob: SeededUser;
let carol: SeededUser;
let dave: SeededUser;

const signedUrls: Array<Record<string, unknown>> = [];

const config = {
  allowedOrigins: ['https://app.example.com'],
  supabaseUrl: TEST_PROJECT_URL,
  serviceRoleKey: 'test-service-role',
  anonKey: 'test-anon',
  jwtSecret: TEST_JWT_SECRET,
  databaseUrl: 'postgres://unused-in-tests',
  authConfigured: true,
  databaseConfigured: true,
  tenancyConfigured: true,
  storageConfigured: true,
  billingConfigured: false,
  resendConfigured: false,
  providers: { asr: '', mt: '', tts: '', separation: '' },
  pipelineConfigured: false,
  spendCapUsd: 0,
  maxConcurrentJobsPerUser: 2,
};

const verifier = createTokenVerifier({ secret: TEST_JWT_SECRET, issuer: TEST_ISSUER, audience: 'authenticated' });

let deps: Record<string, unknown>;

// The route specs are untyped plain objects in production code; the kernel validates them.
// eslint-disable-next-line @typescript-eslint/no-explicit-any
function route(spec: any, overrides: Record<string, unknown> = {}) {
  return makeRoute({ ...spec, ...overrides }, {
    getConfig: () => config,
    getDeps: () => deps,
    logger: { child: () => ({ info() {}, warn() {}, error() {} }) },
  });
}

const tokenFor = (user: SeededUser, overrides: Record<string, unknown> = {}) =>
  signToken({ sub: user.id, email: user.email, ...overrides });

beforeAll(async () => {
  db = await createTestDatabase();
  alice = await seedUser(db, 'alice@example.com', 'Alice');
  bob = await seedUser(db, 'bob@example.com', 'Bob');
  carol = await seedUser(db, 'carol@example.com', 'Carol');
  dave = await seedUser(db, 'dave@example.com', 'Dave');

  deps = {
    store: createPostgresStore({ query: (sql: string, params?: unknown[]) => db.query(sql, params) }),
    verifyToken: verifier,
    storage: {
      signDownload: async (input: Record<string, unknown>) => {
        signedUrls.push(input);
        return {
          url: `https://storage.test/object/sign/${input.bucket}/${input.objectKey}?token=abc`,
          expiresAt: new Date(Date.now() + 300_000).toISOString(),
          ttlSeconds: 300,
        };
      },
    },
    repository: {},
  };
});

afterAll(async () => {
  await db.close();
});

async function registerAndCreateWorkspace(user: SeededUser, name: string) {
  const response = await callRoute(route(workspacesRoute), {
    method: 'POST',
    token: tokenFor(user),
    body: { name },
  });
  expect(response.statusCode).toBe(201);
  return response.json() as { id: string; role: string; credit_balance: number };
}

describe('registration and workspace creation', () => {
  it('creates a profile on registration and exposes it through the session endpoint', async () => {
    const response = await callRoute(route(sessionRoute), { token: tokenFor(alice) });
    expect(response.statusCode).toBe(200);
    const body = response.json();
    expect(body.user).toMatchObject({ id: alice.id, email: 'alice@example.com', status: 'active' });
    expect(body.workspaces).toEqual([]);
  });

  it('lets each user create a workspace they own, with an explicit credit grant', async () => {
    const workspaceA = await registerAndCreateWorkspace(alice, 'Alice Studio');
    const workspaceB = await registerAndCreateWorkspace(bob, 'Bob Studio');

    expect(workspaceA.role).toBe('owner');
    expect(workspaceA.credit_balance).toBe(15);
    expect(workspaceA.id).not.toBe(workspaceB.id);
  });

  it('lists only the workspaces the caller belongs to', async () => {
    const asAlice = await callRoute(route(workspacesRoute), { token: tokenFor(alice) });
    const asBob = await callRoute(route(workspacesRoute), { token: tokenFor(bob) });
    expect(asAlice.json().map((ws: { name: string }) => ws.name)).toEqual(['Alice Studio']);
    expect(asBob.json().map((ws: { name: string }) => ws.name)).toEqual(['Bob Studio']);
  });
});

describe('projects are scoped by workspace, not by whoever asks', () => {
  let workspaceA: { id: string };
  let workspaceB: { id: string };
  let projectA: { id: number };
  let projectB: { id: number };

  beforeAll(async () => {
    const listA = await callRoute(route(workspacesRoute), { token: tokenFor(alice) });
    const listB = await callRoute(route(workspacesRoute), { token: tokenFor(bob) });
    workspaceA = listA.json()[0];
    workspaceB = listB.json()[0];

    const created = await callRoute(route(workspaceProjectsRoute), {
      method: 'POST',
      token: tokenFor(alice),
      body: { workspace_id: workspaceA.id, title: 'Launch video', target_language: 'hi' },
    });
    expect(created.statusCode).toBe(201);
    projectA = created.json();

    const createdB = await callRoute(route(workspaceProjectsRoute), {
      method: 'POST',
      token: tokenFor(bob),
      body: { workspace_id: workspaceB.id, title: 'Bob private', target_language: 'ta' },
    });
    projectB = createdB.json();

    // A subtitle row belongs to A's project; the API must never serve it to B.
    await db.query(
      `insert into subtitles (project_id, sequence, start_ms, end_ms, language, source_text, translated_text)
       values ($1, 1, 0, 2000, 'hi', 'hello', 'नमस्ते')`,
      [projectA.id],
    );
  });

  it('returns a project’s own workspace and consent state', async () => {
    expect(projectA).toMatchObject({ title: 'Launch video', status: 'queued', workspace_id: workspaceA.id });
  });

  it('hides another tenant’s project list, project and subtitles behind a 404', async () => {
    const list = await callRoute(route(workspaceProjectsRoute), {
      token: tokenFor(bob),
      query: { workspace_id: workspaceA.id },
    });
    expect(list.statusCode).toBe(404);

    const project = await callRoute(route(workspaceProjectRoute), { token: tokenFor(bob), query: { id: String(projectA.id) } });
    expect(project.statusCode).toBe(404);
    expect(project.json().error.code).toBe('NOT_FOUND');

    const subtitles = await callRoute(route(workspaceSubtitlesRoute), { token: tokenFor(bob), query: { id: String(projectA.id) } });
    expect(subtitles.statusCode).toBe(404);

    const ownList = await callRoute(route(workspaceProjectsRoute), {
      token: tokenFor(alice),
      query: { workspace_id: workspaceA.id },
    });
    expect(ownList.json().map((p: { id: number }) => p.id)).toEqual([projectA.id]);

    const bobList = await callRoute(route(workspaceProjectsRoute), {
      token: tokenFor(bob),
      query: { workspace_id: workspaceB.id },
    });
    expect(bobList.json().map((p: { id: number }) => p.id)).toEqual([projectB.id]);
  });

  it('refuses to create a project in a workspace the caller is not a member of', async () => {
    const response = await callRoute(route(workspaceProjectsRoute), {
      method: 'POST',
      token: tokenFor(bob),
      body: { workspace_id: workspaceA.id, title: 'Injected', target_language: 'hi' },
    });
    expect(response.statusCode).toBe(404);
  });

  it('cannot be talked into accepting another owner id in the body', async () => {
    const response = await callRoute(route(workspaceProjectsRoute), {
      method: 'POST',
      token: tokenFor(bob),
      body: { workspace_id: workspaceB.id, title: 'Mine', target_language: 'hi', created_by: alice.id, workspace: workspaceA.id },
    });
    // Unknown keys are rejected outright rather than ignored (SEC-006).
    expect(response.statusCode).toBe(422);
    expect(response.json().error.details.fields).toEqual(
      expect.arrayContaining([{ field: '(body)', message: expect.stringMatching(/unrecognized|Unrecognized/) }]),
    );
  });

  describe('role matrix', () => {
    beforeAll(async () => {
      await db.query('insert into workspace_members (workspace_id, profile_id, role) values ($1, $2, $3::workspace_role), ($1, $4, $5::workspace_role)', [
        workspaceA.id,
        carol.id,
        'viewer',
        dave.id,
        'admin',
      ]);
    });

    it('lets a viewer read but not write', async () => {
      const list = await callRoute(route(workspaceProjectsRoute), { token: tokenFor(carol), query: { workspace_id: workspaceA.id } });
      expect(list.statusCode).toBe(200);

      const create = await callRoute(route(workspaceProjectsRoute), {
        method: 'POST',
        token: tokenFor(carol),
        body: { workspace_id: workspaceA.id, title: 'Viewer edit', target_language: 'hi' },
      });
      expect(create.statusCode).toBe(403);
      expect(create.json().error.code).toBe('FORBIDDEN');
    });

    it('lets an administrator rename the workspace but not remove the owner', async () => {
      const rename = await callRoute(route(workspaceRoute), {
        method: 'PATCH',
        token: tokenFor(dave),
        body: { workspace_id: workspaceA.id, name: 'Alice Studio (renamed)' },
      });
      expect(rename.statusCode).toBe(200);
      expect(rename.json().name).toBe('Alice Studio (renamed)');

      const removeOwner = await callRoute(route(membersRoute), {
        method: 'DELETE',
        token: tokenFor(dave),
        body: { workspace_id: workspaceA.id, profile_id: alice.id },
      });
      // Removing the owner is refused by the trigger *and* by the function: ownership is transferred
      // deliberately or not at all.
      expect(removeOwner.statusCode).toBe(403);
      expect(removeOwner.json().error.code).toBe('FORBIDDEN');
    });

    it('shows the audit trail to administrators only', async () => {
      const asAdmin = await callRoute(route(auditRoute), { token: tokenFor(dave), query: { workspace_id: workspaceA.id } });
      expect(asAdmin.statusCode).toBe(200);
      const actions = asAdmin.json().map((entry: { action: string }) => entry.action);
      expect(actions).toEqual(expect.arrayContaining(['workspace.created', 'project.created', 'workspace.renamed']));

      const asViewer = await callRoute(route(auditRoute), { token: tokenFor(carol), query: { workspace_id: workspaceA.id } });
      expect(asViewer.statusCode).toBe(403);
    });

    it('does not let a member of another workspace read the audit trail', async () => {
      const response = await callRoute(route(auditRoute), { token: tokenFor(bob), query: { workspace_id: workspaceA.id } });
      expect(response.statusCode).toBe(404);
    });
  });

  describe('private media and expiring links', () => {
    let assetId: string;

    it('registers an upload for the caller’s workspace', async () => {
      const response = await callRoute(route(mediaRoute), {
        method: 'POST',
        token: tokenFor(alice),
        body: {
          workspace_id: workspaceA.id,
          project_id: projectA.id,
          kind: 'source',
          object_key: `${workspaceA.id}/${projectA.id}/source/source.wav`,
          mime_type: 'audio/wav',
          bytes: 1024,
        },
      });
      expect(response.statusCode).toBe(201);
      assetId = response.json().id;
      expect(response.json().bucket).toBe('media');
    });

    it('rejects an object key that is namespaced to someone else', async () => {
      const response = await callRoute(route(mediaRoute), {
        method: 'POST',
        token: tokenFor(bob),
        body: {
          workspace_id: workspaceB.id,
          kind: 'source',
          object_key: `${workspaceA.id}/1/source/stolen.wav`,
        },
      });
      expect(response.statusCode).toBe(422);
      expect(response.json().error.message).toMatch(/workspace_id/);
    });

    it('issues a short-lived signed URL to a member', async () => {
      signedUrls.length = 0;
      const response = await callRoute(route(signedUrlRoute), {
        method: 'POST',
        token: tokenFor(carol),
        body: { asset_id: assetId },
      });
      expect(response.statusCode).toBe(200);
      const body = response.json();
      expect(body.ttl_seconds).toBe(300);
      expect(body.bucket).toBe('media');
      expect(body.url).toContain('token=');
      expect(signedUrls[0]).toMatchObject({ bucket: 'media', objectKey: `${workspaceA.id}/${projectA.id}/source/source.wav` });
      expect(response.getHeader('cache-control')).toBe('no-store');
    });

    it('refuses to sign a foreign asset and caps the TTL', async () => {
      const foreign = await callRoute(route(signedUrlRoute), {
        method: 'POST',
        token: tokenFor(bob),
        body: { asset_id: assetId },
      });
      expect(foreign.statusCode).toBe(404);

      const clamped = await callRoute(route(signedUrlRoute), {
        method: 'POST',
        token: tokenFor(alice),
        body: { asset_id: assetId, ttl_seconds: 3600 },
      });
      // The schema rejects an out-of-range TTL rather than silently extending the link.
      expect(clamped.statusCode).toBe(422);
    });

    it('does not list another tenant’s media', async () => {
      const response = await callRoute(route(mediaRoute), { token: tokenFor(bob), query: { workspace_id: workspaceA.id } });
      expect(response.statusCode).toBe(404);
    });
  });

  describe('invitations', () => {
    let inviteToken: string;

    it('creates an invitation with a one-time token', async () => {
      const response = await callRoute(route(invitesRoute), {
        method: 'POST',
        token: tokenFor(alice),
        body: { workspace_id: workspaceA.id, email: 'erin@example.com', role: 'editor' },
      });
      expect(response.statusCode).toBe(201);
      inviteToken = response.json().token;
      expect(inviteToken.length).toBeGreaterThanOrEqual(32);

      // The stored hash is not the token, and the token is not in the list response.
      const stored = await db.query<{ token_hash: string }>('select token_hash from workspace_invites where email = $1', [
        'erin@example.com',
      ]);
      expect(stored.rows[0].token_hash).not.toBe(inviteToken);
      expect(stored.rows[0].token_hash).toMatch(/^[a-f0-9]{64}$/);

      const list = await callRoute(route(invitesRoute), { token: tokenFor(alice), query: { workspace_id: workspaceA.id } });
      expect(JSON.stringify(list.json())).not.toContain(inviteToken);
    });

    it('refuses to accept an invitation intended for someone else', async () => {
      const response = await callRoute(route(inviteAcceptRoute), {
        method: 'POST',
        token: tokenFor(bob),
        body: { token: inviteToken },
      });
      expect(response.statusCode).toBe(403);
    });

    it('accepts for the invited address and grants the invited role', async () => {
      const erin = await seedUser(db, 'erin@example.com', 'Erin');
      const response = await callRoute(route(inviteAcceptRoute), {
        method: 'POST',
        token: tokenFor(erin),
        body: { token: inviteToken },
      });
      expect(response.statusCode).toBe(200);
      expect(response.json().workspace_id).toBe(workspaceA.id);

      const membership = await db.query<{ role: string }>(
        'select role from workspace_members where workspace_id = $1 and profile_id = $2',
        [workspaceA.id, erin.id],
      );
      expect(membership.rows[0].role).toBe('editor');

      // Single use.
      const replay = await callRoute(route(inviteAcceptRoute), {
        method: 'POST',
        token: tokenFor(erin),
        body: { token: inviteToken },
      });
      expect(replay.statusCode).toBe(409);
    });

    it('does not let a viewer issue invitations', async () => {
      const response = await callRoute(route(invitesRoute), {
        method: 'POST',
        token: tokenFor(carol),
        body: { workspace_id: workspaceA.id, email: 'frank@example.com', role: 'viewer' },
      });
      expect(response.statusCode).toBe(403);
    });
  });

  describe('sessions', () => {
    it('rejects a request without a token', async () => {
      const response = await callRoute(route(workspacesRoute), {});
      expect(response.statusCode).toBe(401);
      expect(response.json().error.code).toBe('UNAUTHORIZED');
    });

    it('rejects an expired session with TOKEN_EXPIRED', async () => {
      const response = await callRoute(route(workspacesRoute), { token: tokenFor(alice, { expiresInSeconds: -120 }) });
      expect(response.statusCode).toBe(401);
      expect(response.json().error.code).toBe('TOKEN_EXPIRED');
    });

    it('rejects a forged signature', async () => {
      const response = await callRoute(route(workspacesRoute), { token: tokenFor(alice, { secret: 'forged' }) });
      expect(response.statusCode).toBe(401);
      expect(response.json().error.code).toBe('UNAUTHORIZED');
    });

    it('rejects a service-role token used as a session', async () => {
      const response = await callRoute(route(workspacesRoute), { token: tokenFor(alice, { role: 'service_role' }) });
      expect(response.statusCode).toBe(401);
    });

    it('rate-limits a burst and advertises the window', async () => {
      // Its own bucket: without a name the kernel keys the window on the request path, so this burst
      // shared a counter with every earlier `/api/workspaces` call in this file and started already
      // exhausted — the assertion below then failed on the run order rather than on the limiter. The
      // counter row is cleared first for the same reason (CI ran it green and red on the same commit).
      const limit = { name: 'tenancy-burst', limit: 2, windowSeconds: 60, scope: 'user' };
      await db.query('delete from rate_limit_counters where bucket = $1', [`${limit.name}:user:${dave.id}`]);

      const limited = route(workspacesRoute, { rateLimit: limit });
      const statuses = [];
      const responses = [];
      for (let i = 0; i < 3; i += 1) {
        const response = await callRoute(limited, { token: tokenFor(dave) });
        statuses.push(response.statusCode);
        responses.push(response);
      }

      expect(statuses).toEqual([200, 200, 429]);
      expect(responses[0].getHeader('x-ratelimit-limit')).toBe('2');
      expect(responses[0].getHeader('x-ratelimit-remaining')).toBe('1');
      expect(responses[1].getHeader('x-ratelimit-remaining')).toBe('0');
      expect(new Date(String(responses[0].getHeader('x-ratelimit-reset'))).getTime()).toBeGreaterThan(Date.now());
    });

    it('sets CORS headers only for allow-listed origins', async () => {
      const allowed = await callRoute(route(workspacesRoute), { token: tokenFor(alice), origin: 'https://app.example.com' });
      expect(allowed.getHeader('access-control-allow-origin')).toBe('https://app.example.com');

      const denied = await callRoute(route(workspacesRoute), { token: tokenFor(alice), origin: 'https://evil.example.com' });
      expect(denied.getHeader('access-control-allow-origin')).toBeUndefined();
    });
  });

  describe('account deletion', () => {
    it('marks the account, revokes access and reports what was removed', async () => {
      const doomed = await seedUser(db, 'doomed@example.com', 'Doomed');
      const created = await callRoute(route(workspacesRoute), { method: 'POST', token: tokenFor(doomed), body: { name: 'Doomed Studio' } });
      expect(created.statusCode).toBe(201);

      const deletion = await callRoute(route(accountRoute), { method: 'DELETE', token: tokenFor(doomed) });
      expect(deletion.statusCode).toBe(200);
      expect(deletion.json().deletion).toMatchObject({ workspaces_deleted: 1, retention_days: 30 });

      // The token is still cryptographically valid, but the account is no longer usable.
      const after = await callRoute(route(workspacesRoute), { token: tokenFor(doomed) });
      expect(after.statusCode).toBe(403);

      const profile = await db.query<{ status: string }>('select status from profiles where id = $1', [doomed.id]);
      expect(profile.rows[0].status).toBe('deletion_requested');
    });
  });
});
