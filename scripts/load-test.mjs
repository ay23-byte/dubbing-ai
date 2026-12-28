#!/usr/bin/env node
/**
 * Concurrent load test (Phase 17.25).
 *
 *   DATABASE_URL=... DATABASE_SSL=false node scripts/load-test.mjs --duration 20 --concurrency 50
 *
 * What this measures, and what it deliberately does not:
 *
 *   * **It measures the API edge**: latency distribution, throughput, error rate and connection-pool
 *     behaviour under concurrency, against every route a browser or a probe hits in the first second of a
 *     session (health, readiness, system status, metrics, plan catalogue). Those are the routes that take a
 *     thundering herd during a rolling restart or an outage page.
 *   * **It measures one piece of real contention**: the fixed-window rate limiter, which is the only
 *     write path in the API that is meant to be hit concurrently by the same identity. Twenty parallel
 *     requests against a limit of five must allow exactly five — a limiter that allows more is not a limiter.
 *   * **It does not claim pipeline throughput.** Dubbing throughput is CPU-bound and was measured in Phase 16
 *     on this host (2 vCPU, ~70–78 product seconds per audio minute, 2.3 GB peak RSS for a 2-minute job).
 *     A load generator on a 2-vCPU box cannot say anything useful about how many dubbing jobs a production
 *     node sustains, and pretending otherwise would be the sort of number that gets believed.
 *
 * Thresholds are declared before the run so the result cannot be rationalised afterwards.
 */
import { spawn } from 'node:child_process';
import { mkdirSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:net';
import { dirname, resolve } from 'node:path';

const ROOT = resolve(dirname(new URL(import.meta.url).pathname), '..');
const flag = (name, fallback) => {
  const index = process.argv.indexOf(`--${name}`);
  return index === -1 ? fallback : process.argv[index + 1];
};

/** Declared before execution. Changing one of these after seeing a result is how a load test lies. */
const THRESHOLDS = {
  error_rate_max: 0.01, // under 1 % unexpected 5xx/errors
  p95_ms_max: 1500, // a page-load API call must answer inside 1.5 s at p95 on this host
  p99_ms_max: 5000,
  min_requests: 200, // a run that finished instantly measured nothing
  rate_limit_overshoot_max: 0, // concurrent limiter must never exceed its limit
};

const DURATION_S = Number(flag('duration', 20));
const CONCURRENCY = Number(flag('concurrency', 50));
const DATABASE_URL = process.env.DATABASE_URL ?? '';
const METRICS_TOKEN = process.env.METRICS_TOKEN ?? 'phase17-load-token';
const OUT = resolve(flag('out', 'docs/phase17/evidence/LOAD_TEST.json'));

if (!DATABASE_URL) {
  process.stderr.write('DATABASE_URL is required\n');
  process.exit(2);
}

const freePort = () =>
  new Promise((ready) => {
    const server = createServer();
    server.listen(0, '127.0.0.1', () => {
      const { port } = server.address();
      server.close(() => ready(port));
    });
  });

const port = await freePort();
const base = `http://127.0.0.1:${port}`;
const child = spawn(process.execPath, ['scripts/serve-api.mjs'], {
  cwd: ROOT,
  env: {
    ...process.env,
    APP_ENV: 'production',
    NODE_ENV: 'production',
    HOST: '127.0.0.1',
    PORT: String(port),
    ALLOWED_ORIGINS: 'https://app.example.com',
    DATABASE_URL,
    DATABASE_SSL: process.env.DATABASE_SSL ?? 'false',
    DATABASE_POOL_SIZE: '5',
    SUPABASE_URL: 'https://phase17-load.supabase.co',
    SUPABASE_SERVICE_ROLE_KEY: 'load-service-role-key',
    SUPABASE_ANON_KEY: 'load-anon-key',
    SUPABASE_JWT_SECRET: 'load-jwt-secret',
    AUTH_MODE: 'supabase',
    METRICS_TOKEN,
    MONTHLY_SPEND_CAP_USD: '0',
  },
  stdio: ['ignore', 'pipe', 'pipe'],
});
let serverLog = '';
child.stdout.on('data', (chunk) => (serverLog += chunk.toString()));
child.stderr.on('data', (chunk) => (serverLog += chunk.toString()));

for (let attempt = 0; attempt < 100; attempt += 1) {
  try {
    if ((await fetch(`${base}/api/health`)).ok) break;
  } catch {
    /* not up yet */
  }
  await new Promise((wake) => setTimeout(wake, 100));
}

// Two phases, because two different questions are being asked:
//
//   * `local` — routes answered entirely inside this process or by PostgreSQL: health, capability status and
//     the Prometheus scrape. This is the API's own capacity, and the threshold verdict applies to it.
//   * `remote` — routes that call the Supabase REST API (plan catalogue, readiness probe). Supabase is not
//     reachable from this sandbox, so these numbers say nothing about capacity; they are reported, labelled,
//     and excluded from the verdict. Measuring them and calling the total "API latency" would blame the API
//     for a dependency it does not control.
const PHASES = {
  local: [
    { path: '/api/health', weight: 4 },
    { path: '/api/system/status', weight: 3 },
    { path: '/api/metrics', weight: 2, headers: { Authorization: `Bearer ${METRICS_TOKEN}` } },
  ],
  remote: [
    { path: '/api/ready', weight: 1 },
    { path: '/api/plans', weight: 1 },
  ],
};

async function runPhase(routes) {
  const totalWeight = routes.reduce((sum, route) => sum + route.weight, 0);
  const pick = () => {
    let ticket = Math.random() * totalWeight;
    for (const route of routes) {
      ticket -= route.weight;
      if (ticket <= 0) return route;
    }
    return routes[0];
  };

  const latencies = [];
  const statuses = new Map();
  let unexpected = 0;
  const deadline = Date.now() + DURATION_S * 1000;

  /** One worker: a request, a recorded latency, an accounted status. Errors are counted, never thrown. */
  async function worker() {
    while (Date.now() < deadline) {
      const route = pick();
      const sent = performance.now();
      try {
        const response = await fetch(`${base}${route.path}`, { headers: route.headers });
        latencies.push(performance.now() - sent);
        statuses.set(response.status, (statuses.get(response.status) ?? 0) + 1);
        // 200 is the only success for these routes; a 5xx is counted as unexpected in both phases so the
        // remote phase still shows what an unreachable dependency looks like.
        if (response.status >= 500) unexpected += 1;
        await response.arrayBuffer();
      } catch {
        unexpected += 1;
        statuses.set('network', (statuses.get('network') ?? 0) + 1);
      }
    }
  }

  await Promise.all(Array.from({ length: CONCURRENCY }, worker));

  const sorted = latencies.slice().sort((a, b) => a - b);
  const at = (pct) => sorted[Math.min(sorted.length - 1, Math.max(0, Math.floor((pct / 100) * sorted.length) - 1))] ?? 0;
  return {
    requests: latencies.length,
    concurrency: CONCURRENCY,
    duration_s: DURATION_S,
    throughput_rps: Number((latencies.length / DURATION_S).toFixed(1)),
    p50_ms: Number(at(50).toFixed(1)),
    p95_ms: Number(at(95).toFixed(1)),
    p99_ms: Number(at(99).toFixed(1)),
    max_ms: Number((sorted[sorted.length - 1] ?? 0).toFixed(1)),
    error_rate: Number((latencies.length === 0 ? 1 : unexpected / latencies.length).toFixed(4)),
    statuses: Object.fromEntries([...statuses.entries()].map(([key, value]) => [String(key), value])),
  };
}

const results = await runPhase(PHASES.local);
const remote = await runPhase(PHASES.remote);
const errorRate = results.error_rate;

// ---------------------------------------------------------------- the concurrent limiter, against real SQL
const { default: pg } = await import('pg');
const pool = new pg.Pool({ connectionString: DATABASE_URL, ssl: false, max: 20 });
let limiter = { limit: 5, allowed: 0, denied: 0, overshoot: 0 };
try {
  const bucket = `load:${Date.now()}`;
  const attempts = await Promise.all(
    Array.from({ length: 20 }, async () => {
      const { rows } = await pool.query('select * from app.consume_rate_limit($1, $2, $3)', [bucket, 60, 5]);
      return rows[0]?.allowed ?? false;
    }),
  );
  const allowed = attempts.filter(Boolean).length;
  limiter = { limit: 5, allowed, denied: 20 - allowed, overshoot: Math.max(0, allowed - 5) };
  await pool.query('delete from rate_limit_counters where bucket = $1', [bucket]);
} finally {
  await pool.end();
}

const checks = [
  {
    name: 'no_unexpected_errors',
    ok: errorRate <= THRESHOLDS.error_rate_max,
    detail: `${(errorRate * 100).toFixed(2)} % (limit ${(THRESHOLDS.error_rate_max * 100).toFixed(0)} %)`,
  },
  { name: 'p95_latency', ok: results.p95_ms <= THRESHOLDS.p95_ms_max, detail: `${results.p95_ms} ms (limit ${THRESHOLDS.p95_ms_max})` },
  { name: 'p99_latency', ok: results.p99_ms <= THRESHOLDS.p99_ms_max, detail: `${results.p99_ms} ms (limit ${THRESHOLDS.p99_ms_max})` },
  { name: 'enough_requests', ok: results.requests >= THRESHOLDS.min_requests, detail: `${results.requests} (min ${THRESHOLDS.min_requests})` },
  { name: 'limiter_is_atomic', ok: limiter.overshoot <= THRESHOLDS.rate_limit_overshoot_max, detail: `${limiter.allowed}/20 allowed against a limit of 5` },
];

child.kill('SIGTERM');
await new Promise((done) => child.on('exit', done));

const passed = checks.filter((row) => row.ok).length;
const summary = {
  generated_at: new Date().toISOString(),
  host: { cpus: (await import('node:os')).cpus().length, note: 'shared 2-vCPU sandbox' },
  thresholds_declared_before_run: THRESHOLDS,
  results,
  local_routes: results,
  remote_routes: {
    ...remote,
    excluded_from_verdict: true,
    why: 'Supabase is not reachable from this sandbox; these routes measure a missing dependency, not API capacity.',
  },
  rate_limiter: limiter,
  checks,
  passed,
  failed: checks.length - passed,
  pipeline_note:
    'Pipeline throughput is not measured here: it is CPU-bound and was measured in Phase 16 (70-78 product ' +
    'seconds per audio minute, 2.33 GB peak RSS for a 2-minute job on this host).',
  server_log_tail: serverLog.split('\n').slice(-5).join('\n'),
};
mkdirSync(dirname(OUT), { recursive: true });
writeFileSync(OUT, `${JSON.stringify(summary, null, 2)}\n`);
process.stdout.write(`\n${passed}/${checks.length} checks passed ${JSON.stringify(results)}\n→ ${OUT}\n`);
process.exitCode = passed === checks.length ? 0 : 1;
