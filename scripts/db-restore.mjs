#!/usr/bin/env node
/**
 * Restore a logical backup produced by `scripts/db-backup.mjs` (Phase 12).
 *
 *   node scripts/db-restore.mjs --in backups/2026-12-26.json --target=pglite --verify
 *   node scripts/db-restore.mjs --in backup.json --target=postgres --yes-really
 *
 * Safety properties, because a restore is the one command that can destroy production:
 *
 *   1. **The manifest is checked first.** If the sha256 of the payload does not match, the restore refuses
 *      to run. A truncated dump restored quietly is worse than no restore.
 *   2. **Rows are inserted, never upserted.** A restore lands in an empty schema; if a row already exists
 *      the restore fails loudly instead of overwriting newer data with older.
 *   3. **`--target=postgres` requires `--yes-really`.** Writing to DATABASE_URL is an explicit act.
 *   4. **`--verify` re-reads every table and compares row counts with the manifest**, so "it restored" is
 *      a measured claim, not an exit code.
 *
 * Not covered: WAL replay, roles/policies (the migrations own those — run `--migrate` first), and Supabase
 * Storage objects (`docs/OPERATIONS.md#restore` covers those).
 */
import { PGlite } from '@electric-sql/pglite';
import { migrate } from './db-migrate.mjs';
import { readBackup, restoreBackup, verifyRestore } from './db-backup-lib.mjs';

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
    return { query: (sql, params) => pg.query(sql, params), close: () => pg.close() };
  }
  if (!args.includes('--yes-really')) {
    process.stderr.write('[restore] refusing to write to DATABASE_URL without --yes-really\n');
    process.exit(2);
  }
  const dsn = process.env.DATABASE_URL;
  if (!dsn) {
    process.stderr.write('[restore] DATABASE_URL is required for --target=postgres\n');
    process.exit(2);
  }
  const { default: pg } = await import('pg');
  const client = new pg.Client({ connectionString: dsn });
  await client.connect();
  return { query: (sql, params) => client.query(sql, params), close: () => client.end() };
}

async function main() {
  const input = flag('in', null);
  if (!input) {
    process.stderr.write('[restore] --in <backup.json> is required\n');
    process.exit(2);
  }

  let dump;
  try {
    ({ dump } = readBackup(input));
  } catch (error) {
    process.stderr.write(`[restore] ${error.message}. Refusing to restore.\n`);
    process.exit(3);
  }

  const database = await openDatabase(flag('target', 'pglite'));
  try {
    const restored = await restoreBackup(database, dump);
    if (args.includes('--verify')) {
      const mismatches = await verifyRestore(database, dump);
      if (mismatches.length) {
        process.stderr.write(`[restore] verification failed:\n  ${mismatches.join('\n  ')}\n`);
        process.exit(4);
      }
      process.stdout.write(`[restore] verified ${Object.keys(dump.tables).length} table(s) against the manifest\n`);
    }
    const total = Object.values(restored).reduce((sum, count) => sum + count, 0);
    process.stdout.write(`[restore] restored ${total} row(s) across ${Object.keys(dump.tables).length} table(s) from ${input}\n`);
  } finally {
    await database.close();
  }
}

main().catch((error) => {
  process.stderr.write(`[restore] failed: ${error.message}\n`);
  process.exit(1);
});
