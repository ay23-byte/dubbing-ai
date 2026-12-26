import { describe, expect, it } from 'vitest';
import { makeRoute } from '../../server/kernel.js';
import { projectsRoute } from '../../server/handlers/projects.js';
import { languagesRoute } from '../../server/handlers/catalog.js';
import { systemStatusRoute } from '../../server/handlers/system.js';
import { ConfigError } from '../../server/config.js';
import { callRoute } from '../fakes/http.js';
import { createFakeRepository, makeDeps, TEST_CONFIG } from '../fakes/repository.js';

/* eslint-disable @typescript-eslint/no-explicit-any */

const ALLOWED_ORIGIN = 'https://app.example.com';
const TOKEN_A = 'token-owner-a';

function build(spec: any, config: any = { ...TEST_CONFIG }) {
  const { deps } = makeDeps({ config, repository: createFakeRepository() });
  return makeRoute(spec, { getConfig: () => config, getDeps: () => deps });
}

describe('CORS allow-list (SEC-001)', () => {
  it('echoes only allow-listed origins and never uses a wildcard', async () => {
    const route = build(systemStatusRoute);
    const response = await callRoute(route, { origin: ALLOWED_ORIGIN });
    expect(response.getHeader('access-control-allow-origin')).toBe(ALLOWED_ORIGIN);
    expect(response.getHeader('access-control-allow-origin')).not.toBe('*');
    expect(response.getHeader('vary')).toContain('Origin');
  });

  it('sends no CORS headers to an unknown origin', async () => {
    const route = build(systemStatusRoute);
    const response = await callRoute(route, { origin: 'https://evil.example.net' });
    expect(response.getHeader('access-control-allow-origin')).toBeUndefined();
  });

  it('answers preflight with 204 and the allowed method list when the origin is trusted', async () => {
    const route = build(projectsRoute);
    const response = await callRoute(route, { method: 'OPTIONS', origin: ALLOWED_ORIGIN });
    expect(response.statusCode).toBe(204);
    expect(response.getHeader('access-control-allow-origin')).toBe(ALLOWED_ORIGIN);
    expect(response.getHeader('allow')).toContain('GET');
  });

  it('rejects methods a route does not implement, with an Allow header', async () => {
    const route = build(languagesRoute);
    const response = await callRoute(route, { method: 'POST', token: TOKEN_A });
    expect(response.statusCode).toBe(405);
    expect(response.getHeader('allow')).toBe('GET');
  });
});

describe('security headers (SEC-010)', () => {
  it('sets a locked-down CSP, nosniff, frame denial and no-referrer on every response', async () => {
    const route = build(systemStatusRoute);
    const response = await callRoute(route);
    expect(response.getHeader('content-security-policy')).toContain("default-src 'none'");
    expect(response.getHeader('content-security-policy')).toContain("frame-ancestors 'none'");
    expect(response.getHeader('x-content-type-options')).toBe('nosniff');
    expect(response.getHeader('x-frame-options')).toBe('DENY');
    expect(response.getHeader('referrer-policy')).toBe('no-referrer');
    expect(response.getHeader('strict-transport-security')).toContain('max-age=');
  });

  it('marks authenticated data as non-cacheable', async () => {
    const route = build(projectsRoute);
    const response = await callRoute(route, { method: 'GET', token: TOKEN_A });
    expect(response.statusCode).toBe(200);
    expect(response.getHeader('cache-control')).toBe('no-store');
  });

  it('exposes a correlation id on every response', async () => {
    const route = build(systemStatusRoute);
    const response = await callRoute(route, { headers: { 'x-request-id': 'req-abc.123' } });
    expect(response.getHeader('x-request-id')).toBe('req-abc.123');
  });
});

describe('input validation (SEC-006)', () => {
  it('rejects malformed JSON', async () => {
    const route = build(projectsRoute);
    const response = await callRoute(route, { method: 'POST', token: TOKEN_A, body: '{not json' });
    expect(response.statusCode).toBe(400);
    expect(response.json().error.code).toBe('BAD_REQUEST');
  });

  it('rejects oversized bodies before any downstream work', async () => {
    const route = build(projectsRoute);
    const huge = JSON.stringify({ title: 'x'.repeat(300 * 1024) });
    const response = await callRoute(route, { method: 'POST', token: TOKEN_A, body: huge });
    expect(response.statusCode).toBe(413);
  });

  it('rejects a non-numeric resource id', async () => {
    const route = build(projectsRoute);
    const response = await callRoute(route, {
      method: 'GET',
      token: TOKEN_A,
      query: { id: '1 OR 1=1' },
    });
    expect(response.statusCode).toBe(400);
  });

  it('rejects an unknown list filter rather than ignoring it', async () => {
    const route = build(projectsRoute);
    const response = await callRoute(route, { method: 'GET', token: TOKEN_A, query: { owner: 'anyone' } });
    expect(response.statusCode).toBe(400);
  });

  it('rejects an unsupported status filter value', async () => {
    const route = build(projectsRoute);
    const response = await callRoute(route, { method: 'GET', token: TOKEN_A, query: { status: 'weird' } });
    expect(response.statusCode).toBe(400);
  });
});

describe('configuration failures are explicit, not silent (FND-004)', () => {
  it('returns 500 CONFIG_INVALID with the problems listed when the config is rejected', async () => {
    const route = makeRoute(systemStatusRoute, {
      getConfig: () => {
        throw new ConfigError(['ALLOWED_ORIGINS may not contain "*" — credentials are sent to this API (SEC-001).']);
      },
      getDeps: () => ({}),
    });
    const response = await callRoute(route);
    expect(response.statusCode).toBe(500);
    const body = response.json();
    expect(body.error.code).toBe('CONFIG_INVALID');
    expect(body.error.details[0]).toContain('ALLOWED_ORIGINS');
  });
});
