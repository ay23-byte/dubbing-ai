#!/usr/bin/env node
/**
 * Post-deploy smoke test (Phase 12).
 *
 * `node scripts/smoke-deploy.mjs` with BASE_URL (and optionally ADMIN_TOKEN) in the environment.
 *
 * A deploy is not finished when `kubectl rollout status` returns: that only says the pods started. This
 * script asks the platform the same questions a user's first request would, and fails the pipeline when
 * the answers are wrong:
 *
 *   1. `/api/health` — the process is alive;
 *   2. `/api/ready`  — it can reach the database (readiness, not liveness);
 *   3. `/api/admin/health` (when a token is provided) — a *worker* is alive and the queue is draining.
 *
 * Step 3 is the one that catches the classic failure: a green API with no worker, where every upload is
 * accepted and nothing is ever rendered.
 */
const base = (process.env.BASE_URL ?? '').replace(/\/$/, '');
const token = process.env.ADMIN_TOKEN ?? '';

if (!base) {
  process.stderr.write('[smoke] BASE_URL is required\n');
  process.exit(2);
}

async function get(path, headers = {}) {
  const response = await fetch(`${base}${path}`, { headers, signal: AbortSignal.timeout(15_000) });
  const text = await response.text();
  let body = null;
  try {
    body = JSON.parse(text);
  } catch {
    body = text;
  }
  return { status: response.status, body };
}

const failures = [];

const health = await get('/api/health');
if (health.status !== 200 || health.body?.status !== 'ok') {
  failures.push(`/api/health answered ${health.status}: ${JSON.stringify(health.body)}`);
} else {
  process.stdout.write(`[smoke] health ok (version ${health.body.version ?? 'unknown'})\n`);
}

const ready = await get('/api/ready');
if (ready.status !== 200) {
  failures.push(`/api/ready answered ${ready.status}: ${JSON.stringify(ready.body)}`);
} else {
  process.stdout.write('[smoke] ready ok\n');
}

if (token) {
  const admin = await get('/api/admin/health', { Authorization: `Bearer ${token}` });
  if (admin.status !== 200) {
    failures.push(`/api/admin/health answered ${admin.status}: ${JSON.stringify(admin.body)}`);
  } else {
    const { jobs, workers, queue } = admin.body;
    process.stdout.write(
      `[smoke] queued=${jobs.queued} running=${jobs.running} live_workers=${workers.live} oldest=${queue.oldest_queued_seconds}s\n`,
    );
    if (workers.live === 0 && jobs.queued + jobs.running > 0) {
      failures.push('jobs are waiting and no worker is live — the deployment accepted work it cannot do');
    }
  }
} else {
  process.stdout.write('[smoke] ADMIN_TOKEN not set: skipped the worker/queue assertion\n');
}

if (failures.length) {
  for (const failure of failures) process.stderr.write(`[smoke] failed: ${failure}\n`);
  process.exit(1);
}
process.stdout.write('[smoke] deployment looks healthy\n');
