#!/usr/bin/env node
/**
 * Logical backup of the application schema (Phase 12).
 *
 *   node scripts/db-backup.mjs --out backups/2026-12-26.json                 # against DATABASE_URL
 *   node scripts/db-backup.mjs --target=pglite --out /tmp/backup.json        # migrations only (drills)
 *   node scripts/db-backup.mjs --out backup.json --tables projects,dubbing_jobs
 *
 * Why a logical dump and not `pg_dump`:
 *
 *   * the same code path works against PGlite (a laptop, the restore drill) and Postgres (production),
 *     and `pg_dump` only speaks to a server;
 *   * a JSON dump is reviewable and diffable, which is what makes a restore rehearsal something a team
 *     actually does rather than something it documents;
 *   * the manifest records per-table row counts and a sha256 of the payload, so a restore can *prove* it
 *     matched what was backed up.
 *
 * What it is not: a replacement for the managed provider's point-in-time recovery. Supabase (and every
 * managed Postgres) takes physical backups continuously; this dump is the second line — an off-provider
 * copy you can load somewhere else, and the artefact a restore drill exercises.
 *
 * The dump is written `0600` because it contains user data. It is not encrypted here: encrypt at rest in
 * the storage layer (S3 SSE, age/gpg in the pipeline) and keep the key out of the bucket.
 */
import { PGlite } from '@electric-sql/pglite';
import { migrate } from './db-migrate.mjs';
import { BACKUP_TABLES, createBackup, writeBackup } from './db-backup-lib.mjs';

const args = process.argv.slice(2);
const flag = (name, fallback = null) => {
  const withEquals = args.find((value) => value.startsWith(`--${name}=`));
  if (withEquals) return withEquals.slice(name.length + 3);
  const index = args.indexOf(`--${name}`);
  if (index >= 0 && args[index + 1] && !args[index + 1].startsWith('--')) return args[index + 1];
  return fallback;
};

async function openDatabase(target) {
  if (target === 'pglite') {
    const pg = new PGlite();
    await migrate(pg);
    return { query: (sql, params) => pg.query(sql, params), close: () => pg.close(), describe: 'pglite (in-memory)' };
  }
  const dsn = process.env.DATABASE_URL;
  if (!dsn) {
    process.stderr.write('[backup] DATABASE_URL is required for --target=postgres\n');
    process.exit(2);
  }
  const { default: pg } = await import('pg');
  const client = new pg.Client({ connectionString: dsn });
  await client.connect();
  return { query: (sql, params) => client.query(sql, params), close: () => client.end(), describe: 'postgres' };
}

async function main() {
  const target = flag('target', 'postgres');
  const out = flag('out', `backup-${new Date().toISOString().replace(/[:.]/g, '-')}.json`);
  const only = (flag('tables', '') || '').split(',').map((name) => name.trim()).filter(Boolean);

  const database = await openDatabase(target);
  try {
    const { dump, manifest, payload } = await createBackup(database, {
      tables: only.length ? only : BACKUP_TABLES,
      source: database.describe,
    });
    const written = writeBackup(out, { payload, manifest });
    process.stdout.write(
      `[backup] ${Object.keys(dump.tables).length} table(s), ${written.rows} row(s), ${manifest.bytes} bytes → ${out}\n` +
        `[backup] sha256 ${manifest.sha256}\n` +
        (manifest.skipped_missing_tables.length
          ? `[backup] not present in this database (skipped): ${manifest.skipped_missing_tables.join(', ')}\n`
          : ''),
    );
  } finally {
    await database.close();
  }
}

if (import.meta.url === `file://${process.argv[1]}`) {
  main().catch((error) => {
    process.stderr.write(`[backup] failed: ${error.message}\n`);
    process.exit(1);
  });
}
