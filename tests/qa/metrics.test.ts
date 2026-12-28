import { describe, it, expect } from 'vitest';

import { createHttpMetrics, renderMetrics } from '../../server/ops/metrics.js';
import { readSwitches } from '../../server/switches.js';
import { metricsRoute } from '../../server/handlers/metrics.js';
import { loadConfig } from '../../server/config.js';
import { HttpError } from '../../server/http.js';

const SAMPLE_HEALTH = {
  jobs: { queued: 3, running: 1, succeeded: 9, failed: 2, cancelled: 0, paused: 0, dead_letter: 1 },
  queue: { oldest_queued_seconds: 42.5, queued_stuck: 0 },
  failures: { failed_last_24h: 2, dead_lettered: 1, dead_letters_open: 1 },
  throughput: { succeeded_last_24h: 9, mean_job_seconds: 61.2, worst_job_seconds: 90.1 },
  workers: { registered: 2, live: 1, stale: 1, by_pool: { default: 2 }, detail: [] },
  spend: { last_24h_usd: 0.4213, total_usd: 5 },
  storage: { bytes: 1048576, objects: 4 },
};

/** Every sample line must be parseable by Prometheus: name{labels} value. Comments must start with '# '. */
function assertExposition(text: string) {
  for (const line of text.trimEnd().split('\n')) {
    if (line.startsWith('#')) {
      expect(line).toMatch(/^# (HELP|TYPE) [a-z0-9_]+ .+$/);
      continue;
    }
    expect(line, line).toMatch(/^[a-z][a-z0-9_]*(\{[^}]*\})? -?[0-9]+(\.[0-9]+)?$/);
  }
}

describe('Prometheus exposition', () => {
  it('renders an exposition body Prometheus can parse', () => {
    const text = renderMetrics({ health: SAMPLE_HEALTH, switches: readSwitches({}), config: null, http: createHttpMetrics() });
    assertExposition(text);
    expect(text).toContain('dubverse_api_jobs{status="queued"} 3');
    expect(text).toContain('dubverse_api_queue_oldest_seconds 42.5');
    expect(text).toContain('dubverse_api_workers_live 1');
    expect(text).toContain('dubverse_api_dead_letters_open 1');
  });

  it('exposes each kill switch as a gauge so a deliberate refusal is visible on the dashboard', () => {
    const text = renderMetrics({
      health: SAMPLE_HEALTH,
      switches: readSwitches({ KILL_SWITCH_JOBS: 'true' }),
      config: null,
      http: createHttpMetrics(),
    });
    assertExposition(text);
    expect(text).toContain('dubverse_kill_switch{scope="jobs"} 1');
    expect(text).toContain('dubverse_kill_switch{scope="writes"} 0');
  });

  it('marks the scrape degraded instead of failing when the operational reads broke', () => {
    const text = renderMetrics({ health: null, switches: readSwitches({}), config: null, http: createHttpMetrics() });
    assertExposition(text);
    expect(text).toContain('dubverse_metrics_degraded 1');
  });

  it('carries the profile and whether live money can move', () => {
    const config = loadConfig({
      APP_ENV: 'staging',
      NODE_ENV: 'production',
      ALLOWED_ORIGINS: 'https://app.example.com',
      DATABASE_URL: 'postgresql://u:p@db:5432/app',
      SUPABASE_URL: 'https://project.supabase.co',
      SUPABASE_SERVICE_ROLE_KEY: 'key',
      SUPABASE_JWT_SECRET: 'secret',
      AUTH_MODE: 'supabase',
      METRICS_TOKEN: 'token',
      MONTHLY_SPEND_CAP_USD: '25',
      BILLING_MODE: 'sandbox',
      BILLING_SANDBOX_WEBHOOK_SECRET: 'whsec_sandbox_test',
    });
    const text = renderMetrics({ health: null, switches: readSwitches({}), config, http: createHttpMetrics() });
    expect(text).toContain('profile="staging"');
    expect(text).toContain('live_financial_operations="false"');
  });
});

describe('HTTP counters', () => {
  it('counts by method, route and status class, and keeps ids out of the label set', () => {
    const metrics = createHttpMetrics();
    metrics.observe({ method: 'GET', path: '/api/projects/42/jobs', status: 200, durationMs: 12 });
    metrics.observe({ method: 'GET', path: '/api/projects/99/jobs', status: 500, durationMs: 1200 });
    metrics.observe({
      method: 'GET',
      path: '/api/projects/3f0d1c2b-1111-4222-8333-444444444444',
      status: 200,
      durationMs: 5,
    });
    const text = metrics.render().join('\n');
    expect(text).toContain('dubverse_api_requests_total{method="GET",route="/api/projects/:n/jobs",status_class="2xx"} 1');
    expect(text).toContain('dubverse_api_requests_total{method="GET",route="/api/projects/:n/jobs",status_class="5xx"} 1');
    // Both requests in the 12 ms/1.2 s pair are counted in the +Inf bucket; only the fast one is under 50 ms.
    expect(text).toContain('dubverse_api_request_duration_seconds_bucket{route="/api/projects/:n/jobs",le="0.05"} 1');
    expect(text).toContain('dubverse_api_request_duration_seconds_bucket{route="/api/projects/:n/jobs",le="+Inf"} 2');
    expect(text).not.toMatch(/[0-9a-f]{8}-[0-9a-f]{4}/);
    expect(text).not.toContain('42');
  });

  it('resets cleanly between scrapes in tests', () => {
    const metrics = createHttpMetrics();
    metrics.observe({ path: '/api/health', status: 200, durationMs: 1 });
    expect(metrics.size).toBe(1);
    metrics.reset();
    expect(metrics.size).toBe(0);
    expect(metrics.render().join('\n')).not.toContain('dubverse_api_requests_total{');
  });
});

describe('the /api/metrics handler', () => {
  const log = { warn: () => {}, info: () => {}, error: () => {} };

  function config(overrides: Record<string, string> = {}) {
    return loadConfig({
      APP_ENV: 'development',
      NODE_ENV: 'development',
      ALLOWED_ORIGINS: 'http://localhost:3000',
      METRICS_TOKEN: 'scrape-token',
      ...overrides,
    });
  }

  // Refusals are thrown, not returned: the route's contract is Prometheus text, so an error body has to go
  // through the kernel's JSON error path (a returned object would be a CONTRACT_VIOLATION → 500).
  it('answers 404 when no token is configured, rather than serving the scrape anonymously', async () => {
    const run = () => metricsRoute.run({ config: config({ METRICS_TOKEN: '' }), deps: {}, req: { headers: {} }, log });
    await expect(run()).rejects.toThrow(HttpError);
    const error = await run().catch((caught) => caught as HttpError);
    expect((error as HttpError).status).toBe(404);
    expect((error as HttpError).code).toBe('NOT_FOUND');
  });

  it('answers 401 for a wrong or missing bearer token', async () => {
    for (const headers of [{}, { authorization: 'Bearer nope' }, { authorization: 'scrape-token' }]) {
      const run = () => metricsRoute.run({ config: config(), deps: {}, req: { headers }, log });
      await expect(run()).rejects.toThrow(HttpError);
      const error = await run().catch((caught) => caught as HttpError);
      expect(error.status, JSON.stringify(headers)).toBe(401);
    }
  });

  it('serves the exposition to the right bearer token and degrades when the store is absent', async () => {
    const result = (await metricsRoute.run({
      config: config(),
      deps: {},
      req: { headers: { authorization: 'Bearer scrape-token' } },
      log,
    })) as { status: number; body: string };
    expect(result.status).toBe(200);
    expect(typeof result.body).toBe('string');
    expect(result.body).toContain('dubverse_kill_switch{scope="writes"} 0');
    expect(result.body).toContain('dubverse_metrics_degraded 1');
  });

  it('passes operational health through when the store provides it', async () => {
    const result = (await metricsRoute.run({
      config: config(),
      deps: { store: { ops: { health: async () => SAMPLE_HEALTH } } },
      req: { headers: { authorization: 'Bearer scrape-token' } },
      log,
    })) as { status: number; body: string };
    expect(result.status).toBe(200);
    expect(result.body).toContain('dubverse_api_jobs{status="running"} 1');
    expect(result.body).not.toContain('dubverse_metrics_degraded');
  });
});

