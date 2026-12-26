#!/usr/bin/env node
/**
 * Local API server (FND-007).
 *
 * `api/**` files are Vercel-style `(req, res)` handlers. This adapter lets the same handlers run
 * under plain Node so the API can be started, exercised and health-checked without a Vercel account:
 *
 *   node scripts/dev-api.mjs            # http://0.0.0.0:8787/api/health
 *   PORT=9000 node scripts/dev-api.mjs
 *
 * It is a *transport adapter*, not a second implementation: it resolves a URL path to the same
 * handler module the platform would load, and it normalises `/api/v1/<route>` to `/api/<route>` so
 * the versioned contract can be exercised locally (see docs/API_CONTRACT.md).
 *
 * Deliberately absent: TLS termination, rate limiting, caching. Those belong to the edge platform.
 */
import { createServer } from 'node:http';
import { pathToFileURL } from 'node:url';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createLogger } from '../server/log.js';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const API_DIR = join(ROOT, 'api');
const PORT = Number(process.env.PORT ?? 8787);
const HOST = process.env.HOST ?? '0.0.0.0';
const MAX_BODY_BYTES = 256 * 1024;

const logger = createLogger({ service: 'dubbing-ai-dev-api' });

/** `/api/system/status` -> `api/system/status.js`; `/api/v1/projects` -> `api/projects.js`. */
function resolveHandlerFile(pathname) {
  const segments = pathname.replace(/^\/+/, '').split('/').filter(Boolean);
  if (segments[0] !== 'api' || segments.length < 2) return null;

  const rest = segments.slice(1);
  if (/^v\d+$/.test(rest[0])) rest.shift();
  if (rest.length === 0) return null;
  // Reject traversal and anything that is not a plain route segment.
  if (rest.some((segment) => !/^[a-zA-Z0-9_-]+$/.test(segment))) return null;

  return join(API_DIR, ...rest) + '.js';
}

/**
 * Directories: `/api/workspace` may be served by `api/workspace.js` or `api/workspace/index.js`,
 * mirroring how Vercel resolves a folder route.
 */
function candidateFiles(pathname) {
  const file = resolveHandlerFile(pathname);
  if (!file) return [];
  const segments = pathname.replace(/^\/+/, '').split('/').filter(Boolean);
  const rest = segments.slice(1);
  if (/^v\d+$/.test(rest[0])) rest.shift();
  return [file, join(API_DIR, ...rest, 'index.js')];
}

async function loadHandler(pathname) {
  for (const file of candidateFiles(pathname)) {
    try {
      const module = await import(pathToFileURL(file).href);
      if (typeof module.default === 'function') return module.default;
    } catch (error) {
      if (error?.code !== 'ERR_MODULE_NOT_FOUND') throw error;
    }
  }
  return null;
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let size = 0;
    req.on('data', (chunk) => {
      size += chunk.length;
      if (size > MAX_BODY_BYTES) {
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

const server = createServer(async (req, res) => {
  const started = Date.now();
  let pathname = '/';
  try {
    const url = new URL(req.url ?? '/', `http://${req.headers.host ?? 'localhost'}`);
    pathname = url.pathname;

    const handler = await loadHandler(pathname);
    if (!handler) {
      res.writeHead(404, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ error: { code: 'NOT_FOUND', message: `No API route for ${pathname}` } }));
      return;
    }

    const raw = await readBody(req);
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
});

server.listen(PORT, HOST, () => {
  logger.info('server.listening', { host: HOST, port: PORT, routes: ['/api/health', '/api/ready', '/api/v1/<route>'] });
  process.stdout.write(`dev API listening on http://${HOST}:${PORT}/api/health\n`);
});

for (const signal of ['SIGINT', 'SIGTERM']) {
  process.on(signal, () => {
    logger.info('server.shutdown', { signal });
    server.close(() => process.exit(0));
  });
}
