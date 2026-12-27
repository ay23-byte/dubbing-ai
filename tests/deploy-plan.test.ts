/**
 * The deployment plan, validated as an artefact (Phase 12).
 *
 * `scripts/validate-deploy.mjs` is the checklist: compose topology, Kubernetes probes and security
 * contexts, Ingress TLS, alert rules, Prometheus scraping, the production Dockerfile and the workflow. It
 * runs in CI both here (as a test) and in the deploy pipeline's gate job, so a change that removes a
 * readiness probe fails before it can reach a cluster.
 *
 * The second half of this file exercises `scripts/smoke-deploy.mjs` against a stub server: the post-deploy
 * check is only worth having if it actually fails when a worker is missing.
 */
import { spawn } from 'node:child_process';
import { createServer, type Server } from 'node:http';
import { AddressInfo } from 'node:net';
import { afterEach, describe, expect, it } from 'vitest';

const ROOT = new URL('..', import.meta.url).pathname;

function run(args: string[], env: Record<string, string> = {}): Promise<{ code: number | null; stdout: string; stderr: string }> {
  return new Promise((resolve) => {
    const child = spawn(process.execPath, args, { cwd: ROOT, env: { ...process.env, ...env } });
    let stdout = '';
    let stderr = '';
    child.stdout.on('data', (chunk) => (stdout += String(chunk)));
    child.stderr.on('data', (chunk) => (stderr += String(chunk)));
    child.on('exit', (code) => resolve({ code, stdout, stderr }));
  });
}

const servers: Server[] = [];
afterEach(async () => {
  await Promise.all(servers.splice(0).map((server) => new Promise<void>((resolve) => server.close(() => resolve()))));
});

/** A stub platform that answers the four endpoints the smoke test probes. */
async function stubPlatform(overrides: { ready?: number; admin?: Record<string, unknown> | null } = {}): Promise<string> {
  const server = createServer((req, res) => {
    const json = (status: number, body: unknown) => {
      res.writeHead(status, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify(body));
    };
    if (req.url === '/api/health') return json(200, { status: 'ok', version: '0.12.0' });
    if (req.url === '/api/ready') return json(overrides.ready ?? 200, { ready: (overrides.ready ?? 200) === 200, checks: [] });
    if (req.url === '/api/admin/health') {
      return json(
        200,
        overrides.admin ?? {
          jobs: { queued: 0, running: 1 },
          workers: { live: 2, registered: 2 },
          queue: { oldest_queued_seconds: 0, queued_stuck: 0, healthy: true },
        },
      );
    }
    return json(404, { error: { code: 'NOT_FOUND' } });
  });
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  servers.push(server);
  const { port } = server.address() as AddressInfo;
  return `http://127.0.0.1:${port}`;
}

describe('deployment plan validation', () => {
  it('passes every check with no problems', async () => {
    const result = await run(['scripts/validate-deploy.mjs', '--json']);
    const report = JSON.parse(result.stdout) as { checks: number; problems: string[] };

    expect(result.code).toBe(0);
    expect(report.problems).toEqual([]);
    // The plan is large enough that a green result means something: probes, security contexts, TLS,
    // alerts, scraping, the workflow and the environment example.
    expect(report.checks).toBeGreaterThanOrEqual(100);
  }, 30_000);
});

describe('post-deploy smoke test', () => {
  it('passes when the API, the database and a worker are all healthy', async () => {
    const base = await stubPlatform();
    const result = await run(['scripts/smoke-deploy.mjs'], { BASE_URL: base, ADMIN_TOKEN: 'test-token' });

    expect(result.code).toBe(0);
    expect(result.stdout).toContain('live_workers=2');
    expect(result.stdout).toContain('deployment looks healthy');
  });

  it('fails when jobs are waiting and no worker is live', async () => {
    const base = await stubPlatform({
      admin: {
        jobs: { queued: 3, running: 0 },
        workers: { live: 0, registered: 1 },
        queue: { oldest_queued_seconds: 900, queued_stuck: 3, healthy: false },
      },
    });
    const result = await run(['scripts/smoke-deploy.mjs'], { BASE_URL: base, ADMIN_TOKEN: 'test-token' });

    expect(result.code).toBe(1);
    expect(result.stderr).toContain('no worker is live');
  });

  it('fails when readiness is red even though liveness is green', async () => {
    const base = await stubPlatform({ ready: 503 });
    const result = await run(['scripts/smoke-deploy.mjs'], { BASE_URL: base });

    expect(result.code).toBe(1);
    expect(result.stderr).toContain('/api/ready answered 503');
  });

  it('refuses to run without a base URL', async () => {
    const result = await run(['scripts/smoke-deploy.mjs'], { BASE_URL: '' });
    expect(result.code).toBe(2);
    expect(result.stderr).toContain('BASE_URL is required');
  });
});
