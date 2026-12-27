#!/usr/bin/env node
/**
 * Phase 10 evidence (billing sandbox).
 *
 * Every number the Phase 10 report quotes must come from a file this script writes. Nothing here is
 * estimated: it applies the migrations to a real PGlite database, reads the catalogue and the health
 * counters out of the database, then runs the billing suites and records their exact counts.
 *
 * Outputs:
 *   docs/phase10/schema.json       migration list, schema_health, billing tables/functions
 *   docs/phase10/catalogue.json    plans and packs as the database holds them
 *   docs/phase10/tests.json        per-suite counts and per-test names from a real vitest run
 *   docs/phase10/EVIDENCE.md       the above, rendered for reading
 *
 * Usage: node scripts/phase10-evidence.mjs
 */
import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { PGlite } from '@electric-sql/pglite';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const OUT = join(ROOT, 'docs', 'phase10');
mkdirSync(OUT, { recursive: true });

const write = (name, value) => {
  writeFileSync(join(OUT, name), `${JSON.stringify(value, null, 2)}\n`);
  return value;
};

// 1. Migrations, applied to a throwaway database.
const migrationLog = execFileSync(
  process.execPath,
  ['scripts/db-migrate.mjs', '--target=pglite', '--allow-drift'],
  { cwd: ROOT, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] },
);

const db = new PGlite();
await db.waitReady;
// Apply the same SQL the runner applied, in order, so the queries below see the real schema.
const { readdirSync } = await import('node:fs');
const files = readdirSync(join(ROOT, 'db', 'migrations')).filter((f) => f.endsWith('.sql')).sort();
for (const file of files) {
  await db.exec(readFileSync(join(ROOT, 'db', 'migrations', file), 'utf8'));
}

const one = async (sql, params = []) => (await db.query(sql, params)).rows[0];
const many = async (sql, params = []) => (await db.query(sql, params)).rows;

const health = await one('select * from schema_health');
const billingTables = await many(
  `select table_name from information_schema.tables
    where table_schema = 'public'
      and table_name in ('plans','credit_packs','billing_customers','checkout_sessions','payment_events',
                         'invoices','subscription_changes','subscriptions','credit_ledger','usage_events')
    order by table_name`,
);
const billingFunctions = await many(
  `select p.proname
     from pg_proc p join pg_namespace n on n.oid = p.pronamespace
    where n.nspname = 'app' and p.proname in
          ('reserve_credits','settle_credits','release_credits','workspace_monthly_allowance',
           'workspace_consumed_minutes','workspace_reserved_minutes')
    order by p.proname`,
);
const ledgerIndexes = await many(
  `select indexname from pg_indexes where schemaname = 'public' and tablename = 'credit_ledger' order by indexname`,
);
const views = await many(`select table_name from information_schema.views where table_schema='public' and table_name like '%billing%' order by table_name`);

write('schema.json', {
  generatedAt: new Date().toISOString(),
  migrationRunner: migrationLog.trim().split('\n').slice(-3),
  migrationCount: files.length,
  migrations: files,
  schemaHealth: health,
  billingTables: billingTables.map((row) => row.table_name),
  billingFunctions: billingFunctions.map((row) => row.proname),
  creditLedgerIndexes: ledgerIndexes.map((row) => row.indexname),
  billingViews: views.map((row) => row.table_name),
});

const plans = await many(
  `select code, name, monthly_minutes::text, max_concurrent_jobs, max_upload_bytes::text,
          gpu_rendering, price_cents, currency, provider_price_id
     from plans order by price_cents`,
);
const packs = await many(
  `select code, name, minutes::text, price_cents, currency, provider_price_id
     from credit_packs order by price_cents`,
);
write('catalogue.json', { generatedAt: new Date().toISOString(), plans, packs });

await db.close();

// 2. The billing suites, run for real and recorded.
const suites = [
  'tests/billing-sandbox.test.ts',
  'tests/billing-entitlements.test.ts',
  'tests/foundation.test.ts',
  'tests/db/schema.test.ts',
  'tests/security/authz.test.ts',
];
const vitest = execFileSync(
  'npx',
  ['vitest', 'run', ...suites, '--reporter=json', '--outputFile=/tmp/phase10-vitest.json'],
  { cwd: ROOT, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] },
);
void vitest;
const raw = JSON.parse(readFileSync('/tmp/phase10-vitest.json', 'utf8'));
const tests = {
  generatedAt: new Date().toISOString(),
  command: `npx vitest run ${suites.join(' ')}`,
  total: raw.numTotalTests,
  passed: raw.numPassedTests,
  failed: raw.numFailedTests,
  files: raw.testResults.map((file) => ({
    file: file.name.replace(`${ROOT}/`, ''),
    tests: file.assertionResults.length,
    passed: file.assertionResults.filter((t) => t.status === 'passed').length,
    names: file.assertionResults.map((t) => t.fullName ?? t.title),
  })),
};
write('tests.json', tests);

// 3. The worker suite: it reserves and settles through the same SQL functions, so its pass count is
// part of the billing evidence rather than separate from it.
let worker = null;
if (existsSync(join(ROOT, 'worker', '.venv', 'bin', 'python'))) {
  const out = execFileSync(join(ROOT, 'worker', '.venv', 'bin', 'python'), ['-m', 'pytest', 'tests'], {
    cwd: join(ROOT, 'worker'),
    encoding: 'utf8',
  });
  const match = out.match(/(\d+) passed(?:, (\d+) failed)?/);
  const summary = match ? match[0] : out.trim().split('\n').at(-1);
  worker = { summary, passed: match ? Number(match[1]) : null, failed: match?.[2] ? Number(match[2]) : 0 };
  write('worker-tests.json', { generatedAt: new Date().toISOString(), command: 'python -m pytest tests', ...worker });
}

const md = `# Phase 10 evidence (generated)

Generated by \`node scripts/phase10-evidence.mjs\` — do not edit by hand.

## Schema

- Migrations applied: **${files.length}** (last: \`${files[files.length - 1]}\`)
- \`schema_health\`: \`${JSON.stringify(health)}\`
- Commerce tables present: ${billingTables.map((r) => `\`${r.table_name}\``).join(', ')}
- Ledger SQL functions: ${billingFunctions.map((r) => `\`app.${r.proname}\``).join(', ')}
- Billing views: ${views.map((r) => `\`${r.table_name}\``).join(', ') || '—'}

## Catalogue (read back from the database)

| plan | minutes/month | concurrent jobs | upload ceiling | price | provider price id |
| --- | --- | --- | --- | --- | --- |
${plans
  .map(
    (p) =>
      `| ${p.name} (\`${p.code}\`) | ${Number(p.monthly_minutes)} | ${p.max_concurrent_jobs} | ${(
        Number(p.max_upload_bytes) / 1024 ** 3
      ).toFixed(1)} GB | $${(p.price_cents / 100).toFixed(2)} | ${p.provider_price_id ?? '—'} |`,
  )
  .join('\n')}

| pack | minutes | price | per minute | provider price id |
| --- | --- | --- | --- | --- |
${packs
  .map(
    (p) =>
      `| ${p.name} (\`${p.code}\`) | ${Number(p.minutes)} | $${(p.price_cents / 100).toFixed(2)} | $${(
        p.price_cents / 100 / Number(p.minutes)
      ).toFixed(2)} | ${p.provider_price_id ?? '—'} |`,
  )
  .join('\n')}

## Tests

\`${tests.command}\` — **${tests.passed}/${tests.total} passed**, ${tests.failed} failed.

${worker ? `Worker suite (\`${worker.summary}\`) — the same reservation and settlement functions, driven by the Python orchestrator against a real Postgres harness.` : 'Worker suite not recorded (no dev virtualenv in this environment).'}

${tests.files
  .map(
    (file) =>
      `- \`${file.file}\` — ${file.passed}/${file.tests}\n${file.names
        .map((name) => `  - ${name}`)
        .join('\n')}`,
  )
  .join('\n')}
`;
writeFileSync(join(OUT, 'EVIDENCE.md'), md);

console.log(`[phase10] evidence written to docs/phase10 (${tests.passed}/${tests.total} tests passed)`);
