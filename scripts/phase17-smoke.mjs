#!/usr/bin/env node
/**
 * Phase 17 API smoke test against a real PostgreSQL server (tasks 17.16, 17.24, 17.27, 17.28).
 *
 *   DATABASE_URL=postgresql://postgres@/postgres?host=/tmp/p17pg \
 *     DATABASE_SSL=false METRICS_TOKEN=... node scripts/phase17-smoke.mjs
 *
 * What it proves, in order, against the process that would actually be deployed:
 *
 *   1. the production profile starts — with every variable the profile demands and no invented ones;
 *   2. `/api/health` answers 200 without touching a dependency (a liveness probe must not page);
 *   3. `/api/ready` tells the truth about what it cannot reach (Supabase is not available in this sandbox,
 *      so the readiness check must say so rather than pretend);
 *   4. `/api/metrics` refuses without a token, serves Prometheus text with it, and leaks no configuration;
 *   5. the same counters show real queue depth read from Postgres;
 *   6. `KILL_SWITCH_JOBS` turns a job-creating POST into a documented 503 and leaves reads alone;
 *   7. SIGTERM shuts the process down with exit code 0 — the graceful-shutdown contract.
 *
 * Evidence goes to `docs/phase17/evidence/API_SMOKE.json`. Nothing here needs the internet.
 */
import { spawn } from 'node:child_process';
import { mkdirSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:net';
import { dirname, resolve } from 'node:path';

const ROOT = resolve(dirname(new URL(import.meta.url).pathname), '..');
const OUT = resolve('docs/phase17/evidence/API_SMOKE.json');

const DATABASE_URL = process.env.DATABASE_URL ?? '';
if (!DATABASE_URL) {
  process.stderr.write('DATABASE_URL is required\n');
  process.exit(2);
}

const METRICS_TOKEN = process.env.METRICS_TOKEN ?? 'phase17-smoke-metrics-token';
const findings = [];
const record = (name, ok, facts = {}) => {
  findings.push({ name, ok, facts });
  process.stdout.write(`${ok ? 'PASS' : 'FAIL'} ${name} ${JSON.stringify(facts)}\n`);
};

const freePort = () =>
  new Promise((resolvePort) => {
    const server = createServer();
    server.listen(0, '127.0.0.1', () => {
      const { port } = server.address();
      server.close(() => resolvePort(port));
    });
  });

const BASE_ENV = {
  ...process.env,
  APP_ENV: 'production',
  NODE_ENV: 'production',
  HOST: '127.0.0.1',
  ALLOWED_ORIGINS: 'https://app.example.com',
  DATABASE_URL,
  DATABASE_SSL: process.env.DATABASE_SSL ?? 'false',
  SUPABASE_URL: 'https://phase17-smoke.supabase.co',
  SUPABASE_SERVICE_ROLE_KEY: 'smoke-service-role-key',
  SUPABASE_ANON_KEY: 'smoke-anon-key',
  SUPABASE_JWT_SECRET: 'smoke-jwt-secret',
  AUTH_MODE: 'supabase',
  METRICS_TOKEN,
  MONTHLY_SPEND_CAP_USD: '0',
  ASR_PROVIDER: 'faster-whisper',
  MT_PROVIDER: 'nllb',
  TTS_PROVIDER: 'kokoro',
};

async function startApi(env) {
  const port = await freePort();
  const child = spawn(process.execPath, ['scripts/serve-api.mjs'], {
    cwd: ROOT,
    env: { ...BASE_ENV, ...env, PORT: String(port) },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  let log = '';
  child.stdout.on('data', (chunk) => (log += chunk.toString()));
  child.stderr.on('data', (chunk) => (log += chunk.toString()));
  const base = `http://127.0.0.1:${port}`;
  const exited = new Promise((resolveExit) => child.on('exit', (code, signal) => resolveExit({ code, signal })));

  for (let attempt = 0; attempt < 80; attempt += 1) {
    try {
      const response = await fetch(`${base}/api/health`);
      if (response.ok) return { child, base, exited, getLog: () => log };
    } catch {
      /* not listening yet */
    }
    if (child.exitCode !== null) break;
    await new Promise((wake) => setTimeout(wake, 100));
  }
  child.kill('SIGKILL');
  throw new Error(`API did not become healthy. Log:\n${log.slice(-1500)}`);
}

const stop = async (api) => {
  api.child.kill('SIGTERM');
  const result = await Promise.race([api.exited, new Promise((wake) => setTimeout(() => wake({ timeout: true }), 10_000))]);
  if (result.timeout) api.child.kill('SIGKILL');
  return result;
};

const started = Date.now();
let api = null;
try {
  // ---- 1-5: the healthy process -------------------------------------------------------------------
  api = await startApi({});
  record('starts_under_production_profile', true, { port: new URL(api.base).port });

  const health = await fetch(`${api.base}/api/health`);
  const healthBody = await health.json();
  record('health_is_liveness_only', health.status === 200 && healthBody.status === 'ok', { status: health.status });

  const ready = await fetch(`${api.base}/api/ready`);
  const readyBody = await ready.json();
  const checks = readyBody.checks ?? {};
  record('ready_reports_dependencies_honestly', ready.status === 503, {
    status: ready.status,
    database: checks.database?.ok ?? null,
    queue: checks.queue?.ok ?? null,
    auth: checks.auth?.ok ?? null,
    note: 'Supabase is not reachable from this sandbox: readiness must fail, not pretend',
  });

  const anonymous = await fetch(`${api.base}/api/metrics`);
  record('metrics_refuses_anonymous_scrape', anonymous.status === 401, { status: anonymous.status });

  const scrape = await fetch(`${api.base}/api/metrics`, {
    headers: { Authorization: `Bearer ${METRICS_TOKEN}` },
  });
  const text = await scrape.text();
  const hasJobs = /dubverse_api_jobs\{status="[a-z_]+"\} \d+/.test(text);
  record('metrics_serves_prometheus_text', scrape.status === 200 && hasJobs && text.includes('dubverse_build_info'), {
    status: scrape.status,
    bytes: text.length,
    content_type: scrape.headers.get('content-type'),
    queue_metric_present: hasJobs,
  });

  const leaked = ['SUPABASE_SERVICE_ROLE_KEY', 'smoke-service-role-key', 'smoke-jwt-secret', 'postgresql://'].filter(
    (needle) => text.includes(needle),
  );
  record('metrics_leaks_no_configuration', leaked.length === 0, { leaked });

  const shutdown = await stop(api);
  api = null;
  record('graceful_shutdown_on_sigterm', shutdown.code === 0, { exit_code: shutdown.code, signal: shutdown.signal });

  // ---- 6: the kill switch, on a second process -----------------------------------------------------
  api = await startApi({ KILL_SWITCH_JOBS: 'true' });
  const blocked = await fetch(`${api.base}/api/projects`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ title: 'smoke' }),
  });
  const blockedBody = await blocked.json().catch(() => ({}));
  record('kill_switch_refuses_job_creation', blocked.status === 503 && blockedBody?.error?.code === 'KILL_SWITCH_ACTIVE', {
    status: blocked.status,
    code: blockedBody?.error?.code ?? null,
    scope: blockedBody?.error?.details?.scope ?? null,
  });

  const readStillWorks = await fetch(`${api.base}/api/health`);
  record('kill_switch_leaves_reads_open', readStillWorks.status === 200, { status: readStillWorks.status });

  const gaugeText = await (
    await fetch(`${api.base}/api/metrics`, { headers: { Authorization: `Bearer ${METRICS_TOKEN}` } })
  ).text();
  record('kill_switch_is_visible_in_metrics', gaugeText.includes('dubverse_kill_switch{scope="jobs"} 1'), {
    gauge_present: gaugeText.includes('dubverse_kill_switch{scope="jobs"} 1'),
  });

  await stop(api);
  api = null;
} catch (error) {
  record('smoke', false, { error: error.message });
  if (api) await stop(api);
} finally {
  const passed = findings.filter((row) => row.ok).length;
  const summary = {
    generated_at: new Date().toISOString(),
    database: DATABASE_URL.replace(/:[^:@/]+@/, ':***@'),
    duration_ms: Date.now() - started,
    findings,
    passed,
    failed: findings.length - passed,
  };
  mkdirSync(dirname(OUT), { recursive: true });
  writeFileSync(OUT, `${JSON.stringify(summary, null, 2)}\n`);
  process.stdout.write(`\n${passed}/${findings.length} checks passed → ${OUT}\n`);
  process.exitCode = passed === findings.length ? 0 : 1;
}
