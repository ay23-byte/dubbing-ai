/**
 * Route kernel: the single place where a request becomes a response.
 *
 * Responsibilities (and why they are centralised):
 *   - config validation + capability gating            (FND-004, rule R3)
 *   - CORS allow-list and security headers             (SEC-001, SEC-010)
 *   - authentication                                   (SEC-002)
 *   - body limits and schema validation                (SEC-006)
 *   - one error envelope, no stack traces to clients   (SEC-009)
 *   - request + job correlation                        (OPS-002)
 *   - structured logs and response-contract checks     (OPS-002, FND-004)
 *
 * Handlers describe *what* they do; they never set headers or catch errors themselves.
 */
import { ConfigError, loadConfig } from './config.js';
import {
  readRawText,
  applyBaseHeaders,
  applyCors,
  getRequestId,
  HttpError,
  notConfigured,
  readJsonBody,
  sendError,
  sendJson,
  sendText,
  unauthorized,
} from './http.js';
import { createAuthenticator, requireIdentityEmail, TokenRejected } from './auth.js';
import { RepositoryError } from './repository.js';
import { AccessDenied, NotFound } from './tenancy.js';
import { Conflict, StoreError } from './store-postgres.js';
import { tooManyRequests, badRequest } from './http.js';
import { API_VERSION, contractViolations } from './contracts.js';
import { assertSwitchOpen, readSwitches } from './switches.js';
import { httpMetrics } from './ops/metrics.js';
import { createLogger } from './log.js';

const BODY_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);
const defaultLogger = createLogger({ service: 'dubbing-ai-api' });

let cachedConfig = null;
function defaultConfig() {
  if (!cachedConfig) cachedConfig = loadConfig(process.env);
  return cachedConfig;
}

/** Test/ops helper: forget the memoised config (after changing the environment). */
export function resetConfigCache() {
  cachedConfig = null;
}

/**
 * @param {{
 *   methods: string[],
 *   auth?: boolean,
 *   response?: import('zod').ZodTypeAny,
 *   run: (ctx: any) => Promise<{status?: number, body?: unknown, headers?: Record<string,string>} | void>,
 * }} spec
 * @param {{ getConfig?: () => object, getDeps?: (config: object) => object, logger?: object }} options
 */
export function makeRoute(spec, options = {}) {
  const resolveConfig = options.getConfig ?? defaultConfig;
  const resolveDeps = options.getDeps;
  const logger = options.logger ?? defaultLogger;

  return async function route(req, res) {
    const startedAt = Date.now();
    // Latency and status are observed on the response, not at each return: one hook, every exit path.
    if (typeof res.on === 'function') {
      res.on('finish', () => {
        httpMetrics.observe({
          method: req.method,
          path: String(req.url ?? '/').split('?')[0],
          status: res.statusCode,
          durationMs: Date.now() - startedAt,
        });
      });
    }
    const requestId = getRequestId(req);
    // One identifier for the whole cause-and-effect chain: the API passes it to the queue and the
    // worker logs it with the job, so a support ticket maps to exactly one request (OPS-002).
    const correlationId = requestId;
    res.setHeader('X-Request-Id', requestId);
    res.setHeader('X-Correlation-Id', correlationId);
    res.setHeader('X-API-Version', API_VERSION);
    const log = logger.child({ requestId, correlationId });

    let config;
    try {
      config = resolveConfig();
    } catch (error) {
      applyBaseHeaders(res);
      if (error instanceof ConfigError) {
        log.error('config.invalid', { problems: error.problems });
        sendError(res, 500, 'CONFIG_INVALID', 'Server configuration is invalid', requestId, error.problems);
        return;
      }
      log.error('config.failure', { error });
      sendError(res, 500, 'INTERNAL', 'Unexpected server error', requestId);
      return;
    }

    applyBaseHeaders(res);
    applyCors(req, res, config.allowedOrigins);

    if (req.method === 'OPTIONS') {
      res.statusCode = 204;
      res.setHeader('Allow', spec.methods.join(', '));
      res.end();
      return;
    }

    if (!spec.methods.includes(req.method)) {
      res.setHeader('Allow', spec.methods.join(', '));
      sendError(res, 405, 'METHOD_NOT_ALLOWED', `${req.method} is not allowed on this resource`, requestId);
      return;
    }

    /** Declared outside the try: the error path attributes denials to the authenticated user. */
    let ctx = null;

    try {
      if (!resolveDeps) throw new Error('Route was created without a dependency factory');

      let deps;
      try {
        deps = resolveDeps(config);
      } catch {
        throw notConfigured('Server data access');
      }
      if (!deps || typeof deps !== 'object') throw notConfigured('Server data access');

      ctx = {
        req,
        res,
        config,
        deps,
        repo: deps.repository,
        store: deps.store ?? null,
        storage: deps.storage ?? null,
        requestId,
        correlationId,
        log,
        user: null,
        ownerEmail: null,
        body: undefined,
        query: req.query ?? {},
        ip: clientIp(req),
      };

      // Emergency switches (Phase 17.13) are evaluated *before* authentication: a switch exists to stop work
      // when something is badly wrong, and "the identity provider is the thing that is down" must not be a
      // reason the switch cannot be pulled. The refusal is the same 503 KILL_SWITCH_ACTIVE either way, so it
      // discloses no more than the switch's own effect. Reads are never governed (server/switches.js).
      assertSwitchOpen(deps.switches ?? readSwitches(), req.method, String(req.url ?? ''), log);

      if (spec.auth !== false) {
        if (!config.authConfigured) throw notConfigured('Authentication');
        try {
          ctx.user = await createAuthenticator({ verifyToken: deps.verifyToken })(req);
          ctx.ownerEmail = ctx.user.email ?? null;
          // Routes that still key ownership on the e-mail claim (legacy tables) must refuse a token
          // without one; workspace-scoped routes do not need it and set `requireEmail: false`.
          if (spec.requireEmail !== false && !ctx.ownerEmail) {
            throw unauthorized('Authenticated user has no e-mail address; ownership cannot be proven');
          }
        } catch (error) {
          if (error instanceof TokenRejected) {
            // Distinguish "expired" from "invalid" so the client knows to refresh instead of
            // asking the user to sign in again (both are 401, both say nothing about the token).
            const code = error.code === 'TOKEN_EXPIRED' ? 'TOKEN_EXPIRED' : 'UNAUTHORIZED';
            const message =
              code === 'TOKEN_EXPIRED' ? 'Your session has expired; refresh it and retry' : 'A valid session token is required';
            throw new HttpError(401, code, message);
          }
          throw error;
        }
      }

      // Per-route rate limiting, evaluated after authentication so the bucket is per identity rather
      // than per IP address behind a shared NAT.
      if (spec.rateLimit) {
        await applyRateLimit(spec.rateLimit, { ctx, res, requestId, log });
      }

      if (BODY_METHODS.has(req.method)) {
        if (spec.rawBody) {
          // Signature-verified endpoints need the bytes as sent (SEC-011).
          ctx.rawBody = await readRawText(req);
          try {
            ctx.body = ctx.rawBody.length === 0 ? {} : JSON.parse(ctx.rawBody);
          } catch {
            throw badRequest('Request body must be valid JSON');
          }
        } else {
          ctx.body = await readJsonBody(req);
        }
      }

      const result = (await spec.run(ctx)) ?? {};
      const status = result.status ?? 200;
      const body = result.body ?? { ok: true };

      // A handler may answer with a raw body (Prometheus text, CSV). Contracts apply to JSON only, so a
      // text route declares its own content type and is not second-guessed by a schema.
      if (typeof body === 'string' || Buffer.isBuffer(body)) {
        sendText(res, status, body, spec.contentType ?? 'text/plain; charset=utf-8', result.headers);
        log.info('request.completed', {
          method: req.method,
          path: String(req.url ?? '').split('?')[0],
          status,
          durationMs: Date.now() - startedAt,
          userId: ctx.user?.id ?? null,
        });
        return;
      }

      if (spec.response) {
        const violations = contractViolations(spec.response, body);
        if (violations.length > 0) {
          log.error('response.contract_violation', {
            route: req.url,
            violations,
            durationMs: Date.now() - startedAt,
          });
          sendError(res, 500, 'CONTRACT_VIOLATION', 'The server produced a response that violates its contract', requestId, {
            violations,
          });
          return;
        }
      }

      sendJson(res, status, body, result.headers);
      log.info('request.completed', {
        method: req.method,
        path: String(req.url ?? '').split('?')[0],
        status,
        durationMs: Date.now() - startedAt,
        userId: ctx.user?.id ?? null,
      });
    } catch (error) {
      if (error instanceof HttpError) {
        sendError(res, error.status, error.code, error.message, requestId, error.details);
        log.warn('request.rejected', {
          method: req.method,
          path: String(req.url ?? '').split('?')[0],
          status: error.status,
          code: error.code,
          durationMs: Date.now() - startedAt,
        });
        return;
      }
      if (error instanceof AccessDenied) {
        log.warn('request.denied', {
          method: req.method,
          path: String(req.url ?? '').split('?')[0],
          userId: ctx?.user?.id ?? null,
          code: error.code,
        });
        sendError(res, 403, error.code, error.message, requestId);
        return;
      }
      if (error instanceof NotFound) {
        sendError(res, 404, error.code, error.message, requestId);
        return;
      }
      if (error instanceof Conflict) {
        sendError(res, 409, error.code, error.message, requestId);
        return;
      }
      if (error?.name === 'ValidationError' && Array.isArray(error.fieldErrors)) {
        sendError(res, 422, 'VALIDATION_FAILED', error.message, requestId, { fields: error.fieldErrors });
        return;
      }
      if (error instanceof StoreError) {
        log.error('store.failure', { code: error.code, error: error.cause ?? error });
        if (error.code === 'INVALID_INPUT') {
          sendError(res, 422, 'INVALID_INPUT', error.message, requestId);
          return;
        }
        sendError(res, 500, 'INTERNAL', 'Unexpected server error', requestId);
        return;
      }
      if (error instanceof RepositoryError) {
        log.error('repository.failure', {
          operation: error.operation,
          error: error.cause ?? error,
          durationMs: Date.now() - startedAt,
        });
        sendError(res, 502, 'UPSTREAM_UNAVAILABLE', 'A data dependency is unavailable', requestId);
        return;
      }
      log.error('request.unhandled', { error, durationMs: Date.now() - startedAt });
      sendError(res, 500, 'INTERNAL', 'Unexpected server error', requestId);
    }
  };
}

/** Client IP as the platform reports it; used only for anonymous rate-limit buckets and audit rows. */
function clientIp(req) {
  const forwarded = req.headers?.['x-forwarded-for'];
  if (typeof forwarded === 'string') return forwarded.split(',')[0].trim().slice(0, 64);
  return req.socket?.remoteAddress ?? null;
}

/**
 * Fixed-window limiting backed by Postgres (`app.consume_rate_limit`). It fails *open* only when no
 * store is configured (a route that does not touch the database cannot be limited there); a database
 * error propagates, because silently dropping the limit is how an abuse window opens.
 */
async function applyRateLimit(spec, { ctx, res, requestId, log }) {
  const store = ctx.deps?.store;
  if (!store?.consumeRateLimit) {
    log.warn('rate_limit.unavailable', { route: String(ctx.req.url ?? '') });
    return;
  }
  const identity = spec.scope === 'ip' ? `ip:${ctx.ip ?? 'unknown'}` : `user:${ctx.user?.id ?? 'anon'}`;
  const bucket = `${spec.name ?? String(ctx.req.url ?? '').split('?')[0]}:${identity}`;
  const windowSeconds = spec.windowSeconds ?? 3600;
  const result = await store.consumeRateLimit(bucket, windowSeconds, spec.limit);
  if (!result) return;

  res.setHeader('X-RateLimit-Limit', String(spec.limit));
  res.setHeader('X-RateLimit-Remaining', String(result.remaining));
  res.setHeader('X-RateLimit-Reset', new Date(result.reset_at).toISOString());
  if (!result.allowed) {
    log.warn('rate_limit.exceeded', { bucket, limit: spec.limit });
    throw tooManyRequests('Too many requests; try again shortly');
  }
}
