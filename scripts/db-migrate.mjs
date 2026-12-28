#!/usr/bin/env node
/**
 * Migration runner (Phase 02).
 *
 * Applies `db/migrations/*.sql` in filename order, exactly once, inside a transaction per file, and
 * records a sha256 checksum in `schema_migrations`. A changed file that was already applied is a
 * hard error: the schema on a deployed database must match the repository, not "something similar".
 *
 * Two targets, one code path:
 *   --target=pglite   (default) embedded Postgres for CI and local work; no Docker required
 *   --target=postgres           a real server via DATABASE_URL (Supabase or self-hosted)
 *
 * Exit codes: 0 success, 1 failure, 2 drift detected.
 */

import { createHash } from 'node:crypto';
import { readdir, readFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const migrationsDir = path.resolve(here, '..', 'db', 'migrations');

export const MIGRATION_TABLE = `
create table if not exists schema_migrations (
    filename   text primary key,
    checksum   text not null,
    applied_at timestamptz not null default now()
);
`;

export async function listMigrations(dir = migrationsDir) {
  const entries = await readdir(dir);
  const files = entries.filter((name) => /^\d{4}_[a-z0-9_]+\.sql$/.test(name)).sort();
  const duplicateVersions = files
    .map((name) => name.slice(0, 4))
    .filter((version, index, all) => all.indexOf(version) !== index);
  if (duplicateVersions.length > 0) {
    throw new Error(`duplicate migration version(s): ${[...new Set(duplicateVersions)].join(', ')}`);
  }
  return Promise.all(
    files.map(async (filename) => {
      const sql = await readFile(path.join(dir, filename), 'utf8');
      return { filename, sql, checksum: createHash('sha256').update(sql).digest('hex') };
    }),
  );
}

/**
 * @param {{ query: (sql: string, params?: unknown[]) => Promise<{rows: any[]}> }} db
 * @param {{ allowDrift?: boolean, log?: (line: string) => void }} [options]
 */
export async function migrate(db, { allowDrift = false, log = () => {} } = {}) {
  await db.query(MIGRATION_TABLE);

  const { rows } = await db.query('select filename, checksum from schema_migrations');
  const applied = new Map(rows.map((row) => [row.filename, row.checksum]));
  const migrations = await listMigrations();

  const drift = migrations.filter((m) => applied.has(m.filename) && applied.get(m.filename) !== m.checksum);
  if (drift.length > 0 && !allowDrift) {
    throw Object.assign(new Error(`migration checksum drift: ${drift.map((m) => m.filename).join(', ')}`), {
      code: 'MIGRATION_DRIFT',
    });
  }

  const pending = migrations.filter((m) => !applied.has(m.filename) || allowDrift);
  for (const migration of pending) {
    await db.query('begin');
    try {
      // `exec` uses the simple query protocol, which is what multi-statement DDL needs; a real
      // driver has no such thing, so fall back to `query` (node-postgres accepts one file per call
      // through its simple protocol when no parameters are passed).
      if (typeof db.exec === 'function') await db.exec(migration.sql);
      else await db.query(migration.sql);
      await db.query(
        `insert into schema_migrations (filename, checksum) values ($1, $2)
         on conflict (filename) do update set checksum = excluded.checksum, applied_at = now()`,
        [migration.filename, migration.checksum],
      );
      await db.query('commit');
      log(`applied ${migration.filename}`);
    } catch (error) {
      await db.query('rollback');
      throw Object.assign(new Error(`migration ${migration.filename} failed: ${error.message}`), {
        code: 'MIGRATION_FAILED',
        cause: error,
      });
    }
  }

  return { applied: pending.map((m) => m.filename), total: migrations.length };
}

async function main() {
  const args = new Map(
    process.argv.slice(2).map((arg) => {
      const [key, value = 'true'] = arg.replace(/^--/, '').split('=');
      return [key, value];
    }),
  );
  const target = args.get('target') ?? (process.env.DATABASE_URL ? 'postgres' : 'pglite');
  const allowDrift = args.get('allow-drift') === 'true';
  const log = (line) => process.stdout.write(`${line}\n`);

  let db;
  let close = async () => {};

  if (target === 'postgres') {
    if (!process.env.DATABASE_URL) {
      log('DATABASE_URL is required for --target=postgres');
      process.exit(1);
    }
    // `pg` is CommonJS: its named exports are not on the module namespace, so `{ Pool }` is undefined and
    // every `--target=postgres` run died with "Pool is not a constructor" before touching a database. The
    // backup and restore scripts already import it this way; this one did not, which is why the Postgres
    // path went unexercised until Phase 17 ran it against a real server.
    const { default: pg } = await import('pg');
    const { Pool } = pg;
    const pool = new Pool({
      connectionString: process.env.DATABASE_URL,
      ssl: process.env.DATABASE_SSL === 'false' ? false : { rejectUnauthorized: true },
      max: 1,
    });
    db = { query: (sql, params) => pool.query(sql, params) };
    close = () => pool.end();
  } else {
    const { PGlite } = await import('@electric-sql/pglite');
    const pg = new PGlite(args.get('data-dir'));
    db = {
      query: (sql, params) => pg.query(sql, params),
      exec: (sql) => pg.exec(sql),
    };
    close = () => pg.close();
  }

  try {
    const result = await migrate(db, { allowDrift, log });
    log(`schema is at ${result.total} migrations (${result.applied.length} applied this run)`);
    const health = await db.query('select * from schema_health');
    log(`schema_health: ${JSON.stringify(health.rows[0])}`);
  } finally {
    await close();
  }
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main().catch((error) => {
    process.stderr.write(`${error.message}\n`);
    process.exit(error.code === 'MIGRATION_DRIFT' ? 2 : 1);
  });
}
