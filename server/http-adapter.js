/**
 * The transport adapter shared by the development server and the production server (Phase 12).
 *
 * `api/**` files are Vercel-style `(req, res)` handlers. On Vercel the platform supplies the transport;
 * anywhere else, something has to resolve a URL to a handler module and hand it a normalised request.
 * That "something" is this file, so the development loop and a self-hosted container run the *same*
 * routing code — a route that 404s in one and not the other would be a bug, not a deployment quirk.
 *
 * What it deliberately does not do: TLS, rate limiting, caching, WAF. Those belong to the edge (nginx
 * or the cloud load balancer), which is why `deploy/nginx-tls.conf` and the ingress manifests exist.
 */
import { pathToFileURL } from 'node:url';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

export const REPO_ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
export const DEFAULT_API_DIR = join(REPO_ROOT, 'api');
export const DEFAULT_MAX_BODY_BYTES = 256 * 1024;

/** `/api/system/status` -> `api/system/status.js`; `/api/v1/projects` -> `api/projects.js`. */
export function resolveHandlerFile(pathname, apiDir = DEFAULT_API_DIR) {
  const segments = pathname.replace(/^\/+/, '').split('/').filter(Boolean);
  if (segments[0] !== 'api' || segments.length < 2) return null;

  const rest = segments.slice(1);
  if (/^v\d+$/.test(rest[0])) rest.shift();
  if (rest.length === 0) return null;
  // Reject traversal and anything that is not a plain route segment.
  if (rest.some((segment) => !/^[a-zA-Z0-9_-]+$/.test(segment))) return null;

  return join(apiDir, ...rest) + '.js';
}

/**
 * Directories: `/api/workspace` may be served by `api/workspace.js` or `api/workspace/index.js`,
 * mirroring how Vercel resolves a folder route.
 */
export function candidateFiles(pathname, apiDir = DEFAULT_API_DIR) {
  const file = resolveHandlerFile(pathname, apiDir);
  if (!file) return [];
  const segments = pathname.replace(/^\/+/, '').split('/').filter(Boolean);
  const rest = segments.slice(1);
  if (/^v\d+$/.test(rest[0])) rest.shift();
  return [file, join(apiDir, ...rest, 'index.js')];
}

export async function loadHandler(pathname, apiDir = DEFAULT_API_DIR) {
  for (const file of candidateFiles(pathname, apiDir)) {
    try {
      const module = await import(pathToFileURL(file).href);
      if (typeof module.default === 'function') return module.default;
    } catch (error) {
      if (error?.code !== 'ERR_MODULE_NOT_FOUND') throw error;
    }
  }
  return null;
}

export function readBody(req, maxBodyBytes = DEFAULT_MAX_BODY_BYTES) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let size = 0;
    req.on('data', (chunk) => {
      size += chunk.length;
      if (size > maxBodyBytes) {
        reject(Object.assign(new Error('Request body too large'), { statusCode: 413 }));
        req.destroy();
        return;
      }
      chunks.push(chunk);
    });
    req.on('end', () => resolve(Buffer.concat(chunks).toString('utf8')));
    req.on('error', reject);
  });
}

/**
 * Build the `(req, res)` listener.
 *
 * @param {{ logger: { info: Function, error: Function }, apiDir?: string, maxBodyBytes?: number }} options
 */
export function createRequestListener({ logger, apiDir = DEFAULT_API_DIR, maxBodyBytes = DEFAULT_MAX_BODY_BYTES }) {
  return async function listener(req, res) {
    const started = Date.now();
    let pathname = '/';
    try {
      const url = new URL(req.url ?? '/', `http://${req.headers.host ?? 'localhost'}`);
      pathname = url.pathname;

      const handler = await loadHandler(pathname, apiDir);
      if (!handler) {
        res.writeHead(404, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ error: { code: 'NOT_FOUND', message: `No API route for ${pathname}` } }));
        return;
      }

      const raw = await readBody(req, maxBodyBytes);
      const query = Object.fromEntries(url.searchParams.entries());
      const request = Object.assign(req, { query });
      if (raw) {
        try {
          request.body = JSON.parse(raw);
        } catch {
          request.body = undefined;
        }
      }

      await handler(request, res);
      logger.info('http.request', {
        method: req.method,
        path: pathname,
        status: res.statusCode,
        durationMs: Date.now() - started,
        requestId: res.getHeader?.('X-Request-Id') ?? null,
      });
    } catch (error) {
      logger.error('http.failure', { path: pathname, error });
      if (!res.headersSent) {
        res.writeHead(error?.statusCode ?? 500, { 'Content-Type': 'application/json' });
      }
      res.end(JSON.stringify({ error: { code: 'INTERNAL', message: error?.message ?? 'Unexpected error' } }));
    }
  };
}
