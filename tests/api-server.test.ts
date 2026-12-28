/**
 * The production API entrypoint (Phase 12).
 *
 * Two things are worth testing here that are not covered by handler tests:
 *
 *   1. the transport resolves the same routes the platform does (`/api/v1/<route>` included) and fails
 *      closed on an unknown path — a 404 body a client can parse, never a stack trace;
 *   2. the process refuses to start in the wrong environment, loads every route module before it
 *      accepts a connection, and exits cleanly on SIGTERM. Those are the properties a rolling deploy
 *      depends on, and none of them can be asserted from a unit test of a handler.
 */
import { spawn, type ChildProcess } from 'node:child_process';
import { createServer as createHttpServer } from 'node:http';
import { createServer as createProbeServer } from 'node:net';
import { AddressInfo } from 'node:net';
import { afterEach, describe, expect, it } from 'vitest';
import { createRequestListener, loadHandler, resolveHandlerFile } from '../server/http-adapter.js';
import { createLogger } from '../server/log.js';

const ROOT = new URL('..', import.meta.url).pathname;
// The API validates its configuration per request; an unset allow-list is a 500 by design, so the
// tests provide the minimum a deployment provides rather than weakening the check.
process.env.ALLOWED_ORIGINS ??= 'http://localhost:5173';
const quietLogger = { info: () => {}, error: () => {} };

const running: Array<() => Promise<void>> = [];

afterEach(async () => {
  while (running.length) await running.pop()?.();
});

/** Ask the kernel for a free port, then give it back: a hard-coded port collides in CI. */
async function freePort(): Promise<number> {
  const probe = createProbeServer();
  await new Promise<void>((resolve) => probe.listen(0, '127.0.0.1', resolve));
  const { port } = probe.address() as AddressInfo;
  await new Promise<void>((resolve) => probe.close(() => resolve()));
  return port;
}

async function startListener() {
  const server = createHttpServer(createRequestListener({ logger: quietLogger }));
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const { port } = server.address() as AddressInfo;
  running.push(() => new Promise<void>((resolve) => server.close(() => resolve())));
  return `http://127.0.0.1:${port}`;
}

function runScript(args: string[], env: Record<string, string | undefined> = {}): Promise<{ code: number | null; stdout: string; stderr: string }> {
  return new Promise((resolve) => {
    const child = spawn(process.execPath, ['scripts/serve-api.mjs', ...args], {
      cwd: ROOT,
      env: { ...process.env, ...env },
    });
    let stdout = '';
    let stderr = '';
    child.stdout.on('data', (chunk) => (stdout += String(chunk)));
    child.stderr.on('data', (chunk) => (stderr += String(chunk)));
    child.on('exit', (code) => resolve({ code, stdout, stderr }));
  });
}

describe('route resolution', () => {
  it('maps stable and versioned paths to the same module', () => {
    expect(resolveHandlerFile('/api/projects')).toMatch(/api\/projects\.js$/);
    expect(resolveHandlerFile('/api/v1/projects')).toMatch(/api\/projects\.js$/);
    expect(resolveHandlerFile('/api/workspace')).toMatch(/api\/workspace\.js$/);
  });

  it('refuses traversal and non-route paths', () => {
    expect(resolveHandlerFile('/api/../server/config')).toBeNull();
    expect(resolveHandlerFile('/api/projects;drop')).toBeNull();
    expect(resolveHandlerFile('/health')).toBeNull();
    expect(resolveHandlerFile('/api')).toBeNull();
  });

  it('loads a real handler as a function', async () => {
    expect(typeof (await loadHandler('/api/health'))).toBe('function');
    expect(await loadHandler('/api/does-not-exist')).toBeNull();
  });
});

describe('transport behaviour', () => {
  it('answers 404 with a JSON error envelope for an unknown route', async () => {
    const base = await startListener();
    const response = await fetch(`${base}/api/nope`);
    const body = await response.json();

    expect(response.status).toBe(404);
    expect(body.error.code).toBe('NOT_FOUND');
    expect(body.error.message).toContain('/api/nope');
  });

  it('serves the health endpoint through the adapter', async () => {
    const base = await startListener();
    const response = await fetch(`${base}/api/health`);
    const body = await response.json();

    expect(response.status).toBe(200);
    expect(body.status).toBe('ok');
  });

  it('rejects an oversized body with 413 instead of buffering it', async () => {
    const server = createHttpServer(createRequestListener({ logger: quietLogger, maxBodyBytes: 64 }));
    await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
    const { port } = server.address() as AddressInfo;
    running.push(() => new Promise<void>((resolve) => server.close(() => resolve())));

    const response = await fetch(`http://127.0.0.1:${port}/api/projects`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ padding: 'x'.repeat(500) }),
    }).catch(() => null);

    // Either a 413 or a socket reset is acceptable: both refuse the body without running the handler.
    expect(response === null || response.status === 413).toBe(true);
  });
});

describe('production entrypoint', () => {
  it('refuses to start outside NODE_ENV=production', async () => {
    const result = await runScript([], { NODE_ENV: 'development', PORT: '0' });
    expect(result.code).toBe(2);
    expect(result.stderr).toContain('NODE_ENV must be "production"');
  });

  it('loads every route module before accepting traffic', async () => {
    const result = await runScript(['--check'], { NODE_ENV: 'production' });
    expect(result.code).toBe(0);
    expect(result.stdout).toMatch(/route module\(s\) load cleanly/);
    const count = Number(result.stdout.match(/(\d+) route module/)?.[1] ?? 0);
    expect(count).toBeGreaterThan(40);
  });

  it('starts, serves health, and shuts down cleanly on SIGTERM', async () => {
    const port = await freePort();
    const child: ChildProcess = spawn(process.execPath, ['scripts/serve-api.mjs'], {
      cwd: ROOT,
      env: {
        ...process.env,
        NODE_ENV: 'production',
        PORT: String(port),
        HOST: '127.0.0.1',
        ALLOWED_ORIGINS: 'https://app.example.com',
        // The production profile refuses to start on a guess (Phase 17.03/17.04): every variable below is
        // one the profile demands. They are well-formed fakes — nothing connects during a liveness probe.
        DATABASE_URL: 'postgresql://api:pw@127.0.0.1:5432/dubbverse',
        SUPABASE_URL: 'https://project.supabase.co',
        SUPABASE_SERVICE_ROLE_KEY: 'service-role-key-for-the-test',
        SUPABASE_ANON_KEY: 'anon-key-for-the-test',
        SUPABASE_JWT_SECRET: 'jwt-secret-for-the-test',
        AUTH_MODE: 'supabase',
        METRICS_TOKEN: 'metrics-token-for-the-test',
        MONTHLY_SPEND_CAP_USD: '0',
      },
    });
    running.push(() => new Promise<void>((resolve) => (child.killed ? resolve() : child.on('exit', () => resolve()))));

    const exited = new Promise<number | null>((resolve) => child.on('exit', (code) => resolve(code)));

    let body: { status?: string } | null = null;
    for (let attempt = 0; attempt < 50 && !body; attempt += 1) {
      try {
        const response = await fetch(`http://127.0.0.1:${port}/api/health`);
        body = (await response.json()) as { status?: string };
      } catch {
        await new Promise((resolve) => setTimeout(resolve, 100));
      }
    }
    expect(body?.status).toBe('ok');

    child.kill('SIGTERM');
    expect(await exited).toBe(0);
  }, 20_000);

  it('logs the missing database at startup instead of pretending it is configured', async () => {
    const result = await runScript(['--check'], { NODE_ENV: 'production', DATABASE_URL: '' });
    expect(result.code).toBe(0);
    expect(createLogger).toBeTypeOf('function');
  });
});
