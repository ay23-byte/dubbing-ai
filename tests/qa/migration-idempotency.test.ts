import { describe, expect, it } from 'vitest';
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { PGlite } from '@electric-sql/pglite';
import { migrate } from '../../scripts/db-migrate.mjs';

/**
 * Phase 11 — database migration tests.
 *
 * Two properties matter for a deployment that migrates itself on boot: applying every migration to an
 * empty database must produce the schema the application expects, and running the same set again must
 * be a no-op rather than an error. PGlite is PostgreSQL, so this is the shipped SQL, not a model of it.
 */
const ROOT = join(__dirname, '..', '..');
const MIGRATIONS = join(ROOT, 'db', 'migrations');

type Raw = { query: (sql: string, params?: unknown[]) => Promise<{ rows: unknown[] }>; exec: (sql: string) => Promise<unknown> };

async function fresh(): Promise<Raw & { close: () => Promise<void> }> {
  const pg = new PGlite();
  await pg.waitReady;
  const db = {
    query: ((sql: string, params?: unknown[]) => pg.query(sql, params)) as Raw['query'],
    exec: (sql: string) => pg.exec(sql),
    close: () => pg.close(),
  };
  await migrate(db as unknown as Raw);
  return db;
}

describe('migrations', () => {
  it('applies every file in order and reports a healthy schema', async () => {
    const files = readdirSync(MIGRATIONS).filter((name) => name.endsWith('.sql')).sort();
    expect(files.length).toBeGreaterThanOrEqual(13);
    expect(files[0]).toMatch(/^0001/);

    const db = await fresh();
    try {
      const { rows } = await db.query('select * from schema_health');
      const health = rows[0] as Record<string, number>;
      expect(Number(health.core_tables)).toBeGreaterThanOrEqual(34);
      expect(Number(health.rls_tables)).toBeGreaterThan(0);
      // Every RLS-enabled table must carry at least one policy, or it is silently unreadable.
      expect(Number(health.rls_policies)).toBeGreaterThanOrEqual(Number(health.rls_tables));
      expect(Number(health.private_buckets)).toBe(2);

      const { rows: applied } = await db.query('select filename, checksum from schema_migrations order by filename');
      expect(applied.length).toBe(files.length);
      // The recorded checksums must match the files on disk: a migration edited after it shipped is a
      // deployment that silently diverges from the database it runs against.
      const { createHash } = await import('node:crypto');
      for (const row of applied as { filename: string; checksum: string }[]) {
        const digest = createHash('sha256').update(readFileSync(join(MIGRATIONS, row.filename))).digest('hex');
        expect(row.checksum, `${row.filename} was edited after it shipped`).toBe(digest);
      }
    } finally {
      await db.close();
    }
  });

  it('is idempotent: a second run applies nothing and changes no counter', async () => {
    const db = await fresh();
    try {
      const before = (await db.query('select * from schema_health')).rows[0];
      const result = (await migrate(db as unknown as Raw)) as { applied: string[]; total: number };
      const after = (await db.query('select * from schema_health')).rows[0];
      expect(after).toEqual(before);
      expect(result.applied).toEqual([]);
      expect(result.total).toBeGreaterThanOrEqual(13);
    } finally {
      await db.close();
    }
  });

  it('keeps every migration file self-describing (a header comment explaining why it exists)', () => {
    const files = readdirSync(MIGRATIONS).filter((name) => name.endsWith('.sql'));
    for (const file of files) {
      const text = readFileSync(join(MIGRATIONS, file), 'utf8');
      const header = text.split('\n').slice(0, 12).join('\n');
      // SQL files here are documented with `--` banners; a `/* */` block is equally acceptable.
      expect(header, `${file} has no explanatory header`).toMatch(/^(\/\*|--)/m);
      expect(header.split('\n').filter((line) => line.trim().startsWith('--')).length).toBeGreaterThan(2);
      expect(text.length, `${file} is empty`).toBeGreaterThan(100);
    }
  });

  it('has no migration that drops a table or a column without a comment saying why', () => {
    // Destructive statements are legal, but they must be justified in the file: a silent `drop column`
    // is how a "temporary" removal becomes permanent data loss.
    const files = readdirSync(MIGRATIONS).filter((name) => name.endsWith('.sql')).sort();
    for (const file of files) {
      const text = readFileSync(join(MIGRATIONS, file), 'utf8');
      const destructive = text.match(/alter table \w+\s+drop column|^\s*drop table/im);
      if (!destructive) continue;
      expect(text, `${file} drops data without a why`).toMatch(/because|instead|replaced by|Why:|rationale/i);
    }
  });
});
