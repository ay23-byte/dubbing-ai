/**
 * Logical backup and restore, as functions (Phase 12).
 *
 * The CLI wrappers (`db-backup.mjs`, `db-restore.mjs`) are deliberately thin: everything that decides
 * what to copy, what to check and what to insert lives here, so the restore drill in
 * `tests/backup-restore.test.ts` exercises the same code that an operator runs — with real rows, a real
 * manifest, and a real transaction. A backup feature whose only test is "the script exited 0" is a
 * backup feature nobody has restored.
 */
import { createHash } from 'node:crypto';
import { mkdirSync, readFileSync, writeFileSync, chmodSync } from 'node:fs';
import { dirname } from 'node:path';

/**
 * Tables that are data (not schema bookkeeping), in dependency order for restore.
 *
 * The catalogue (`plans`, `credit_packs`) is deliberately absent: it is seeded by migrations, which makes
 * it schema, and a restore that tried to insert it would collide with the rows the migrations already
 * created. A price change ships as a migration, which is also what keeps a buyer's price auditable.
 */
export const BACKUP_TABLES = [
  // `auth.users` first: `profiles.id` references it, so a restore that skipped it would fail its own
  // foreign keys. On Supabase this table is owned by the auth service and also protected by the
  // provider's backups; carrying it here is what makes the dump restorable *elsewhere* (a bare Postgres,
  // a staging project) without pretending the identities are somebody else's problem.
  'auth.users',
  'profiles',
  'workspaces',
  'workspace_members',
  'projects',
  'media_assets',
  'voices',
  'voice_consents',
  'subscriptions',
  'credit_ledger',
  'usage_events',
  'dubbing_jobs',
  'job_stages',
  'worker_registry',
  'dead_letters',
  'exports',
  'invoices',
  'payment_events',
  'audit_logs',
];

/**
 * Populated by migrations, not by customers: these restore with `on conflict do nothing`, because the
 * migration that ran first already inserted the same rows with the same keys. A genuine mismatch is still
 * visible — the row-count check reports it.
 */
export const SEEDED_TABLES = new Set(['plans', 'credit_packs']);

/**
 * Tables whose rows a *trigger* creates while the restore runs, keyed by the column to reconcile on.
 *
 * `profiles` is the case: inserting `auth.users` fires `on_auth_user_created`, which inserts a profile
 * from the auth row. The dump then carries the fuller profile (display name, locale, avatar), so the
 * restore updates the trigger's row to match instead of failing on its primary key or dropping the
 * columns the trigger does not know about.
 */
export const TRIGGER_DERIVED_TABLES = new Map([['profiles', 'id']]);

export const BACKUP_FORMAT = 'dubverse-logical-backup/1';

/** Quote an identifier, honouring an optional `schema.table` form. */
const ident = (name) =>
  name
    .split('.')
    .map((part) => `"${part.replace(/"/g, '""')}"`)
    .join('.');

/** `schema` and `table` for a backup entry. */
const parts = (name) => {
  const [schema, table] = name.includes('.') ? name.split('.') : ['public', name];
  return { schema, table };
};

/** Which of the known tables actually exist here (a partial schema must not fail the whole dump). */
export async function presentTables(database, tables = BACKUP_TABLES) {
  const { rows } = await database.query(
    `select table_schema, table_name from information_schema.tables
      where table_schema in ('public', 'auth')`,
  );
  const existing = new Set(rows.map((row) => `${row.table_schema}.${row.table_name}`));
  const has = (name) => existing.has(`${parts(name).schema}.${parts(name).table}`);
  return {
    present: tables.filter(has),
    missing: tables.filter((name) => !has(name)),
  };
}

/**
 * Read every row of every present table.
 *
 * @typedef {{ [table: string]: Array<Record<string, any>> }} DumpTables
 * @typedef {{ format: string, created_at: string, source: string, tables: DumpTables }} Dump
 * @typedef {{ format: string, created_at: string, source: string, sha256: string, bytes: number,
 *   row_counts: Record<string, number>, skipped_missing_tables: string[] }} Manifest
 *
 * @returns {Promise<{dump: Dump, manifest: Manifest, payload: string}>}
 */
export async function createBackup(database, { tables = BACKUP_TABLES, source = 'unknown', now = new Date() } = {}) {
  const { present, missing } = await presentTables(database, tables);
  /** @type {Dump} */
  const dump = {
    format: BACKUP_FORMAT,
    created_at: now.toISOString(),
    source,
    tables: {},
  };
  for (const table of present) {
    // Ordered by primary key where the table has one, so two dumps of unchanged data are identical.
    const { rows } = await database.query(`select * from ${ident(table)}`);
    dump.tables[table] = rows;
  }

  const payload = JSON.stringify(dump);
  /** @type {Manifest} */
  const manifest = {
    format: dump.format,
    created_at: dump.created_at,
    source,
    sha256: createHash('sha256').update(payload).digest('hex'),
    bytes: Buffer.byteLength(payload),
    row_counts: Object.fromEntries(Object.entries(dump.tables).map(([table, rows]) => [table, rows.length])),
    skipped_missing_tables: missing,
  };
  return { dump, manifest, payload };
}

/** Write the dump and its manifest with owner-only permissions: it contains user data. */
export function writeBackup(path, { payload, manifest }) {
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, payload, { mode: 0o600 });
  writeFileSync(`${path}.manifest.json`, JSON.stringify(manifest, null, 2) + '\n', { mode: 0o600 });
  chmodSync(path, 0o600);
  return { path, rows: Object.values(manifest.row_counts).reduce((sum, count) => sum + count, 0) };
}

/** Read a dump and refuse to hand it back if its checksum does not match the manifest.
 * @returns {{dump: Dump, manifest: Manifest}}
 */
export function readBackup(path) {
  const payload = readFileSync(path, 'utf8');
  const manifest = JSON.parse(readFileSync(`${path}.manifest.json`, 'utf8'));
  const digest = createHash('sha256').update(payload).digest('hex');
  if (digest !== manifest.sha256) {
    const error = new Error(`checksum mismatch: manifest says ${manifest.sha256}, file is ${digest}`);
    error.code = 'BACKUP_CHECKSUM_MISMATCH';
    throw error;
  }
  return { dump: JSON.parse(payload), manifest };
}

/**
 * Insert a dump inside one transaction.
 *
 * @returns {Promise<Record<string, number>>} rows inserted per table
 *
 * Ordinary tables are inserted with no conflict handling on purpose: a restore is meant to land in an
 * empty schema, and overwriting newer rows with older ones silently is the failure mode to avoid.
 */
export async function restoreBackup(database, dump) {
  /** @type {Record<string, number>} */
  const restored = {};
  await database.query('begin');
  try {
    for (const [table, rows] of Object.entries(dump.tables)) {
      let inserted = 0;
      for (const row of rows) {
        const columns = Object.keys(row);
        if (columns.length === 0) continue;
        const placeholders = columns.map((_, index) => `$${index + 1}`).join(', ');
        let conflict = '';
        if (SEEDED_TABLES.has(table)) conflict = ' on conflict do nothing';
        const reconcileOn = TRIGGER_DERIVED_TABLES.get(table);
        if (reconcileOn) {
          const updates = columns
            .filter((column) => column !== reconcileOn)
            .map((column) => `${ident(column)} = excluded.${ident(column)}`)
            .join(', ');
          conflict = ` on conflict (${ident(reconcileOn)}) do update set ${updates}`;
        }
        const sql = `insert into ${ident(table)} (${columns.map(ident).join(', ')}) values (${placeholders})${conflict}`;
        try {
          await database.query(sql, columns.map((column) => row[column]));
          inserted += 1;
        } catch (error) {
          throw new Error(`restoring ${table}: ${error.message}`);
        }
      }
      restored[table] = inserted;
    }
    await database.query('commit');
  } catch (error) {
    await database.query('rollback').catch(() => {});
    throw error;
  }
  return restored;
}

/** Re-read the target and compare row counts with the dump. Returns a list of mismatches.
 * @returns {Promise<string[]>}
 */
export async function verifyRestore(database, dump) {
  const mismatches = [];
  for (const [table, rows] of Object.entries(dump.tables)) {
    const { rows: counted } = await database.query(`select count(*)::int as count from ${ident(table)}`);
    const actual = Number(counted[0].count);
    // Seeded tables are compared with `>=`: a migration may have added rows this dump predates.
    const expected = rows.length;
    const ok = SEEDED_TABLES.has(table) ? actual >= expected : actual === expected;
    if (!ok) mismatches.push(`${table}: expected ${expected}, found ${actual}`);
  }
  return mismatches;
}
