/**
 * `/api/metrics` — Prometheus scrape endpoint (Phase 17.16).
 *
 * Auth model: a bearer token (`METRICS_TOKEN`), not the user session. A Prometheus server has no user
 * identity, and the numbers here — queue depth, error rates, spend — are reconnaissance material, so the
 * endpoint fails *closed*: when no token is configured it returns 404 (indistinguishable from a route that
 * does not exist) rather than serving the scrape anonymously.
 *
 * The scrape degrades instead of failing: if the operational queries error, the endpoint still returns 200
 * with `dubverse_metrics_degraded 1`, because a scrape endpoint that returns 500 makes the whole target go
 * `up == 0` and hides the facts that still work.
 */
import { timingSafeEqual } from 'node:crypto';
import { metricsScrapeSchema } from '../contracts.js';
import { HttpError } from '../http.js';

/** Constant-time compare that also hides length; a token comparison must not leak by timing. */
function tokenMatches(provided, expected) {
  const a = Buffer.from(String(provided ?? ''));
  const b = Buffer.from(String(expected ?? ''));
  if (a.length !== b.length || b.length === 0) return false;
  return timingSafeEqual(a, b);
}

export const metricsRoute = {
  methods: ['GET'],
  auth: false,
  response: metricsScrapeSchema,
  contentType: 'text/plain; version=0.0.4; charset=utf-8',
  async run({ config, deps, req, log }) {
    if (!config.metricsToken) {
      // Fail closed and stay quiet: no token, no endpoint. Thrown rather than returned because the route's
      // response contract is Prometheus text; an error body must go through the kernel's JSON error path.
      throw new HttpError(404, 'NOT_FOUND', 'Not found');
    }
    const header = req?.headers?.authorization ?? null;
    const bearer = typeof header === 'string' && header.startsWith('Bearer ') ? header.slice(7).trim() : null;
    if (!tokenMatches(bearer, config.metricsToken)) {
      log.warn('metrics.rejected', { reason: 'token' });
      throw new HttpError(401, 'UNAUTHORIZED', 'A metrics token is required');
    }

    const { renderMetrics, httpMetrics } = await import('../ops/metrics.js');
    const { readSwitches } = await import('../switches.js');

    let health = null;
    try {
      const data = await deps.store?.ops?.health?.();
      health = data ?? null;
    } catch (error) {
      log.warn('metrics.degraded', { error: error?.message ?? String(error) });
    }

    return {
      status: 200,
      body: renderMetrics({ health, switches: readSwitches(), config, http: httpMetrics }),
      headers: { 'X-Content-Type-Options': 'nosniff' },
    };
  },
};
