import { describe, expect, it } from 'vitest';
import { readdirSync } from 'node:fs';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

/**
 * Phase 11 — API contract tests.
 *
 * Every route the product serves goes through `makeRoute(spec)`. A spec that forgets `methods`, forgets a
 * response schema, or declares a response schema that accepts anything is a contract hole: the generated
 * OpenAPI document and the client then disagree with reality, and a caller finds out at runtime. This test
 * walks `server/handlers` and holds each exported spec to the same shape, so a new endpoint cannot ship
 * without declaring what it accepts and what it returns.
 */
const HANDLERS = join(__dirname, '..', '..', 'server', 'handlers');

type Spec = {
  name?: string;
  methods?: string[];
  response?: { safeParse: (value: unknown) => { success: boolean } };
  run?: unknown;
  auth?: boolean | string;
  summary?: string;
  rateLimit?: unknown;
  // Prometheus text routes declare their media type; JSON routes leave it unset (Phase 17.16).
  contentType?: string;
};

async function loadSpecs(): Promise<{ file: string; name: string; spec: Spec }[]> {
  const files = readdirSync(HANDLERS).filter((name) => name.endsWith('.js'));
  const found: { file: string; name: string; spec: Spec }[] = [];
  for (const file of files) {
    const module = (await import(pathToFileURL(join(HANDLERS, file)).href)) as Record<string, unknown>;
    for (const [name, value] of Object.entries(module)) {
      if (value && typeof value === 'object' && 'methods' in (value as object) && 'run' in (value as object)) {
        found.push({ file, name, spec: value as Spec });
      }
    }
  }
  return found;
}

/**
 * Endpoints that may be called without a session, with the reason each one is safe to expose:
 *
 *   - the health and readiness probes, which a load balancer calls before anyone has signed in (they
 *     report whether a dependency is configured, never a value from it);
 *   - the published catalogue — languages, plans, credit packs, testimonials and the voice list — which a
 *     pricing page has to render for a visitor who has not signed up;
 *   - `billing/catalogue`, the public price list;
 *   - the provider webhook, which is authenticated by the signature Stripe sends, not by a user session.
 */
const PUBLIC_ENDPOINTS = [
  'billing.js#catalogueRoute',
  'billing.js#webhookRoute',
  'catalog.js#creditPacksRoute',
  'catalog.js#languagesRoute',
  'catalog.js#plansRoute',
  'catalog.js#testimonialsRoute',
  'catalog.js#voicesRoute',
  // Prometheus scrape. Anonymous to the kernel because a scraper has no user session; the handler itself
  // requires the METRICS_TOKEN bearer and answers 404 when no token is configured (Phase 17.16).
  'metrics.js#metricsRoute',
  'system.js#healthRoute',
  'system.js#readyRoute',
  'system.js#systemStatusRoute',
].sort();

describe('route contracts', () => {
  it('finds the handler specs at all (a vacuous pass would be worse than a failure)', async () => {
    const specs = await loadSpecs();
    expect(specs.length).toBeGreaterThanOrEqual(30);
  });

  it('declares HTTP methods, a response schema, a run function and an auth mode for every spec', async () => {
    const specs = await loadSpecs();
    for (const { file, name, spec } of specs) {
      const where = `${file}#${name}`;
      expect(Array.isArray(spec.methods), `${where} has no methods`).toBe(true);
      expect(spec.methods?.length, `${where} declares no method`).toBeGreaterThan(0);
      for (const method of spec.methods ?? []) {
        expect(['GET', 'POST', 'PATCH', 'PUT', 'DELETE', 'OPTIONS'], `${where} has method ${method}`).toContain(method);
      }
      expect(typeof spec.run, `${where} has no run`).toBe('function');
      expect(spec.response, `${where} has no response schema`).toBeTruthy();
      expect(typeof spec.response?.safeParse, `${where} response is not a schema`).toBe('function');
      // `true` = a signed-in user is required, `false` = anonymous allowed, `'optional'` = either, and a
      // custom string is a policy name. Anything else means the handler author and the kernel disagree.
      const auth = spec.auth ?? true;
      expect(
        typeof auth === 'string' || typeof auth === 'boolean',
        `${where} auth=${String(auth)}`,
      ).toBe(true);
      if (typeof auth === 'string') {
        expect(['optional', 'public', 'required', 'none', 'webhook', 'platform_admin'], `${where} auth=${auth}`).toContain(auth);
      }
    }
  });

  it('rejects a body the contract does not describe instead of accepting anything', async () => {
    // Four responses are open maps on purpose: the admin billing reports and the sandbox event echo return
    // provider-shaped documents whose keys come from Stripe, not from us. Listing them here means a *new*
    // loose schema fails this test until somebody writes down why it has to be loose.
    const openMaps = new Set([
      'billing-admin.js#billingReportRoute',
      'billing-admin.js#reconciliationRoute',
      'billing-admin.js#billingEventsRoute',
      'billing.js#sandboxEventRoute',
    ]);
    const specs = await loadSpecs();
    const loose: string[] = [];
    for (const { file, name, spec } of specs) {
      const id = `${file}#${name}`;
      const parsed = spec.response?.safeParse({ __unknown: true });
      // A schema that accepts an object with a key it never declares is not a schema.
      if (parsed?.success && !openMaps.has(id)) loose.push(id);
      if (openMaps.has(id)) expect(parsed?.success, `${id} is no longer an open map; remove it from the list`).toBe(true);
    }
    expect(loose, `these response schemas accept undeclared shapes: ${loose.join(', ')}`).toEqual([]);
  });

  it('never accepts a primitive or undefined where an object is promised', async () => {
    const specs = await loadSpecs();
    const offenders: string[] = [];
    for (const { file, name, spec } of specs) {
      // A text route declares its own content type and answers with a string on purpose (Prometheus
      // exposition, Phase 17.16). It is exempt from the object rule and nothing else is.
      if (spec.contentType && spec.contentType.startsWith('text/')) continue;
      // An empty array is a legitimate list response, so it is not in this list.
      for (const bad of [undefined, null, 42, 'text']) {
        if (spec.response?.safeParse(bad).success) offenders.push(`${file}#${name} accepted ${String(bad)}`);
      }
    }
    expect(offenders).toEqual([]);
  });

  it('declares no duplicate method on a single spec', async () => {
    const specs = await loadSpecs();
    for (const { file, name, spec } of specs) {
      const methods = spec.methods ?? [];
      expect(new Set(methods).size, `${file}#${name} repeats a method`).toBe(methods.length);
    }
  });

  it('serves anonymously only from the endpoints that were reviewed as public', async () => {
    // `auth: false` skips authentication in the kernel. Any new one is a deliberate decision, so it must be
    // added here — the list is the review record, and a missing entry fails the build.
    const reviewedPublic = new Set<string>();
    const specs = await loadSpecs();
    for (const { file, name, spec } of specs) {
      if (spec.auth === false) reviewedPublic.add(`${file}#${name}`);
    }
    expect([...reviewedPublic].sort()).toEqual(PUBLIC_ENDPOINTS);
  });
});
