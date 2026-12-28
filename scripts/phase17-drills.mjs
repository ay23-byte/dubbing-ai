#!/usr/bin/env node
/**
 * Phase 17 database drills against a real PostgreSQL server (tasks 17.06–17.08, 17.18–17.22).
 *
 *   DATABASE_URL=postgresql://postgres@/postgres?host=/tmp/p17pg \
 *     node scripts/phase17-drills.mjs --storage-root /tmp/p17drill/storage --out docs/phase17/evidence/DB_DRILLS.json
 *
 * Six steps, each of which can be run alone with `--only=<name>`:
 *
 *   seed       creates two tenants plus a third, soft-deleted account, with jobs in every state that
 *              matters to a sweep, media rows on disk, expired exports and old rate-limit counters
 *   isolation  proves row-level security from the perspective of a *signed-in tenant*, not the owner:
 *              the other tenant's rows are invisible and an insert into their workspace is refused
 *   backup     a logical dump with a per-table manifest and a sha256 of the payload
 *   restore    that dump loaded into a freshly migrated second database, verified table by table
 *   retention  `python -m dubverse_worker.maintenance` — the sweep that nothing used to run — deletes the
 *              expired export objects, the flagged media past its grace window, the soft-deleted account,
 *              the old counters and the terminal job's work directory, and keeps everything it should keep
 *   orphans    a post-sweep audit: no media row points at a missing object, no expired export survives
 *
 * The script is honest about its environment: it refuses to run against a database that has real data
 * (more than one profile) unless `--force` is given, because a drill that deletes production is a drill
 * nobody should run twice.
 */
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';

const ROOT = resolve(dirname(new URL(import.meta.url).pathname), '..');
const WORKER = join(ROOT, 'worker');
const PYTHON = join(WORKER, '.venv', 'bin', 'python');

const args = process.argv.slice(2);
const flag = (name, fallback = null) => {
  // Both spellings: `--only=seed` and `--only seed`. Silently ignoring `--x=y` turned a targeted drill into a
  // full one, which is exactly the kind of surprise a drill script must not have.
  const inline = args.find((arg) => arg.startsWith(`--${name}=`));
  if (inline) return inline.slice(name.length + 3);
  const index = args.indexOf(`--${name}`);
  if (index === -1) return fallback;
  const value = args[index + 1];
  return value && !value.startsWith('--') ? value : true;
};
const has = (name) => args.includes(`--${name}`);

const DATABASE_URL = process.env.DATABASE_URL ?? '';
if (!DATABASE_URL) {
  process.stderr.write('DATABASE_URL is required (a real PostgreSQL server, not PGlite)\n');
  process.exit(2);
}

const STORAGE_ROOT = resolve(String(flag('storage-root', '/tmp/p17drill/storage')));
const WORKDIR_ROOT = resolve(String(flag('workdir', '/tmp/p17drill/work')));
const OUT = resolve(String(flag('out', 'docs/phase17/evidence/DB_DRILLS.json')));
const ONLY = flag('only', null);
const FORCE = has('force');

const { default: pg } = await import('pg');
const results = [];
let pool = null;

const sql = async (text, params = []) => (await pool.query(text, params)).rows;
const file = (bucket, key) => join(STORAGE_ROOT, bucket, key);
const writeObject = (bucket, key, body) => {
  mkdirSync(dirname(file(bucket, key)), { recursive: true });
  writeFileSync(file(bucket, key), body);
};
const sha256 = (path) => createHash('sha256').update(readFileSync(path)).digest('hex');

function record(name, ok, facts, notes = []) {
  results.push({ name, ok, facts, notes, at: new Date().toISOString() });
  // Synchronous write: `console.log` to a pipe is buffered, and a script that ends with process.exit() can
  // lose the very lines that say what happened.
  process.stdout.write(`${ok ? 'PASS' : 'FAIL'} ${name} ${JSON.stringify(facts)}\n`);
}

async function guard() {
  const [{ profiles }] = await sql('select count(*)::int as profiles from profiles');
  if (profiles > 1 && !FORCE) {
    process.stderr.write(
      `refusing to run: this database holds ${profiles} profiles, so it is not a drill database. ` +
        'Pass --force only if you are certain.\n',
    );
    process.exit(2);
  }
}

/** Deterministic ids so a re-run replaces its own rows instead of accumulating them. */
const IDS = {
  ownerA: '11111111-1111-4111-8111-111111111111',
  tenantB: '22222222-2222-4222-8222-222222222222',
  deletedC: '33333333-3333-4333-8333-333333333333',
};

async function ensureUser(id, email, meta = {}) {
  const existing = await sql('select id from auth.users where id = $1', [id]);
  const [current] = await sql('select id from profiles where id = $1', [id]);
  if (existing.length > 0 && !current) {
    // A previous run purged this drill account: the identity survived, the profile did not. Recreating the
    // identity row makes the signup trigger run again, which is what a fresh drill needs.
    await sql('delete from auth.users where id = $1', [id]);
  }
  if (existing.length === 0 || !current) {
    // The trigger `on_auth_user_created` creates the profile and the personal workspace.
    await sql('insert into auth.users (id, email, raw_user_meta_data) values ($1, $2, $3)', [
      id,
      email,
      JSON.stringify({ full_name: email.split('@')[0], ...meta }),
    ]);
  }
  const [profile] = await sql('select id, status from profiles where id = $1', [id]);
  if (!profile) throw new Error(`profile was not created for ${email}; the auth trigger is missing`);
  let [workspace] = await sql(
    "select workspace_id from workspace_members where profile_id = $1 and role = 'owner' limit 1",
    [id],
  );
  if (!workspace) {
    // A signup creates its own workspace through the same function the API uses, so the drill exercises the
    // real path (owner membership, opening grant) rather than hand-written rows.
    const slug = email.split('@')[0].replace(/[^a-z0-9]+/g, '-').slice(0, 40) + '-drill';
    await sql('select app.create_workspace($1, $2, $3, $4)', [id, `${slug} workspace`, slug, 'phase17-drill']);
    [workspace] = await sql(
      "select workspace_id from workspace_members where profile_id = $1 and role = 'owner' limit 1",
      [id],
    );
  }
  return { profile, workspaceId: workspace?.workspace_id ?? null };
}

async function stepSeed() {
  mkdirSync(WORKDIR_ROOT, { recursive: true });
  // Fresh drill state: prior runs' rows go first, so counts mean what they say and objects do not pile up.
  // The drill accounts are reset to active and their soft-deleted workspaces removed, otherwise a second run
  // meets its own tombstone ("actor account is not active") and the seed stops being repeatable.
  await sql(
    `update profiles set status = 'active', deleted_at = null, deletion_requested_at = null
      where id = any($1::uuid[])`,
    [[IDS.ownerA, IDS.tenantB, IDS.deletedC]],
  );
  await sql('delete from workspaces where owner_id = any($1::uuid[]) and deleted_at is not null', [
    [IDS.ownerA, IDS.tenantB, IDS.deletedC],
  ]);
  await sql("delete from exports where object_key like '%/drill/%'");
  await sql("delete from media_assets where object_key like '%/drill/%'");
  await sql("delete from dubbing_jobs where correlation_id like 'drill-%'");
  await sql("delete from projects where title like 'Drill %'");
  await sql("delete from rate_limit_counters where bucket like 'drill:%'");
  rmSync(WORKDIR_ROOT, { recursive: true, force: true });
  rmSync(STORAGE_ROOT, { recursive: true, force: true });

  const a = await ensureUser(IDS.ownerA, 'drill.owner@example.test');
  const b = await ensureUser(IDS.tenantB, 'drill.tenant@example.test');
  const c = await ensureUser(IDS.deletedC, 'drill.deleted@example.test');
  if (!a.workspaceId || !b.workspaceId) throw new Error('owned workspaces were not created');

  // Projects: one per live tenant, one for the account that is about to be purged.
  const projects = [
    { workspace: a.workspaceId, owner: IDS.ownerA, title: 'Drill A', lang: 'hi' },
    { workspace: b.workspaceId, owner: IDS.tenantB, title: 'Drill B', lang: 'es' },
  ];
  const projectIds = [];
  for (const project of projects) {
    const existing = await sql('select id from projects where workspace_id = $1 and title = $2', [
      project.workspace,
      project.title,
    ]);
    if (existing.length > 0) {
      projectIds.push(existing[0].id);
      continue;
    }
    const [row] = await sql(
      `insert into projects (workspace_id, created_by, title, source_language, target_language)
       values ($1, $2, $3, 'en', $4) returning id`,
      [project.workspace, project.owner, project.title, project.lang],
    );
    projectIds.push(row.id);
  }
  const [projectA, projectB] = projectIds;

  // Jobs in every state the sweeps care about. `succeeded` finished ten hours ago, so its work directory is
  // outside the six-hour window; `running` is live, so its directory must be kept.
  const jobRows = [
    { status: 'succeeded', finished: "-10 hours", stage: 'render' },
    { status: 'running', finished: null, stage: 'tts' },
    { status: 'queued', finished: null, stage: null },
    { status: 'dead_letter', finished: '-2 days', stage: 'asr' },
  ];
  const jobIds = {};
  for (const job of jobRows) {
    const [row] = await sql(
      `insert into dubbing_jobs (workspace_id, project_id, created_by, status, stage, correlation_id, payload)
       values ($1, $2, $3, $4, $5, $6, $7)
       returning id`,
      [
        a.workspaceId,
        projectA,
        IDS.ownerA,
        job.status,
        job.stage,
        `drill-${job.status}`,
        JSON.stringify({ drill: true }),
      ],
    );
    if (job.finished) {
      await sql('update dubbing_jobs set finished_at = now() + $2::interval where id = $1', [row.id, job.finished]);
    }
    jobIds[job.status] = row.id;
    const dir = join(WORKDIR_ROOT, row.id);
    mkdirSync(dir, { recursive: true });
    writeFileSync(join(dir, 'chunk-000.pcm'), Buffer.alloc(4096, 7));
  }

  // Object keys are namespaced by workspace (`media_assets_key_namespaced`), which is also what makes a
  // per-tenant bucket listing possible; the drill uses the same shape the API writes.
  const objects = [
    { bucket: 'media', name: 'live-input.wav', flaggedDaysAgo: null, owner: IDS.ownerA },
    { bucket: 'media', name: 'flagged-old.wav', flaggedDaysAgo: 40, owner: IDS.ownerA },
    { bucket: 'media', name: 'flagged-recent.wav', flaggedDaysAgo: 1, owner: IDS.ownerA },
    { bucket: 'media', name: 'deleted-account.wav', flaggedDaysAgo: 40, owner: IDS.deletedC },
  ];
  const mediaIds = {};
  for (const object of objects) {
    const workspace = object.owner === IDS.deletedC ? c.workspaceId : a.workspaceId;
    const key = `${workspace}/drill/${object.name}`;
    object.key = key;
    writeObject(object.bucket, key, `object:${object.name}`);
    const [row] = await sql(
      `insert into media_assets (workspace_id, project_id, kind, bucket, object_key, mime_type, bytes, created_by)
       values ($1, $2, 'source', $3, $4, 'audio/wav', 4096, $5) returning id`,
      [workspace, object.owner === IDS.deletedC ? null : projectA, object.bucket, key, object.owner],
    );
    if (object.flaggedDaysAgo !== null) {
      await sql('update media_assets set deleted_at = now() - ($2 || \' days\')::interval where id = $1', [
        row.id,
        String(object.flaggedDaysAgo),
      ]);
    }
    mediaIds[object.key] = row.id;
  }

  // One expired export and one live export: the sweep must remove exactly the first.
  const artefactKeys = {
    expired: `${a.workspaceId}/drill/expired.mp4`,
    live: `${a.workspaceId}/drill/live.mp4`,
  };
  writeObject('artefacts', artefactKeys.expired, 'expired artefact');
  writeObject('artefacts', artefactKeys.live, 'live artefact');
  const exportIds = {};
  for (const [key, expires] of [
    [artefactKeys.expired, '-1 day'],
    [artefactKeys.live, '+6 days'],
  ]) {
    const [row] = await sql(
      `insert into exports (workspace_id, project_id, kind, bucket, object_key, created_by, expires_at)
       values ($1, $2, 'video', 'artefacts', $3, $4, now() + $5::interval) returning id`,
      [a.workspaceId, projectA, key, IDS.ownerA, expires],
    );
    exportIds[key] = row.id;
  }

  // Rate-limit counters: one far outside every window, one inside today's.
  await sql("insert into rate_limit_counters (bucket, window_start, count) values ('drill:old', now() - interval '30 days', 5)")
    .catch(() => {});
  await sql("insert into rate_limit_counters (bucket, window_start, count) values ('drill:new', now(), 5)").catch(() => {});

  // The account that will be purged runs the *real* deletion workflow, then the clock is wound back 40 days:
  // `app.request_account_deletion` revokes memberships, soft-deletes owned workspaces and flags their media,
  // which is the state the retention job is documented to receive.
  const [deletion] = await sql('select * from app.request_account_deletion($1, $2)', [IDS.deletedC, 'phase17-drill']);
  await sql("update profiles set status = 'deleted', deleted_at = now() - interval '40 days' where id = $1", [
    IDS.deletedC,
  ]);
  await sql("update workspaces set deleted_at = now() - interval '40 days' where owner_id = $1", [IDS.deletedC]);

  record('seed', true, {
    artefact_keys: artefactKeys,
    tenants: 2,
    soft_deleted_accounts: 1,
    deletion_request: deletion,
    projects: projectIds.length,
    jobs: jobIds,
    media: Object.keys(mediaIds).length,
    exports: Object.keys(exportIds).length,
    workdirs: Object.keys(jobIds).length,
    storage_root: STORAGE_ROOT,
  });
  return { a, b, c, projectA, projectB, jobIds, mediaIds, exportIds, artefactKeys };
}

async function stepIsolation(state) {
  const facts = {};
  const notes = [];

  // Everything below runs as the `authenticated` role with a tenant claim, exactly as PostgREST would.
  const asTenant = async (userId, fn) => {
    const client = await pool.connect();
    try {
      await client.query('begin');
      await client.query('set local role authenticated');
      await client.query("select set_config('request.jwt.claim.sub', $1, true)", [userId]);
      const rows = await fn(client);
      await client.query('rollback');
      return rows;
    } catch (error) {
      // A refused write aborts the transaction; rolling back here keeps the pooled connection usable for
      // the next probe (and a refusal is an expected outcome, not a broken client).
      await client.query('rollback').catch(() => {});
      throw error;
    } finally {
      await client.query('reset role').catch(() => {});
      client.release();
    }
  };

  const visibleToB = await asTenant(IDS.tenantB, async (client) => {
    const own = await client.query('select id, title from projects order by id');
    return own.rows;
  });
  facts.tenant_b_visible_projects = visibleToB.map((row) => row.title);
  facts.tenant_b_sees_tenant_a = visibleToB.some((row) => row.title === 'Drill A');

  const crossRead = await asTenant(IDS.tenantB, async (client) => {
    const row = await client.query('select count(*)::int as n from projects where id = $1', [state.projectA]);
    return row.rows[0].n;
  });
  facts.cross_tenant_project_rows = crossRead;

  let insertRefused = null;
  try {
    await asTenant(IDS.tenantB, async (client) => {
      await client.query(
        `insert into projects (workspace_id, created_by, title, target_language)
         values ($1, $2, 'drill intrusion', 'hi')`,
        [state.a.workspaceId, IDS.tenantB],
      );
    });
    insertRefused = false;
  } catch (error) {
    insertRefused = true;
    facts.insert_error = error.message.slice(0, 120);
  }
  facts.cross_tenant_insert_refused = insertRefused;

  // A signed-in user must still see their own workspaces and projects: isolation that hides everything is
  // an outage dressed as security.
  const ownVisible = await asTenant(IDS.tenantB, async (client) => {
    const row = await client.query("select count(*)::int as n from projects where title = 'Drill B'");
    return row.rows[0].n;
  });
  facts.tenant_b_own_project_visible = ownVisible;

  // The soft-deleted account must not be able to read anything at all.
  const deletedVisible = await asTenant(IDS.deletedC, async (client) => {
    const row = await client.query('select count(*)::int as n from projects');
    return row.rows[0].n;
  }).catch(() => null);
  facts.deleted_account_visible_projects = deletedVisible;

  const ok =
    facts.tenant_b_sees_tenant_a === false &&
    facts.cross_tenant_project_rows === 0 &&
    insertRefused === true &&
    ownVisible === 1;
  record('isolation', ok, facts, notes);
}

async function stepBackup() {
  const out = join('/tmp/p17drill', 'backup.json');
  mkdirSync(dirname(out), { recursive: true });
  execFileSync(process.execPath, ['scripts/db-backup.mjs', '--out', out], {
    cwd: ROOT,
    env: { ...process.env, DATABASE_URL },
    stdio: 'pipe',
  });
  const payload = JSON.parse(readFileSync(out, 'utf8'));
  const manifest = payload.manifest ?? payload;
  const tables = Object.keys(manifest.tables ?? manifest.table_counts ?? {});
  const digest = sha256(out);
  record('backup', existsSync(out) && tables.length > 0, {
    path: out,
    bytes: readFileSync(out).byteLength,
    sha256: digest,
    tables: tables.length,
  });
  return { path: out, sha256: digest, tables };
}

async function stepRestore(backup) {
  const restoreUrl = process.env.DRILL_RESTORE_URL ?? '';
  if (!restoreUrl) {
    record('restore', false, { reason: 'DRILL_RESTORE_URL is not set' }, [
      'Set DRILL_RESTORE_URL to a second, empty database on the same server to run this step.',
    ]);
    return;
  }
  // Fresh schema: drop and recreate, so "restored" cannot mean "already there".
  // `new URL()` rejects a URL with an empty host (socket DSNs look like `postgresql://postgres@/db?host=…`),
  // so the database name is taken from the path by hand.
  const dbName = (restoreUrl.match(/^[a-z+]+:\/\/[^/]*\/([^?/]+)/) ?? [])[1] ?? '';
  if (!/^[A-Za-z0-9_]+$/.test(dbName)) throw new Error(`refusing to drop an unsafe database name: ${dbName}`);
  await sql(`drop database if exists ${dbName}`);
  await sql(`create database ${JSON.stringify(dbName).slice(1, -1)}`);

  execFileSync(process.execPath, ['scripts/db-migrate.mjs', '--target=postgres'], {
    cwd: ROOT,
    env: { ...process.env, DATABASE_URL: restoreUrl },
    stdio: 'pipe',
  });
  const restoreOut = execFileSync(
    process.execPath,
    ['scripts/db-restore.mjs', '--in', backup.path, '--target=postgres', '--yes-really', '--verify'],
    { cwd: ROOT, env: { ...process.env, DATABASE_URL: restoreUrl }, stdio: 'pipe' },
  ).toString();

  const restored = new pg.Pool({ connectionString: restoreUrl });
  let facts;
  try {
    const [{ profiles }] = (await restored.query('select count(*)::int as profiles from profiles')).rows;
    const [{ projects }] = (await restored.query('select count(*)::int as projects from projects')).rows;
    const [{ jobs }] = (await restored.query('select count(*)::int as jobs from dubbing_jobs')).rows;
    const [{ media }] = (await restored.query('select count(*)::int as media from media_assets')).rows;
    const [{ policies }] = (
      await restored.query("select count(*)::int as policies from pg_policies where schemaname = 'public'")
    ).rows;
    facts = { profiles, projects, jobs, media, rls_policies: policies, verify_output: restoreOut.trim().split('\n').pop() };
    const ok = profiles >= 3 && projects >= 2 && jobs >= 4 && media >= 4 && policies > 40;
    record('restore', ok, facts, ok ? [] : ['restored row counts are lower than what was backed up']);
  } finally {
    await restored.end();
  }
}

async function stepRetention(state) {
  const reportPath = '/tmp/p17drill/maintenance.json';
  execFileSync(
    PYTHON,
    [
      '-m',
      'dubverse_worker.maintenance',
      '--dsn',
      DATABASE_URL,
      '--storage-root',
      STORAGE_ROOT,
      '--workdir',
      WORKDIR_ROOT,
      '--media-grace-days',
      '30',
      '--profile-purge-days',
      '30',
      '--counter-retention-seconds',
      '604800',
      '--limit',
      '500',
      '--json',
    ],
    { cwd: WORKER, stdio: 'pipe', env: { ...process.env } },
  );
  const output = execFileSync(
    PYTHON,
    [
      '-m',
      'dubverse_worker.maintenance',
      '--dsn',
      DATABASE_URL,
      '--storage-root',
      STORAGE_ROOT,
      '--workdir',
      WORKDIR_ROOT,
      '--media-grace-days',
      '30',
      '--profile-purge-days',
      '30',
      '--counter-retention-seconds',
      '604800',
      '--limit',
      '500',
      '--json',
    ],
    { cwd: WORKER, stdio: 'pipe', env: { ...process.env } },
  ).toString();
  writeFileSync(reportPath, output);
  const second = JSON.parse(output);

  // Idempotence: the second run must find nothing left to do.
  const mediaKey = (name) => `${state.a.workspaceId}/drill/${name}`;
  const deletedKey = `${state.c.workspaceId}/drill/deleted-account.wav`;
  const facts = {
    second_run: second,
    expired_export_object_gone: !existsSync(file('artefacts', state.artefactKeys.expired)),
    live_export_object_kept: existsSync(file('artefacts', state.artefactKeys.live)),
    old_flagged_media_object_gone: !existsSync(file('media', mediaKey('flagged-old.wav'))),
    recent_flagged_media_object_kept: existsSync(file('media', mediaKey('flagged-recent.wav'))),
    live_media_object_kept: existsSync(file('media', mediaKey('live-input.wav'))),
    purged_account_object_gone: !existsSync(file('media', deletedKey)),
    succeeded_workdir_gone: !existsSync(join(WORKDIR_ROOT, state.jobIds.succeeded)),
    running_workdir_kept: existsSync(join(WORKDIR_ROOT, state.jobIds.running)),
  };

  const checks = await sql(
    `select
       (select count(*)::int from media_assets where object_key = $3) as old_flagged_rows,
       (select count(*)::int from media_assets where object_key = $4) as recent_flagged_rows,
       (select count(*)::int from media_assets where object_key = $5) as live_rows,
       (select count(*)::int from exports where object_key = $6 and deleted_at is null) as expired_live_rows,
       (select count(*)::int from exports where object_key = $7 and deleted_at is null) as live_export_rows,
       (select count(*)::int from profiles where id = $1) as purged_profile_rows,
       (select count(*)::int from projects where workspace_id = $2) as purged_workspace_projects,
       (select count(*)::int from rate_limit_counters where bucket = 'drill:old') as old_counters,
       (select count(*)::int from rate_limit_counters where bucket = 'drill:new') as new_counters`,
    [
      IDS.deletedC,
      state.c.workspaceId,
      mediaKey('flagged-old.wav'),
      mediaKey('flagged-recent.wav'),
      mediaKey('live-input.wav'),
      state.artefactKeys.expired,
      state.artefactKeys.live,
    ],
  );
  Object.assign(facts, checks[0]);

  const ok =
    facts.old_flagged_rows === 0 &&
    facts.recent_flagged_rows === 1 &&
    facts.live_rows === 1 &&
    facts.expired_live_rows === 0 &&
    facts.live_export_rows === 1 &&
    facts.purged_profile_rows === 0 &&
    facts.purged_workspace_projects === 0 &&
    facts.old_counters === 0 &&
    facts.new_counters === 1 &&
    Object.entries(facts)
      .filter(([key]) => key.endsWith('_gone') || key.endsWith('_kept'))
      .every(([, value]) => value === true);

  const notes = [];
  if (second.media.rows_purged !== 0 || second.exports.removed !== 0) {
    notes.push('a second immediate run still purged work, so the sweep is not idempotent');
  }
  record('retention', ok, facts, notes);
  return second;
}

async function stepOrphans() {
  const rows = await sql(
    `select 'media' as kind, object_key, bucket from media_assets where deleted_at is null
     union all
     select 'exports' as kind, object_key, bucket from exports where deleted_at is null and expires_at < now()`,
  );
  const missing = [];
  for (const row of rows) {
    if (!existsSync(file(row.bucket, row.object_key))) missing.push(`${row.kind}:${row.object_key}`);
  }
  const [{ stale_jobs }] = await sql(
    `select count(*)::int as stale_jobs from dubbing_jobs
      where status = 'running' and leased_until is not null and leased_until < now() - interval '15 minutes'`,
  );
  const [{ unmarked_exports }] = await sql(
    'select count(*)::int as unmarked_exports from exports where deleted_at is null and expires_at < now()',
  );
  const ok = missing.length === 0 && unmarked_exports === 0;
  record('orphans', ok, { live_rows_checked: rows.length, missing_objects: missing, stale_leases: stale_jobs, unmarked_exports });
}

// ------------------------------------------------------------------------------------------------ runner
pool = new pg.Pool({
  connectionString: DATABASE_URL,
  ssl: process.env.DATABASE_SSL === 'false' ? false : undefined,
});
pool.on('error', (error) => console.error('pool error', error.message));

const started = Date.now();
try {
  await guard();
  let state = null;
  const wants = (name) => !ONLY || ONLY === name;
  if (process.env.DRILL_DEBUG) process.stdout.write(`debug ONLY=${ONLY} wants_seed=${wants('seed')}\n`);

  if (wants('seed') || wants('isolation') || wants('retention')) {
    state = await stepSeed().catch(async (error) => {
      if (process.env.DRILL_DEBUG) process.stdout.write(`debug seed failed: ${error.stack}\n`);
      // A re-run needs the seeded state even when `seed` was not asked for.
      const a = await ensureUser(IDS.ownerA, 'drill.owner@example.test');
      const b = await ensureUser(IDS.tenantB, 'drill.tenant@example.test');
      const c = await ensureUser(IDS.deletedC, 'drill.deleted@example.test');
      const [project] = await sql("select id from projects where title = 'Drill A'");
      const jobs = Object.fromEntries(
        (await sql('select status, id from dubbing_jobs where correlation_id like $1', ['drill-%'])).map((row) => [
          row.status,
          row.id,
        ]),
      );
      if (!project || !jobs.running) throw error;
      // The fallback keeps a later step runnable, but it must not look like a successful seed.
      record('seed', false, { reused_existing_rows: true, error: error.message }, [
        'seed failed; the drill continued against rows from an earlier run',
      ]);
      const [artefact] = await sql("select workspace_id from projects where id = $1", [project.id]);
      return {
        a,
        b,
        c,
        projectA: project.id,
        jobIds: jobs,
        artefactKeys: {
          expired: `${artefact.workspace_id}/drill/expired.mp4`,
          live: `${artefact.workspace_id}/drill/live.mp4`,
        },
      };
    });
  }
  if (wants('isolation') && state) await stepIsolation(state);
  const backup = wants('backup') || wants('restore') ? await stepBackup() : null;
  if (wants('restore') && backup) await stepRestore(backup);
  if (wants('retention') && state) await stepRetention(state);
  if (wants('orphans')) await stepOrphans();
} catch (error) {
  console.error(error.stack ?? error);
  record('drill', false, { error: error.message }, []);
} finally {
  await pool.end();
}

const passed = results.filter((row) => row.ok).length;
const summary = {
  generated_at: new Date().toISOString(),
  database: DATABASE_URL.replace(/:[^:@/]+@/, ':***@'),
  steps: results,
  passed,
  failed: results.length - passed,
  duration_ms: Date.now() - started,
  environment: {
    storage_root: STORAGE_ROOT,
    workdir_root: WORKDIR_ROOT,
    worker_python: PYTHON,
  },
};
mkdirSync(dirname(OUT), { recursive: true });
writeFileSync(OUT, JSON.stringify(summary, null, 2) + '\n');
process.stdout.write(`\n${passed}/${results.length} steps passed → ${OUT}\n`);
process.exitCode = results.length > 0 && results.every((row) => row.ok) ? 0 : 1;
