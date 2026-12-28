/**
 * Prometheus metrics for the API (Phase 17.16).
 *
 * The worker has exposed Prometheus text since Phase 12 (`worker/dubverse_worker/observability.py`);
 * the API exposed only a JSON console at `/api/admin/health`, which a scraper cannot read and which an
 * operator on a dashboard cannot alert on. This module closes that gap with the same facts and the same
 * variable names where they overlap, so `dubverse_jobs_queued` means one thing across the two services.
 *
 * Names: the gauges that duplicate a worker metric are prefixed `dubverse_api_`. The worker already exports
 * `dubverse_jobs{status}` and `dubverse_queue_oldest_seconds`; emitting the same names from a second target
 * would make a PromQL rule double-count or flap between two series, so the API's copy is unmistakably its own
 * and a rule that means "the queue" keeps meaning exactly that.
 *
 * What is measured, and why each one earns its place:
 *
 *   * `dubverse_api_requests_total` and `dubverse_api_request_duration_seconds` — traffic and latency, split
 *     by route (bounded: it is the route pattern, not the raw path, so ids never become labels), method and
 *     status class. Without the status split an error spike is invisible.
 *   * queue depth / oldest queued age / dead letters — the four numbers that actually page someone.
 *   * worker availability — registered, live and stale, using the reaper's own staleness rule.
 *   * kill switch state — a gauge per switch, so a deliberate refusal is visible on the same dashboard as
 *     the request errors it causes, rather than being mistaken for an outage.
 *   * config/profile gauges — `dubverse_build_info` carries the profile and whether live financial
 *     operations are enabled, which is the first thing an on-call engineer asks during an incident.
 *
 * The endpoint is bearer-token protected (`METRICS_TOKEN`). It is not anonymous because queue depth,
 * error rates and spend are exactly the numbers an attacker uses to time an attack.
 */

/** Process-wide HTTP counters; one per API instance, exported by that instance's scrape. */
export function createHttpMetrics() {
  /** @type {Map<string, {count: number, seconds: number}>} */
  const requests = new Map();
  /** @type {Map<string, number>} */
  const buckets = new Map();
  const LATENCY_BUCKETS = [0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30];

  /** Route pattern: `/api/projects/42/jobs` collapses to `/api/projects/:id/jobs`, keeping cardinality bounded. */
  function routeOf(path) {
    const clean = String(path ?? '/').split('?')[0];
    return clean
      .replace(/\/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/gi, '/:id')
      .replace(/\/\d+/g, '/:n')
      .slice(0, 120);
  }

  return {
    observe({ method = 'GET', path = '/', status = 200, durationMs = 0 } = {}) {
      const route = routeOf(path);
      const key = `${String(method).toUpperCase()}|${route}|${Math.floor(Number(status) / 100)}xx`;
      const entry = requests.get(key) ?? { count: 0, seconds: 0 };
      entry.count += 1;
      entry.seconds += Number(durationMs) / 1000;
      requests.set(key, entry);
      // Cumulative histogram buckets, keyed by route only: the label set stays small and a bucket is a
      // property of the service, not of the status class.
      const seconds = Number(durationMs) / 1000;
      for (const bound of LATENCY_BUCKETS) {
        if (seconds <= bound) buckets.set(`${route}|${bound}`, (buckets.get(`${route}|${bound}`) ?? 0) + 1);
      }
      buckets.set(`${route}|inf`, (buckets.get(`${route}|inf`) ?? 0) + 1);
    },
    render() {
      const lines = [
        '# HELP dubverse_api_requests_total Requests served, by method, route and status class.',
        '# TYPE dubverse_api_requests_total counter',
      ];
      for (const [key, value] of [...requests.entries()].sort()) {
        const [method, route, statusClass] = key.split('|');
        lines.push(
          `dubverse_api_requests_total{method="${method}",route="${route}",status_class="${statusClass}"} ${value.count}`,
        );
      }
      lines.push(
        '# HELP dubverse_api_request_seconds_sum Total time spent answering requests, by route and status class.',
        '# TYPE dubverse_api_request_seconds_sum counter',
      );
      for (const [key, value] of [...requests.entries()].sort()) {
        const [method, route, statusClass] = key.split('|');
        lines.push(
          `dubverse_api_request_seconds_sum{method="${method}",route="${route}",status_class="${statusClass}"} ${value.seconds.toFixed(6)}`,
        );
      }
      const routes = [...new Set([...buckets.keys()].map((key) => key.split('|')[0]))].sort();
      if (routes.length > 0) {
        lines.push(
          '# HELP dubverse_api_request_duration_seconds Request latency (cumulative buckets).',
          '# TYPE dubverse_api_request_duration_seconds histogram',
        );
        for (const route of routes) {
          // `observe()` increments every bound at or above the measurement, so these are already cumulative.
          for (const bound of LATENCY_BUCKETS) {
            const count = buckets.get(`${route}|${bound}`) ?? 0;
            lines.push(`dubverse_api_request_duration_seconds_bucket{route="${route}",le="${bound}"} ${count}`);
          }
          const total = buckets.get(`${route}|inf`) ?? 0;
          lines.push(`dubverse_api_request_duration_seconds_bucket{route="${route}",le="+Inf"} ${total}`);
          lines.push(`dubverse_api_request_duration_seconds_count{route="${route}"} ${total}`);
        }
      }
      return lines;
    },
    reset() {
      requests.clear();
      buckets.clear();
    },
    get size() {
      return requests.size;
    },
  };
}

export const httpMetrics = createHttpMetrics();

const n = (value) => JSON.stringify(value ?? '');
const number = (value) => (Number.isFinite(Number(value)) ? Number(value) : 0);

/**
 * Render the scrape body.
 *
 * @param {{ health?: any, switches?: any, config?: any, http?: {render: () => string[]} }} input
 * @returns {string}
 */
export function renderMetrics({ health = null, switches = null, config = null, http = httpMetrics } = {}) {
  const lines = [];

  if (config) {
    lines.push(
      '# HELP dubverse_build_info Deployment identity: profile and whether live money can move.',
      '# TYPE dubverse_build_info gauge',
      `dubverse_build_info{service="dubbing-ai",profile=${n(config.profile ?? 'unknown')},` +
        `auth_mode=${n(config.authMode ?? 'unset')},billing_mode=${n(config.billingMode ?? 'off')},` +
        `live_financial_operations="${config.liveFinancialOperations ? 'true' : 'false'}"} 1`,
    );
  }

  if (switches?.state) {
    lines.push(
      '# HELP dubverse_kill_switch Emergency switch state (1 = engaged, i.e. the writes it governs are refused).',
      '# TYPE dubverse_kill_switch gauge',
    );
    for (const [scope, engaged] of Object.entries(switches.state).sort()) {
      lines.push(`dubverse_kill_switch{scope="${scope}"} ${engaged ? 1 : 0}`);
    }
  }

  if (health) {
    const jobs = health.jobs ?? {};
    lines.push('# HELP dubverse_api_jobs Current dubbing jobs by status.', '# TYPE dubverse_api_jobs gauge');
    for (const [status, count] of Object.entries(jobs).sort()) {
      lines.push(`dubverse_api_jobs{status="${status}"} ${number(count)}`);
    }

    lines.push(
      '# HELP dubverse_api_queue_oldest_seconds Age of the oldest queued job; the number that pages first.',
      '# TYPE dubverse_api_queue_oldest_seconds gauge',
      `dubverse_api_queue_oldest_seconds ${number(health.queue?.oldest_queued_seconds)}`,
      '# HELP dubverse_api_queue_stuck_jobs Queued jobs older than the stuck threshold.',
      '# TYPE dubverse_api_queue_stuck_jobs gauge',
      `dubverse_api_queue_stuck_jobs ${number(health.queue?.queued_stuck)}`,
      '# HELP dubverse_api_dead_letters_open Dead-lettered jobs not yet redriven.',
      '# TYPE dubverse_api_dead_letters_open gauge',
      `dubverse_api_dead_letters_open ${number(health.failures?.dead_letters_open)}`,
      '# HELP dubverse_api_jobs_failed_24h Jobs that failed in the last 24 hours.',
      '# TYPE dubverse_api_jobs_failed_24h gauge',
      `dubverse_api_jobs_failed_24h ${number(health.failures?.failed_last_24h)}`,
      '# HELP dubverse_api_workers_registered Workers that have ever registered.',
      '# TYPE dubverse_api_workers_registered gauge',
      `dubverse_api_workers_registered ${number(health.workers?.registered)}`,
      '# HELP dubverse_api_workers_live Workers whose heartbeat is inside the staleness window.',
      '# TYPE dubverse_api_workers_live gauge',
      `dubverse_api_workers_live ${number(health.workers?.live)}`,
      '# HELP dubverse_api_workers_stale Workers whose heartbeat is outside the staleness window.',
      '# TYPE dubverse_api_workers_stale gauge',
      `dubverse_api_workers_stale ${number(health.workers?.stale)}`,
      '# HELP dubverse_api_spend_24h_usd Provider spend in the last 24 hours.',
      '# TYPE dubverse_api_spend_24h_usd gauge',
      `dubverse_api_spend_24h_usd ${number(health.spend?.last_24h_usd)}`,
      '# HELP dubverse_api_storage_bytes Bytes of live media and artefacts.',
      '# TYPE dubverse_api_storage_bytes gauge',
      `dubverse_api_storage_bytes ${number(health.storage?.bytes)}`,
    );
  } else {
    lines.push(
      '# HELP dubverse_metrics_degraded 1 when the operational reads failed, so the scrape is partial.',
      '# TYPE dubverse_metrics_degraded gauge',
      'dubverse_metrics_degraded 1',
    );
  }

  lines.push(...http.render());
  return lines.join('\n') + '\n';
}
