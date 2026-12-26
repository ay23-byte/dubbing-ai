/**
 * Real-Postgres test harness.
 *
 * PGlite is PostgreSQL compiled to WebAssembly: the same SQL engine, in-process, no Docker. The
 * migrations in `db/migrations` are applied verbatim, so a test that passes here has exercised the
 * actual RLS policies, constraints and functions — not a hand-written stand-in for them.
 *
 * Two access modes, matching production:
 *   - `asUser()`  → `set role authenticated` + the JWT claim, exactly how Supabase executes a query
 *                   on behalf of a signed-in user (this is what proves tenant isolation);
 *   - `asServer()` → the owning role, as the API's service_role connection would run.
 */
import { PGlite } from '@electric-sql/pglite';
// The migration runner is plain ESM JavaScript, shared with `npm run db:migrate`.
import { migrate } from '../../scripts/db-migrate.mjs';

export interface QueryResult<T = Record<string, unknown>> {
  rows: T[];
}

export interface TestDatabase {
  query: <T = Record<string, unknown>>(sql: string, params?: unknown[]) => Promise<QueryResult<T>>;
  exec: (sql: string) => Promise<unknown>;
  close: () => Promise<void>;
}

/** Untyped view of the same handle, for the migration runner and PGlite generic mismatches. */
type RawDatabase = { query: (sql: string, params?: unknown[]) => Promise<{ rows: unknown[] }>; exec: (sql: string) => Promise<unknown> };

/** A fresh database with every migration applied. */
export async function createTestDatabase(): Promise<TestDatabase> {
  const pg = new PGlite();
  const db: TestDatabase = {
    query: ((sql: string, params?: unknown[]) => pg.query(sql, params)) as TestDatabase['query'],
    exec: (sql: string) => pg.exec(sql),
    close: () => pg.close(),
  };
  await migrate(db as unknown as RawDatabase);
  return db;
}

export async function asUser(db: TestDatabase, userId: string): Promise<void> {
  await db.exec('reset role');
  await db.exec('set role authenticated');
  // Trusted function: PGlite has no parameterised SET, and the value is a uuid from the fixture.
  await db.query("select set_config('request.jwt.claim.sub', $1, false)", [userId]);
}

export async function asAnon(db: TestDatabase): Promise<void> {
  await db.exec('reset role');
  await db.exec('set role anon');
  await db.query("select set_config('request.jwt.claim.sub', '', false)");
}

/** Back to the owning role: what the API does when it uses the service role for a trusted query. */
export async function asServer(db: TestDatabase): Promise<void> {
  await db.exec('reset role');
}

export interface SeededUser {
  id: string;
  email: string;
}

/**
 * Register a user the way Supabase does: a row in `auth.users`, from which the `profiles` trigger
 * creates the profile. If that trigger is broken, every test below fails — which is the point.
 */
export async function seedUser(db: TestDatabase, email: string, displayName = email.split('@')[0]): Promise<SeededUser> {
  const { rows } = await db.query<{ id: string }>(
    `insert into auth.users (email, raw_user_meta_data)
     values ($1::text, jsonb_build_object('full_name', $2::text))
     returning id`,
    [email, displayName],
  );
  return { id: rows[0].id, email };
}

export async function seedWorkspace(db: TestDatabase, ownerId: string, name = 'Test workspace') {
  const slug = `ws-${Math.random().toString(36).slice(2, 10)}`;
  const { rows } = await db.query<{ id: string }>('select * from app.create_workspace($1::uuid, $2::text, $3::text, $4::text)', [
    ownerId,
    name,
    slug,
    'req-test',
  ]);
  return rows[0];
}

/** Add a member directly (bypassing invites) so isolation tests can start from a known state. */
export async function addMember(db: TestDatabase, workspaceId: string, profileId: string, role: string) {
  await db.query('insert into workspace_members (workspace_id, profile_id, role) values ($1::uuid, $2::uuid, $3::workspace_role)', [
    workspaceId,
    profileId,
    role,
  ]);
}
