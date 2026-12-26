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
  applyBaseHeaders,
  applyCors,
  getRequestId,
  HttpError,
  notConfigured,
  readJsonBody,
  sendError,
  sendJson,
  unauthorized,
} from './http.js';
import { createAuthenticator, requireIdentityEmail, TokenRejected } from './auth.js';
import { RepositoryError } from './repository.js';
import { API_VERSION, contractViolations } from './contracts.js';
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

    try {
      if (!resolveDeps) throw new Error('Route was created without a dependency factory');

      let deps;
      try {
        deps = resolveDeps(config);
      } catch {
        throw notConfigured('Server data access');
      }
      if (!deps || typeof deps !== 'object') throw notConfigured('Server data access');

      const ctx = {
        req,
        res,
        config,
        deps,
        repo: deps.repository,
        requestId,
        correlationId,
        log,
        user: null,
        ownerEmail: null,
        body: undefined,
        query: req.query ?? {},
      };

      if (spec.auth !== false) {
        if (!config.authConfigured) throw notConfigured('Authentication');
        try {
          ctx.user = await createAuthenticator({ verifyToken: deps.verifyToken })(req);
          ctx.ownerEmail = requireIdentityEmail(ctx.user);
        } catch (error) {
          if (error instanceof TokenRejected) throw unauthorized('A valid session token is required');
          throw error;
        }
      }

      if (BODY_METHODS.has(req.method)) ctx.body = await readJsonBody(req);

      const result = (await spec.run(ctx)) ?? {};
      const status = result.status ?? 200;
      const body = result.body ?? { ok: true };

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
