/**
 * Route kernel: the single place where a request becomes a response.
 *
 * Responsibilities (and why they are centralised):
 *   - config validation + capability gating            (FND-004, rule R3)
 *   - CORS allow-list and security headers             (SEC-001, SEC-010)
 *   - authentication                                   (SEC-002)
 *   - body limits and schema validation                (SEC-006)
 *   - one error envelope, no stack traces to clients   (SEC-009)
 *   - request correlation                              (OPS-002)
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

const BODY_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);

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
 *   run: (ctx: any) => Promise<{status?: number, body?: unknown, headers?: Record<string,string>} | void>,
 * }} spec
 * @param {{ getConfig?: () => object, getDeps?: (config: object) => object }} options
 */
export function makeRoute(spec, options = {}) {
  const resolveConfig = options.getConfig ?? defaultConfig;
  const resolveDeps = options.getDeps;

  return async function route(req, res) {
    const requestId = getRequestId(req);
    res.setHeader('X-Request-Id', requestId);

    let config;
    try {
      config = resolveConfig();
    } catch (error) {
      applyBaseHeaders(res);
      if (error instanceof ConfigError) {
        console.error('[config] invalid configuration', { requestId, problems: error.problems });
        sendError(res, 500, 'CONFIG_INVALID', 'Server configuration is invalid', requestId, error.problems);
        return;
      }
      console.error('[config] unexpected failure', { requestId, message: error?.message });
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
      sendJson(res, result.status ?? 200, result.body ?? { ok: true }, result.headers);
    } catch (error) {
      if (error instanceof HttpError) {
        sendError(res, error.status, error.code, error.message, requestId, error.details);
        return;
      }
      if (error instanceof RepositoryError) {
        console.error('[api] repository failure', {
          requestId,
          operation: error.operation,
          cause: error.cause?.message,
        });
        sendError(res, 502, 'UPSTREAM_UNAVAILABLE', 'A data dependency is unavailable', requestId);
        return;
      }
      console.error('[api] unhandled error', { requestId, message: error?.message, stack: error?.stack });
      sendError(res, 500, 'INTERNAL', 'Unexpected server error', requestId);
    }
  };
}
