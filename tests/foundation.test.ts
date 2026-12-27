import { describe, expect, it } from 'vitest';
import { z } from 'zod';
import { makeRoute } from '../server/kernel.js';
import { healthRoute, readyRoute } from '../server/handlers/system.js';
import { projectsRoute } from '../server/handlers/projects.js';
import { createLogger } from '../server/log.js';
import { API_VERSION, contractViolations } from '../server/contracts.js';
import { callRoute } from './fakes/http.js';
import { createFakeRepository, makeDeps, OWNER_A, TEST_CONFIG } from './fakes/repository.js';

/* eslint-disable @typescript-eslint/no-explicit-any */

/** A logger that records records instead of writing them, so log assertions are exact. */
function memoryLogger() {
  const lines: any[] = [];
  const logger = createLogger({ level: 'debug', sink: { write: (line: string) => lines.push(JSON.parse(line)) } });
  return { lines, logger };
}

const PIPELINE_CONFIG = Object.freeze({
  ...TEST_CONFIG,
  providers: { asr: 'whisper', mt: 'madlad', tts: 'chatterbox', separation: 'scnet' },
  pipelineConfigured: true,
});

function build(spec: any, options: { config?: any; repository?: any } = {}) {
  const config = options.config ?? { ...TEST_CONFIG };
  const repository = options.repository ?? createFakeRepository();
  const { deps } = makeDeps({ config, repository });
  const { logger, lines } = memoryLogger();
  return { route: makeRoute(spec, { getConfig: () => config, getDeps: () => deps, logger }), repository, lines, config };
}

describe('liveness and readiness (FND-004)', () => {
  it('serves liveness without authentication and without touching a dependency', async () => {
    const { route, repository } = build(healthRoute);
    const response = await callRoute(route, { method: 'GET' });

    expect(response.statusCode).toBe(200);
    expect(response.json()).toMatchObject({ status: 'ok', service: 'dubbing-ai' });
    expect(typeof response.json().uptimeSeconds).toBe('number');
    // Liveness must not fail because a dependency is down.
    expect(repository.calls.some((call: any) => call.name === 'ping')).toBe(false);
  });

  it('reports 503 with named failing checks when the database is unconfigured', async () => {
    const { route } = build(readyRoute, { config: { ...TEST_CONFIG, databaseConfigured: false } });
    const response = await callRoute(route, { method: 'GET' });

    expect(response.statusCode).toBe(503);
    const body = response.json();
    expect(body.status).toBe('not_ready');
    expect(body.checks.database).toMatchObject({ ok: false, required: true });
    expect(body.checks.database.detail).toContain('SUPABASE_URL');
    expect(response.headers['cache-control']).toBe('no-store');
  });

  it('is ready only when the database and the queue both answer', async () => {
    const repository = createFakeRepository();
    const { route } = build(readyRoute, { repository, config: { ...PIPELINE_CONFIG } });

    const ready = await callRoute(route, { method: 'GET' });
    expect(ready.statusCode).toBe(200);
    expect(ready.json().status).toBe('ready');
    expect(ready.json().checks.queue.ok).toBe(true);

    // A missing jobs table is a blocking failure: the API would accept work nobody can consume.
    const brokenQueue = createFakeRepository();
    brokenQueue.state.queueReady = false;
    const { route: brokenRoute } = build(readyRoute, { repository: brokenQueue });
    const notReady = await callRoute(brokenRoute, { method: 'GET' });
    expect(notReady.statusCode).toBe(503);
    expect(notReady.json().checks.queue).toMatchObject({ ok: false, required: true });
    expect(notReady.json().checks.queue.detail).toContain('jobs table');
  });

  it('reports the pipeline as informational rather than blocking readiness', async () => {
    const { route } = build(readyRoute, { config: { ...TEST_CONFIG, pipelineConfigured: false } });
    const response = await callRoute(route, { method: 'GET' });
    expect(response.json().checks.pipeline).toMatchObject({ ok: false, required: false });
  });

  it('surfaces a database probe failure as an actionable detail', async () => {
    const repository = createFakeRepository();
    repository.state.failPing = true;
    const { route } = build(readyRoute, { repository, config: { ...PIPELINE_CONFIG } });
    const response = await callRoute(route, { method: 'GET' });
    expect(response.statusCode).toBe(503);
    expect(response.json().checks.database.ok).toBe(false);
    expect(response.json().checks.database.detail).toContain('fake');
  });
});

describe('API contract guardrails', () => {
  it('advertises the contract version and both correlation identifiers on every response', async () => {
    const { route } = build(healthRoute);
    const response = await callRoute(route, { method: 'GET' });
    expect(response.headers['x-api-version']).toBe(API_VERSION);
    expect(response.headers['x-request-id']).toBeTruthy();
    expect(response.headers['x-correlation-id']).toBe(response.headers['x-request-id']);
  });

  it('fails loudly instead of shipping a response that breaks its schema', async () => {
    const brokenRoute = {
      methods: ['GET'],
      auth: false,
      response: z.looseObject({ status: z.literal('ok'), required_field: z.string() }),
      async run() {
        return { body: { status: 'ok' } };
      },
    };
    const { logger, lines } = memoryLogger();
    const route = makeRoute(brokenRoute, { getConfig: () => TEST_CONFIG, getDeps: () => makeDeps({}).deps, logger });

    const response = await callRoute(route, { method: 'GET' });
    expect(response.statusCode).toBe(500);
    expect(response.json().error.code).toBe('CONTRACT_VIOLATION');
    expect(response.json().error.details.violations.join(' ')).toContain('required_field');
    expect(lines.some((line) => line.event === 'response.contract_violation')).toBe(true);
  });

  it('reports violations in a stable, readable form', () => {
    const violations = contractViolations(z.looseObject({ ok: z.literal(true) }), { ok: false });
    expect(violations).toHaveLength(1);
    expect(violations[0]).toContain('ok');
  });

  it('validates every registered production route against a contract', async () => {
    const { languagesRoute } = await import('../server/handlers/catalog.js');
    const { subtitlesRoute } = await import('../server/handlers/subtitles.js');
    const { walletRoute } = await import('../server/handlers/wallet.js');
    const { purchasesRoute } = await import('../server/handlers/purchases.js');
    const {
      catalogueRoute: billingCatalogueRoute,
      subscriptionRoute: billingSubscriptionRoute,
      invoicesRoute: billingInvoicesRoute,
      checkoutRoute,
      webhookRoute: billingWebhookRoute,
      sandboxEventRoute: billingSandboxEventRoute,
    } = await import('../server/handlers/billing.js');
    const { billingReportRoute, reconciliationRoute, billingEventsRoute } = await import(
      '../server/handlers/billing-admin.js'
    );
    const { uploadsRoute } = await import('../server/handlers/uploads.js');
    const { systemStatusRoute } = await import('../server/handlers/system.js');

    for (const [name, spec] of Object.entries({
      languagesRoute,
      subtitlesRoute,
      walletRoute,
      purchasesRoute,
      checkoutRoute,
      billingCatalogueRoute,
      billingSubscriptionRoute,
      billingInvoicesRoute,
      billingWebhookRoute,
      billingSandboxEventRoute,
      billingReportRoute,
      reconciliationRoute,
      billingEventsRoute,
      uploadsRoute,
      systemStatusRoute,
      projectsRoute,
      healthRoute,
      readyRoute,
    })) {
      expect((spec as any).response, `${name} must declare a response contract`).toBeTruthy();
    }
  });
});

describe('job correlation (OPS-002)', () => {
  it('enqueues a job carrying the request correlation id and echoes the job id', async () => {
    const { route, repository, lines } = build(projectsRoute, { config: { ...PIPELINE_CONFIG } });
    const response = await callRoute(route, {
      method: 'POST',
      token: 'token-owner-a',
      body: {
        title: 'Launch video',
        target_language: 'hi',
        video_url: 'https://example.com/v.mp4',
        consent_attested: true,
      },
    });

    expect(response.statusCode).toBe(201);
    const correlationHeader = response.headers['x-correlation-id'];
    expect(correlationHeader).toBeTruthy();
    expect(response.headers['x-job-id']).toBe('1');

    const enqueued = repository.calls.find((call: any) => call.name === 'enqueueJob') as any;
    expect(enqueued.args.correlationId).toBe(correlationHeader);
    expect(enqueued.args.ownerEmail).toBe(OWNER_A);
    expect(enqueued.args.payload).toMatchObject({ project_id: 3, target_language: 'hi', source_language: 'en' });

    // The same identifier appears in the structured log, so API and worker logs can be joined.
    const requestLog = lines.find((line) => line.event === 'request.completed');
    expect(requestLog.correlationId).toBe(correlationHeader);
  });

  it('does not pretend a project is queued when the enqueue fails', async () => {
    const repository = createFakeRepository();
    repository.state.failEnqueue = true;
    const { route } = build(projectsRoute, { repository, config: { ...PIPELINE_CONFIG } });

    const response = await callRoute(route, {
      method: 'POST',
      token: 'token-owner-a',
      body: {
        title: 'Launch video',
        target_language: 'hi',
        video_url: 'https://example.com/v.mp4',
        consent_attested: true,
      },
    });

    expect(response.statusCode).toBe(502);
    expect(response.json().error.code).toBe('QUEUE_UNAVAILABLE');
    // The message must be honest about the partial state and tell the operator what to fix.
    expect(response.json().error.message).toContain('could not be queued');
    expect(response.json().error.details.projectId).toBe(3);
  });

  it('refuses to create a job while the pipeline is unconfigured (rule R3)', async () => {
    const { route, repository } = build(projectsRoute);
    const response = await callRoute(route, {
      method: 'POST',
      token: 'token-owner-a',
      body: { title: 'x', target_language: 'hi', video_url: 'https://example.com/v.mp4', consent_attested: true },
    });
    expect(response.statusCode).toBe(503);
    expect(response.json().error.code).toBe('PIPELINE_NOT_CONFIGURED');
    expect(repository.calls.some((call: any) => call.name === 'enqueueJob')).toBe(false);
  });
});

describe('structured logging (OPS-002, rule R4)', () => {
  it('writes one JSON object per line with level, event and timestamp', () => {
    const { logger, lines } = memoryLogger();
    logger.info('request.completed', { status: 200, durationMs: 12 });
    expect(lines).toHaveLength(1);
    expect(lines[0]).toMatchObject({ level: 'info', event: 'request.completed', status: 200, durationMs: 12 });
    expect(typeof lines[0].ts).toBe('string');
    expect(lines[0].service).toBe('dubbing-ai-api');
  });

  it('never writes a secret, a bearer token or a JWT to the log', () => {
    const { logger, lines } = memoryLogger();
    logger.error('auth.failure', {
      authorization: 'Bearer abc.def.ghi',
      serviceRoleKey: 'super-secret-value',
      nested: { api_token: 'tok_live_123', note: 'Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijklmnop' },
    });
    const serialized = JSON.stringify(lines);
    expect(serialized).not.toContain('super-secret-value');
    expect(serialized).not.toContain('tok_live_123');
    expect(serialized).not.toContain('eyJhbGciOiJIUzI1NiJ9');
    expect(lines[0].authorization).toBe('[redacted]');
    expect(lines[0].nested.api_token).toBe('[redacted]');
  });

  it('honours the log level threshold', () => {
    const lines: string[] = [];
    const logger = createLogger({ level: 'warn', sink: { write: (line: string) => lines.push(line) } });
    logger.debug('debug.event', {});
    logger.info('info.event', {});
    logger.warn('warn.event', {});
    expect(lines).toHaveLength(1);
    expect(JSON.parse(lines[0]).event).toBe('warn.event');
  });
});
