import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import {
  addMember,
  asAnon,
  asServer,
  asUser,
  createTestDatabase,
  seedUser,
  seedWorkspace,
  type SeededUser,
  type TestDatabase,
} from '../support/database';

/**
 * Tenant isolation, executed as real database roles.
 *
 * `asUser()` switches to the `authenticated` role and sets the JWT claim, which is exactly what
 * PostgREST does for a signed-in request. These tests therefore prove the *policies*, not just the
 * API's own filtering: even a query that forgot its `where workspace_id = …` cannot cross tenants.
 */

let db: TestDatabase;
let alice: SeededUser; // owner of workspace A
let bob: SeededUser; // owner of workspace B
let carol: SeededUser; // viewer in workspace A
let dave: SeededUser; // editor in workspace A

let workspaceA: { id: string };
let workspaceB: { id: string };
let projectA: string;
let projectB: string;

async function rowsAs<T = Record<string, unknown>>(user: SeededUser, sql: string, params: unknown[] = []) {
  await asUser(db, user.id);
  try {
    return (await db.query<T>(sql, params)).rows;
  } finally {
    await asServer(db);
  }
}

beforeAll(async () => {
  db = await createTestDatabase();
  alice = await seedUser(db, 'alice@example.com', 'Alice');
  bob = await seedUser(db, 'bob@example.com', 'Bob');
  carol = await seedUser(db, 'carol@example.com', 'Carol');
  dave = await seedUser(db, 'dave@example.com', 'Dave');

  workspaceA = await seedWorkspace(db, alice.id, 'Alice workspace');
  workspaceB = await seedWorkspace(db, bob.id, 'Bob workspace');

  await addMember(db, workspaceA.id, carol.id, 'viewer');
  await addMember(db, workspaceA.id, dave.id, 'editor');

  const a = await db.query<{ id: string }>(
    `insert into projects (workspace_id, created_by, title, target_language)
     values ($1, $2, 'A: launch video', 'hi') returning id`,
    [workspaceA.id, alice.id],
  );
  const b = await db.query<{ id: string }>(
    `insert into projects (workspace_id, created_by, title, target_language)
     values ($1, $2, 'B: private video', 'ta') returning id`,
    [workspaceB.id, bob.id],
  );
  projectA = a.rows[0].id;
  projectB = b.rows[0].id;

  await db.query(
    `insert into subtitles (project_id, sequence, start_ms, end_ms, language, source_text, translated_text)
     values ($1, 1, 0, 2000, 'hi', 'hello', 'नमस्ते'), ($2, 1, 0, 2000, 'ta', 'hello', 'வணக்கம்')`,
    [projectA, projectB],
  );

  await db.query(
    `insert into media_assets (workspace_id, project_id, kind, object_key)
     values ($1, $2, 'source', $3), ($4, $5, 'source', $6)`,
    [workspaceA.id, projectA, `${workspaceA.id}/1/source/a.wav`, workspaceB.id, projectB, `${workspaceB.id}/1/source/b.wav`],
  );

  await db.query(
    `insert into exports (workspace_id, project_id, kind, object_key)
     values ($1, $2, 'video', $3), ($4, $5, 'video', $6)`,
    [workspaceA.id, projectA, `${workspaceA.id}/1/video/out.mp4`, workspaceB.id, projectB, `${workspaceB.id}/1/video/out.mp4`],
  );

  // Objects as they would exist in the private buckets.
  await db.query(
    `insert into storage.objects (bucket_id, name, owner) values
       ('media', $1, $2), ('media', $3, $4), ('artefacts', $5, $6), ('artefacts', $7, $8)`,
    [
      `${workspaceA.id}/1/source/a.wav`,
      alice.id,
      `${workspaceB.id}/1/source/b.wav`,
      bob.id,
      `${workspaceA.id}/1/srt/out.vtt`,
      alice.id,
      `${workspaceB.id}/1/srt/out.vtt`,
      bob.id,
    ],
  );

  await db.query(
    `insert into audit_logs (workspace_id, actor_id, action) values ($1, $2, 'project.created'), ($3, $4, 'project.created')`,
    [workspaceA.id, alice.id, workspaceB.id, bob.id],
  );
});

afterAll(async () => {
  await db.close();
});

describe('projects', () => {
  it('returns only the caller’s workspace projects', async () => {
    expect(await rowsAs(alice, 'select id from projects order by id')).toEqual([{ id: Number(projectA) }]);
    expect(await rowsAs(bob, 'select id from projects order by id')).toEqual([{ id: Number(projectB) }]);
  });

  it('hides a project from a member of another workspace even with an explicit id', async () => {
    const rows = await rowsAs(bob, 'select id from projects where id = $1', [projectA]);
    expect(rows).toEqual([]);
  });

  it('lets a viewer read but not create', async () => {
    expect(await rowsAs(carol, 'select id from projects order by id')).toEqual([{ id: Number(projectA) }]);

    await asUser(db, carol.id);
    await expect(
      db.query(`insert into projects (workspace_id, title, target_language) values ($1, 'sneaky', 'hi')`, [workspaceA.id]),
    ).rejects.toThrow(/row-level security/);
    await asServer(db);
  });

  it('lets an editor create inside the workspace', async () => {
    await asUser(db, dave.id);
    const created = await db.query<{ id: string }>(
      `insert into projects (workspace_id, created_by, title, target_language)
       values ($1, $2, 'D: editor project', 'hi') returning id`,
      [workspaceA.id, dave.id],
    );
    await asServer(db);
    expect(created.rows).toHaveLength(1);
    await db.query('delete from projects where id = $1', [created.rows[0].id]);
  });

  it('denies an anonymous session at the table level', async () => {
    await asAnon(db);
    await expect(db.query('select id from projects')).rejects.toThrow(/permission denied/);
    await asServer(db);
  });
});

describe('artefacts and files', () => {
  it('scopes subtitles to the owning project', async () => {
    const a = await rowsAs(alice, 'select project_id, translated_text from subtitles');
    const b = await rowsAs(bob, 'select project_id, translated_text from subtitles');
    expect(a).toEqual([{ project_id: Number(projectA), translated_text: 'नमस्ते' }]);
    expect(b).toEqual([{ project_id: Number(projectB), translated_text: 'வணக்கம்' }]);
  });

  it('scopes media assets and exports to the workspace', async () => {
    const mediaA = await rowsAs(alice, 'select object_key from media_assets');
    const mediaB = await rowsAs(bob, 'select object_key from media_assets');
    expect(mediaA).toEqual([{ object_key: `${workspaceA.id}/1/source/a.wav` }]);
    expect(mediaB).toEqual([{ object_key: `${workspaceB.id}/1/source/b.wav` }]);

    const exportsA = await rowsAs(alice, 'select object_key from exports');
    expect(exportsA).toHaveLength(1);
    expect(exportsA[0].object_key).toContain(workspaceA.id);
  });

  it('prevents an authenticated editor from rewriting exports or their artefact bytes', async () => {
    await asUser(db, dave.id);
    try {
      await expect(db.query("update exports set status='verified' where project_id=$1", [projectA])).rejects.toThrow(/permission denied/);
      await expect(db.query("insert into storage.objects(bucket_id,name) values ('artefacts',$1)", [
        `${workspaceA.id}/${projectA}/exports/forged.mp4`,
      ])).rejects.toThrow(/row-level security/);
      expect((await db.query("update storage.objects set name=$1 where bucket_id='artefacts' returning id", [
        `${workspaceA.id}/${projectA}/exports/forged.mp4`,
      ])).rows).toHaveLength(0);
    } finally {
      await asServer(db);
    }
  });

  it('does not let a member of workspace A see workspace B’s storage objects', async () => {
    const asAlice = await rowsAs<{ name: string }>(alice, 'select name from storage.objects order by name');
    expect(asAlice.map((row) => row.name)).toEqual([
      `${workspaceA.id}/1/source/a.wav`,
      `${workspaceA.id}/1/srt/out.vtt`,
    ]);

    const asBob = await rowsAs<{ name: string }>(bob, 'select name from storage.objects order by name');
    expect(asBob.map((row) => row.name)).toEqual([
      `${workspaceB.id}/1/source/b.wav`,
      `${workspaceB.id}/1/srt/out.vtt`,
    ]);
  });

  it('refuses to upload into another workspace’s prefix', async () => {
    await asUser(db, alice.id);
    await expect(
      db.query(`insert into storage.objects (bucket_id, name) values ('media', $1)`, [`${workspaceB.id}/1/source/evil.wav`]),
    ).rejects.toThrow(/row-level security/);
    await asServer(db);
  });

  it('refuses to read a storage object whose key is not namespaced by a workspace', async () => {
    await db.query(`insert into storage.objects (bucket_id, name) values ('media', 'public/leak.wav')`);
    const rows = await rowsAs(alice, `select name from storage.objects where name = 'public/leak.wav'`);
    expect(rows).toEqual([]);
  });

  it('gives an anonymous role no rows in the storage tables', async () => {
    await asAnon(db);
    await expect(db.query('select name from storage.objects')).rejects.toThrow(/permission denied/);
    // No grant *and* no policy: an anonymous role cannot even list buckets.
    await expect(db.query('select id from storage.buckets')).rejects.toThrow(/permission denied/);
    await asServer(db);
  });
});

describe('workspace administration', () => {
  it('hides other workspaces and other members', async () => {
    const workspaces = await rowsAs<{ id: string }>(alice, 'select id from workspaces');
    expect(workspaces).toEqual([{ id: workspaceA.id }]);

    const members = await rowsAs<{ profile_id: string }>(carol, 'select profile_id from workspace_members');
    // Carol sees the members of the workspace she belongs to, and nothing from workspace B.
    expect(members).toHaveLength(3);
  });

  it('does not show invite hashes to a viewer', async () => {
    await db.query(
      `insert into workspace_invites (workspace_id, email, role, token_hash, expires_at, created_by)
       values ($1, 'erin@example.com', 'viewer', $2, now() + interval '1 hour', $3)`,
      [workspaceA.id, 'f'.repeat(64), alice.id],
    );
    expect(await rowsAs(carol, 'select id from workspace_invites')).toEqual([]);
    expect(await rowsAs(alice, 'select id from workspace_invites')).toHaveLength(1);
  });

  it('keeps audit logs inside their workspace', async () => {
    const aliceLogs = await rowsAs<{ workspace_id: string }>(alice, 'select workspace_id from audit_logs');
    const bobLogs = await rowsAs<{ workspace_id: string }>(bob, 'select workspace_id from audit_logs');
    expect(new Set(aliceLogs.map((row) => row.workspace_id))).toEqual(new Set([workspaceA.id]));
    expect(new Set(bobLogs.map((row) => row.workspace_id))).toEqual(new Set([workspaceB.id]));
  });

  it('shows a user only their own profile', async () => {
    const profiles = await rowsAs<{ email: string }>(alice, 'select email from profiles');
    expect(profiles).toEqual([{ email: 'alice@example.com' }]);
  });

  it('exposes no engine table to a client role', async () => {
    await asUser(db, alice.id);
    await expect(db.query('select id from dubbing_jobs')).rejects.toThrow(/permission denied/);
    await expect(db.query('select * from job_attempts')).rejects.toThrow(/permission denied/);
    await expect(db.query('select * from processed_webhooks')).rejects.toThrow(/permission denied/);
    await expect(db.query('select * from rate_limit_counters')).rejects.toThrow(/permission denied/);
    await asServer(db);
  });

  it('shows billing data to admins only', async () => {
    expect(await rowsAs(carol, 'select kind from usage_events')).toEqual([]);
    const ledger = await rowsAs<{ reason: string }>(alice, 'select reason from credit_ledger');
    expect(ledger).toEqual([{ reason: 'signup_grant' }]);
  });
});
