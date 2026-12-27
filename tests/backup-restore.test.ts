/**
 * Restore drill (Phase 12).
 *
 * The brief asks for database backups *and recovery*. A backup that has never been restored is a file,
 * not a recovery plan, so this test does the whole round trip against the real migrations:
 *
 *   seed → dump (manifest + sha256) → restore into a fresh database → verify row counts
 *
 * It also pins the two failure modes a restore must have: a tampered dump is refused, and a restore into
 * a database that already holds the rows fails instead of silently overwriting them.
 */
import { mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import {
  BACKUP_TABLES,
  createBackup,
  readBackup,
  restoreBackup,
  verifyRestore,
  writeBackup,
} from '../scripts/db-backup-lib.mjs';
import { createTestDatabase, seedUser, seedWorkspace, type SeededUser, type TestDatabase } from './support/database.js';

let source: TestDatabase;
let owner: SeededUser;
let workspaceId: string;
let projectId: number;
const directory = mkdtempSync(join(tmpdir(), 'dubverse-backup-'));

beforeAll(async () => {
  source = await createTestDatabase();
  owner = await seedUser(source, 'restore@example.com');
  const workspace = await seedWorkspace(source, owner.id, 'Restore Co');
  workspaceId = workspace.id;
  projectId = (
    await source.query<{ id: number }>(
      `insert into projects (workspace_id, created_by, title, source_language, target_language)
       values ($1, $2, 'Restore me', 'en', 'es') returning id`,
      [workspaceId, owner.id],
    )
  ).rows[0].id;

  await source.query(
    `insert into dubbing_jobs (workspace_id, project_id, created_by, status, correlation_id, payload)
     values ($1, $2, $3, 'queued', 'corr-1', '{"filename":"a.mp4"}'::jsonb),
            ($1, $2, $3, 'succeeded', 'corr-2', '{"filename":"b.mp4"}'::jsonb)`,
    [workspaceId, projectId, owner.id],
  );
  await source.query(
    `insert into media_assets (workspace_id, project_id, kind, bucket, object_key, bytes)
     values ($1, $2, 'source', 'media', $3, 1024)`,
    [workspaceId, projectId, `${workspaceId}/a.mp4`],
  );
});

afterAll(async () => {
  await source.close();
});

describe('logical backup and restore', () => {
  it('dumps every present table with a manifest that matches the payload', async () => {
    const { dump, manifest, payload } = await createBackup(source, { source: 'test' });

    expect(dump.format).toBe('dubverse-logical-backup/1');
    expect(Object.keys(dump.tables).length).toBeGreaterThan(10);
    expect(manifest.row_counts.profiles).toBe(1);
    expect(manifest.row_counts.dubbing_jobs).toBe(2);
    expect(manifest.row_counts.media_assets).toBe(1);
    // The catalogue is migrations, not customer data, so it is not in the dump.
    expect(dump.tables.plans).toBeUndefined();
    expect(manifest.bytes).toBe(Buffer.byteLength(payload));
  });

  it('restores the rows into a fresh database and verifies them', async () => {
    const { manifest, payload } = await createBackup(source, { source: 'test' });
    const path = join(directory, 'drill.json');
    writeBackup(path, { payload, manifest });

    const { dump: read } = readBackup(path);
    const target = await createTestDatabase();
    try {
      const restored = await restoreBackup(target, read);
      expect(restored.dubbing_jobs).toBe(2);

      const jobs = await target.query<{ status: string; payload: { filename: string } }>(
        'select status, payload from dubbing_jobs order by correlation_id',
      );
      expect(jobs.rows.map((row) => row.status)).toEqual(['queued', 'succeeded']);
      expect(jobs.rows[0].payload.filename).toBe('a.mp4');

      const profile = await target.query<{ email: string }>('select email from profiles');
      expect(profile.rows[0].email).toBe('restore@example.com');

      expect(await verifyRestore(target, read)).toEqual([]);
    } finally {
      await target.close();
    }
  });

  it('refuses a dump whose checksum does not match its manifest', async () => {
    const { manifest, payload } = await createBackup(source, { source: 'test' });
    const path = join(directory, 'tampered.json');
    writeBackup(path, { payload, manifest });
    // Remove one job from the payload without touching the manifest: exactly what a truncated download or
    // a partial write looks like.
    const dump = JSON.parse(readFileSync(path, 'utf8'));
    dump.tables.dubbing_jobs.pop();
    writeFileSync(path, JSON.stringify(dump));

    expect(() => readBackup(path)).toThrow(/checksum mismatch/);
  });

  it('rolls back instead of overwriting rows that already exist', async () => {
    const { dump } = await createBackup(source, { source: 'test' });
    const target = await createTestDatabase();
    try {
      await restoreBackup(target, dump);
      // Same dump twice: the second insert must collide and leave the target exactly as it was.
      await expect(restoreBackup(target, dump)).rejects.toThrow(/duplicate key|unique constraint/i);
      const jobs = await target.query<{ count: number }>('select count(*)::int as count from dubbing_jobs');
      expect(jobs.rows[0].count).toBe(2);
    } finally {
      await target.close();
    }
  });

  it('reports a table that the source database does not have, instead of failing', async () => {
    const { manifest } = await createBackup(source, { source: 'test' });
    // `audit_logs` exists; `not_a_table` does not. A partial schema must not abort a backup.
    const { dump, manifest: partial } = await createBackup(source, { tables: [...BACKUP_TABLES, 'not_a_table'], source: 'test' });
    expect(manifest.skipped_missing_tables).not.toContain('profiles');
    expect(partial.skipped_missing_tables).toContain('not_a_table');
    expect(dump.tables.profiles).toHaveLength(1);
  });
});
