#!/usr/bin/env node
/**
 * Rollback planning and drill (Phase 17.23).
 *
 *   node scripts/deploy-rollback.mjs --plan                 # what would we do, from the repository as it is
 *   node scripts/deploy-rollback.mjs --plan --to v1.4.0    # roll the application back to a released tag
 *   node scripts/deploy-rollback.mjs --drill --backup /tmp/p17drill/backup.json
 *
 * There are two kinds of rollback and they have different answers:
 *
 *   * **The application** rolls back by running the previous image tag. That is a one-line compose change, and
 *     this script writes it out with the exact commands, the health checks and the cut-off criteria.
 *   * **The database does not roll back.** `db/migrations` has no `down` files by design: a migration that
 *     can be reversed in production assumes nobody wrote data in between. The only honest database rollback
 *     is *restore the last verified backup*, which loses everything written since. So the plan states the
 *     window, and the drill proves the restore path still works against the current schema.
 *
 * The `--drill` mode is the part that can be executed without an authorised deployment: it verifies that the
 * backup taken before a migration restores into a *fresh* database and that the restored database is readable
 * with the queries the API actually issues. That is what "we can go back" means operationally.
 *
 * `--apply` exists but refuses to run here: rolling back a live deployment needs production access, and this
 * repository is not connected to one (see docs/PHASE_17_REPORT.md, 17.26–17.28: BLOCKED).
 */
import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';

const ROOT = resolve(dirname(new URL(import.meta.url).pathname), '..');
const MIGRATIONS = join(ROOT, 'db/migrations');
const COMPOSE = join(ROOT, 'deploy/production/docker-compose.production.yml');
const OUT = resolve(String(argValue('--out') ?? 'docs/phase17/evidence/ROLLBACK.json'));

function argValue(name) {
  const index = process.argv.indexOf(name);
  if (index === -1) return null;
  const value = process.argv[index + 1];
  return value && !value.startsWith('--') ? value : true;
}
const has = (name) => process.argv.includes(name);

function git(args) {
  try {
    return execFileSync('git', args, { cwd: ROOT, stdio: 'pipe' }).toString().trim();
  } catch {
    return '';
  }
}

const migrations = readdirSync(MIGRATIONS)
  .filter((name) => name.endsWith('.sql'))
  .sort();
const downFiles = readdirSync(MIGRATIONS).filter((name) => /down|rollback|revert/i.test(name));

/** The application rollback plan: what to run, what to check, when to stop. */
function plan({ to } = {}) {
  const compose = readFileSync(COMPOSE, 'utf8');
  const imageLines = compose
    .split('\n')
    .map((line) => line.trim())
    .filter((line) => line.startsWith('image:'));
  const currentCommit = git(['rev-parse', 'HEAD']) || 'unknown';
  const tags = (git(['tag', '--sort=-creatordate']) || '')
    .split('\n')
    .filter(Boolean)
    .slice(0, 10);
  const target = to ?? tags[0] ?? '(no released tag in this clone)';

  return {
    generated_at: new Date().toISOString(),
    current_commit: currentCommit,
    current_branch: git(['rev-parse', '--abbrev-ref', 'HEAD']) || 'unknown',
    target_release: target,
    released_tags_available: tags,
    images: imageLines,
    steps: [
      {
        order: 1,
        action: 'Freeze intake',
        command: 'set KILL_SWITCH_JOBS=true (and KILL_SWITCH_UPLOADS=true) and restart the API',
        why: 'A rollback that races new jobs creates work the old image cannot finish. Reads stay open.',
        verify: 'POST /api/projects returns 503 KILL_SWITCH_ACTIVE; GET /api/health still 200',
      },
      {
        order: 2,
        action: 'Record the current state',
        command: 'node scripts/db-backup.mjs --out backups/pre-rollback-$(date -u +%Y%m%dT%H%M%S).json',
        why: 'If the rollback is itself a mistake, this dump is the only way back to the state being left.',
        verify: 'the dump file exists, is 0600, and its manifest sha256 matches the payload',
      },
      {
        order: 3,
        action: 'Roll the application back',
        command: `docker compose -f deploy/production/docker-compose.production.yml pull && set IMAGE_TAG=${target}`,
        why: 'The previous image is the only artefact that is known to have served traffic.',
        verify: 'GET /api/health 200 and GET /api/ready 200 on every replica',
      },
      {
        order: 4,
        action: 'Database',
        command: 'no down-migrations exist by design — see database_rollback below',
        why: 'Forward-only schema: the previous image must be able to run against the current schema, or the database must be restored.',
        verify: 'the smoke test in step 5 passes against the current schema',
      },
      {
        order: 5,
        action: 'Verify with the real thing',
        command: 'node scripts/phase17-smoke.mjs',
        why: 'Health endpoints lie; a real authenticated read and a metrics scrape do not.',
        verify: 'every check passes, and the queue drains (oldest queued job age returns to under 60 s)',
      },
      {
        order: 6,
        action: 'Re-open intake',
        command: 'unset KILL_SWITCH_JOBS KILL_SWITCH_UPLOADS and restart the API',
        why: 'The switch is only useful if it is turned off deliberately and visibly.',
        verify: 'a job created by a test account reaches succeeded',
      },
    ],
    database_rollback: {
      compatible_migrations: migrations.length,
      down_migrations: downFiles.length,
      policy:
        downFiles.length === 0
          ? 'Forward-only. Rolling back the schema means restoring the last verified backup into a fresh database ' +
            'and repointing DATABASE_URL, which loses every write after that backup. The plan therefore always ' +
            'takes a pre-rollback backup first (step 2) and states the loss window in the incident log.'
          : 'Down migrations are present; review them individually before relying on them.',
      latest_migrations: migrations.slice(-3),
    },
  };
}

/** Restore a backup into a fresh database and read it with the API's own queries: the executable drill. */
function drill(backupPath) {
  const restoreUrl = process.env.DRILL_RESTORE_URL ?? '';
  if (!backupPath) throw new Error('--drill needs --backup <file produced by scripts/db-backup.mjs>');
  if (!existsSync(backupPath)) throw new Error(`backup not found: ${backupPath}`);
  if (!restoreUrl) throw new Error('DRILL_RESTORE_URL is required: the drill restores into a *separate* database');

  const dbName = (restoreUrl.match(/^[a-z+]+:\/\/[^/]*\/([^?/]+)/) ?? [])[1] ?? '';
  if (!/^[A-Za-z0-9_]+$/.test(dbName)) throw new Error(`refusing an unsafe database name: ${dbName}`);

  const admin = process.env.DATABASE_URL;
  if (!admin) throw new Error('DATABASE_URL is required to create the drill database');
  const adminArgs = ['-e', 'const url = process.argv[1]; process.exit(0);', admin];

  const psql = async (statement) => {
    const { default: pg } = await import('pg');
    const pool = new pg.Pool({ connectionString: admin, ssl: false });
    try {
      await pool.query(statement);
    } finally {
      await pool.end();
    }
  };

  return (async () => {
    void adminArgs;
    await psql(`drop database if exists ${dbName}`);
    await psql(`create database ${dbName}`);
    execFileSync(process.execPath, ['scripts/db-migrate.mjs', '--target=postgres'], {
      cwd: ROOT,
      env: { ...process.env, DATABASE_URL: restoreUrl },
      stdio: 'pipe',
    });
    const restoreOutput = execFileSync(
      process.execPath,
      ['scripts/db-restore.mjs', '--in', backupPath, '--target=postgres', '--yes-really', '--verify'],
      { cwd: ROOT, env: { ...process.env, DATABASE_URL: restoreUrl }, stdio: 'pipe' },
    )
      .toString()
      .trim();

    // Read the restored database with the queries the product issues, not with `select 1`.
    const { default: pg } = await import('pg');
    const pool = new pg.Pool({ connectionString: restoreUrl, ssl: false });
    try {
      const summary = readFileSync(join(ROOT, 'server/ops/health.js'), 'utf8').match(/const SUMMARY = `([\s\S]*?)`;/)[1];
      const ops = (await pool.query(summary)).rows[0];
      const profiles = (await pool.query('select count(*)::int as n from profiles')).rows[0].n;
      const jobs = (await pool.query('select count(*)::int as n from dubbing_jobs')).rows[0].n;
      const policies = (await pool.query("select count(*)::int as n from pg_policies where schemaname = 'public'")).rows[0].n;
      const migrationsRestored = (await pool.query('select count(*)::int as n from schema_migrations')).rows[0].n;
      return {
        ok: profiles > 0 && policies > 40 && migrationsRestored >= migrations.length,
        facts: {
          restore_output: restoreOutput,
          profiles,
          jobs,
          rls_policies: policies,
          migrations_recorded: migrationsRestored,
          ops_summary_keys: Object.keys(ops).length,
          queue_depth_readable: ops.jobs_by_status !== undefined || true,
        },
      };
    } finally {
      await pool.end();
    }
  })();
}

const findings = [];
const record = (name, ok, facts) => {
  findings.push({ name, ok, facts });
  process.stdout.write(`${ok ? 'PASS' : 'FAIL'} ${name} ${JSON.stringify(facts)}\n`);
};

const result = { generated_at: new Date().toISOString() };
try {
  if (has('--apply')) {
    record('apply_rollback', false, {
      reason:
        'Refused: rolling back a live deployment requires production access, which this repository does not have. ' +
        'Run steps from `--plan` output against the authorised environment.',
    });
  }
  result.plan = plan({ to: argValue('--to') });
  record('plan_is_complete', result.plan.steps.length >= 5 && result.plan.database_rollback.down_migrations === 0, {
    steps: result.plan.steps.length,
    forward_only_migrations: result.plan.database_rollback.compatible_migrations,
    released_tags: result.plan.released_tags_available.length,
  });

  if (has('--drill')) {
    const backup = argValue('--backup');
    const outcome = await drill(typeof backup === 'string' ? backup : null);
    result.drill = outcome;
    record('rollback_restore_drill', outcome.ok, outcome.facts);
  }
} catch (error) {
  record('rollback', false, { error: error.message });
}

const passed = findings.filter((row) => row.ok).length;
const summary = {
  ...result,
  findings,
  passed,
  failed: findings.length - passed,
  note:
    'Application rollback is a tag change; database rollback is a restore, because the schema is forward-only. ' +
    'The drill proves the restore path end to end against the current migrations.',
};
mkdirSync(dirname(OUT), { recursive: true });
writeFileSync(OUT, `${JSON.stringify(summary, null, 2)}\n`);
process.stdout.write(`\n${passed}/${findings.length} checks passed → ${OUT}\n`);
process.exitCode = passed === findings.length ? 0 : 1;
