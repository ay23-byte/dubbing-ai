#!/usr/bin/env node
/**
 * Production API entrypoint (Phase 12).
 *
 * `scripts/dev-api.mjs` exists to make the handlers reachable during development; this file is what a
 * container or a VM actually runs. The differences are deliberate and small:
 *
 *   * **Timeouts.** A request that never finishes holds a connection; `headersTimeout`,
 *     `requestTimeout` and `keepAliveTimeout` bound that, and a slow-loris style client is cut off by
 *     the same rules nginx uses.
 *   * **Graceful shutdown.** On SIGTERM the listener stops accepting, in-flight requests get
 *     `DRAIN_MS` to finish, then the process exits non-zero if anything was still open. A rolling
 *     deploy that kills a render mid-response is a bug report waiting to happen.
 *   * **A startup self-test** (`--check`): every route module is imported before the socket opens. A
 *     syntax error or a missing dependency fails the deploy at the health gate rather than on the
 *     first customer request.
 *   * **No dev conveniences.** `NODE_ENV=production` must be set; the process refuses to start
 *     otherwise, so a development image cannot be deployed by accident.
 */
import { createServer } from 'node:http';
import { readdirSync, statSync } from 'node:fs';
import { join, relative } from 'node:path';
import { createLogger } from '../server/log.js';
import { DEFAULT_API_DIR, REPO_ROOT, createRequestListener, loadHandler } from '../server/http-adapter.js';

const PORT = Number(process.env.PORT ?? 8787);
const HOST = process.env.HOST ?? '0.0.0.0';
const DRAIN_MS = Number(process.env.SHUTDOWN_DRAIN_MS ?? 15_000);
const logger = createLogger({ service: 'dubbing-ai-api' });

/** Every route module under `api/`, as a URL path the adapter can resolve. */
export function routePaths(apiDir = DEFAULT_API_DIR) {
  const paths = [];
  const walk = (directory) => {
    for (const entry of readdirSync(directory)) {
      const full = join(directory, entry);
      if (statSync(full).isDirectory()) {
        walk(full);
        continue;
      }
      if (!entry.endsWith('.js')) continue;
      const rel = relative(apiDir, full).replace(/\.js$/, '').split(/[\\/]/);
      if (rel[rel.length - 1] === 'index') rel.pop();
      paths.push('/api/' + rel.join('/'));
    }
  };
  walk(apiDir);
  return paths.sort();
}

async function selfCheck() {
  const paths = routePaths();
  const failures = [];
  for (const path of paths) {
    try {
      const handler = await loadHandler(path);
      if (typeof handler !== 'function') failures.push(`${path} → no default export`);
    } catch (error) {
      failures.push(`${path} → ${error.message}`);
    }
  }
  if (failures.length) {
    process.stderr.write(`[serve-api] ${failures.length} route module(s) failed to load:\n`);
    for (const failure of failures) process.stderr.write(`  ${failure}\n`);
    return false;
  }
  process.stdout.write(`[serve-api] ${paths.length} route module(s) load cleanly\n`);
  return true;
}

async function main() {
  if (process.argv.includes('--check')) {
    const ok = await selfCheck();
    process.exit(ok ? 0 : 1);
  }

  if (process.env.NODE_ENV !== 'production') {
    process.stderr.write(
      '[serve-api] refusing to start: NODE_ENV must be "production". Use scripts/dev-api.mjs for development.\n',
    );
    process.exit(2);
  }

  if (!process.env.DATABASE_URL) {
    // Not fatal — /api/ready reports the missing capability — but the operator should see it in the
    // deploy log rather than discover it from a 503 on the first job.
    logger.error('config.missing', { variable: 'DATABASE_URL', effect: 'the tenancy API will answer 503' });
  }

  const server = createServer(createRequestListener({ logger }));
  // Node's defaults are generous (5 min request timeout); a dubbing API has no request that needs it.
  server.headersTimeout = Number(process.env.HEADERS_TIMEOUT_MS ?? 20_000);
  server.requestTimeout = Number(process.env.REQUEST_TIMEOUT_MS ?? 120_000);
  server.keepAliveTimeout = Number(process.env.KEEP_ALIVE_TIMEOUT_MS ?? 65_000);
  server.maxHeadersCount = 100;

  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(PORT, HOST, resolve);
  });
  logger.info('server.listening', {
    host: HOST,
    port: PORT,
    node: process.version,
    root: REPO_ROOT,
    routes: routePaths().length,
  });

  let draining = false;
  const shutdown = (signal) => {
    if (draining) return;
    draining = true;
    logger.info('server.shutdown', { signal, drainMs: DRAIN_MS });
    const timer = setTimeout(() => {
      logger.error('server.shutdown_timeout', { drainMs: DRAIN_MS });
      server.closeAllConnections?.();
      process.exit(1);
    }, DRAIN_MS);
    timer.unref?.();
    server.close((error) => {
      clearTimeout(timer);
      if (error) {
        logger.error('server.shutdown_failed', { error });
        process.exit(1);
      }
      logger.info('server.stopped', { signal });
      process.exit(0);
    });
  };

  for (const signal of ['SIGINT', 'SIGTERM']) process.on(signal, () => shutdown(signal));
}

if (import.meta.url === `file://${process.argv[1]}`) {
  main().catch((error) => {
    logger.error('server.crashed', { error });
    process.exit(1);
  });
}
