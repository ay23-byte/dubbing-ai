#!/usr/bin/env node
/**
 * Browser-test server (P09).
 *
 * One process serves the built SPA, the real API handlers and the minimum of Supabase's auth
 * contract that `@supabase/supabase-js` speaks, so Playwright can register, sign in and call the API
 * without any network access.
 *
 * What is real: the route kernel, every handler, all request/response contracts, CORS and auth
 * verification, the tenancy/project repository logic and the SQL store (PGlite applies every
 * migration). What is substituted, and labelled as such: the Supabase auth/storage/repository
 * transport (an in-process shim over PGlite and the repository fake used by the API tests) and all AI
 * providers, which are absent — so dubbing requests end in the honest "provider not configured"
 * state that the UI must show rather than a fabricated result.
 *
 * Usage: node scripts/e2e-server.mjs  (PORT=8788, serves ./dist)
 */
import { createServer } from 'node:http';
import { createHmac, randomUUID, timingSafeEqual } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { existsSync } from 'node:fs';
import { dirname, extname, join, normalize } from 'node:path';
import { fileURLToPath } from 'node:url';
import { PGlite } from '@electric-sql/pglite';
import { migrate } from './db-migrate.mjs';
import { dubJobsRoute } from '../server/handlers/dub-jobs.js';
import { createPostgresStore } from '../server/store-postgres.js';
import { createFakeRepository } from '../tests/fakes/repository.js';
import { makeRoute } from '../server/kernel.js';
import { projectsRoute } from '../server/handlers/projects.js';
import { subtitlesRoute } from '../server/handlers/subtitles.js';
import { walletRoute } from '../server/handlers/wallet.js';
import { purchasesRoute } from '../server/handlers/purchases.js';
import { languagesRoute, plansRoute, voicesRoute, creditPacksRoute, testimonialsRoute } from '../server/handlers/catalog.js';
import { systemStatusRoute, healthRoute, readyRoute } from '../server/handlers/system.js';
import { transcriptRoute, transcriptRegenerateRoute } from '../server/handlers/transcripts.js';
import { translationRoute, translationRequestRoute, translationRegenerateRoute, translationHistoryRoute } from '../server/handlers/translations.js';
import { uploadsRoute, uploadCompleteRoute } from '../server/handlers/uploads.js';
import { voiceRoute, voiceRequestRoute, voiceRegenerateRoute, voiceCapabilitiesRoute, pronunciationRoute } from '../server/handlers/voice.js';
import { workspaceProjectsRoute, workspaceProjectRoute, workspaceSubtitlesRoute, workspaceExportsRoute, projectCompleteRoute, mediaRoute, signedUrlRoute } from '../server/handlers/workspace-projects.js';
import {
  catalogueRoute as billingCatalogueRoute,
  subscriptionRoute as billingSubscriptionRoute,
  invoicesRoute as billingInvoicesRoute,
  checkoutRoute as billingCheckoutRoute,
  webhookRoute as billingWebhookRoute,
  sandboxEventRoute as billingSandboxEventRoute,
} from '../server/handlers/billing.js';
import { billingReportRoute, reconciliationRoute } from '../server/handlers/billing-admin.js';
import { adminHealthRoute, adminUsageRoute } from '../server/handlers/admin-health.js';
import { createSandboxProvider } from '../server/billing/provider.js';
import { workspacesRoute, workspaceRoute, membersRoute, invitesRoute, auditRoute, accountRoute, sessionRoute } from '../server/handlers/workspaces.js';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const PORT = Number(process.env.PORT ?? 8788);
const HOST = process.env.HOST ?? '0.0.0.0';
const ORIGIN = `http://127.0.0.1:${PORT}`;
const JWT_SECRET = 'e2e-jwt-secret-not-a-real-key';
const ISSUER = `${ORIGIN}/auth/v1`;

const db = new PGlite();
await migrate({ query: (sql, params) => db.query(sql, params), exec: (sql) => db.exec(sql) });

const store = createPostgresStore({ query: (sql, params) => db.query(sql, params) });
const repository = createFakeRepository();

/**
 * The shared repository fake predates the plan/pack contracts; the harness supplies schema-valid
 * catalogue rows so pages that read them see real shapes (the alternative — loosening the contract
 * check — would hide genuine violations from the browser tests).
 */
repository.listPlans = async () => [
  { id: 1, name: 'Starter', price_monthly: 19, credits_per_month: 60, features: [] },
  { id: 2, name: 'Studio', price_monthly: 49, credits_per_month: 180, features: [] },
];
repository.listCreditPacks = async () => [
  { id: 1, name: 'Pack 60', minutes: 60, price: 29 },
  { id: 2, name: 'Pack 200', minutes: 200, price: 79 },
];

// --- Supabase auth shim -------------------------------------------------------------------------
const users = new Map(); // email -> { id, password }

function b64(value) {
  return Buffer.from(typeof value === 'string' ? value : JSON.stringify(value)).toString('base64url');
}

function sign(user) {
  const now = Math.floor(Date.now() / 1000);
  const header = b64({ alg: 'HS256', typ: 'JWT' });
  const payload = b64({
    sub: user.id,
    email: user.email,
    role: 'authenticated',
    aud: 'authenticated',
    iss: ISSUER,
    iat: now,
    exp: now + 3600,
    session_id: randomUUID(),
  });
  const signature = createHmac('sha256', JWT_SECRET).update(`${header}.${payload}`).digest('base64url');
  return `${header}.${payload}.${signature}`;
}

/** Local HS256 verification: signature, iss, aud and exp — no network, no trust in the payload alone. */
function verifyJwt(token) {
  if (typeof token !== 'string') return null;
  const parts = token.split('.');
  if (parts.length !== 3) return null;
  const [header, payload, signature] = parts;
  const expected = createHmac('sha256', JWT_SECRET).update(`${header}.${payload}`).digest('base64url');
  if (expected.length !== signature.length || !timingSafeEqual(Buffer.from(expected), Buffer.from(signature))) return null;
  let claims;
  try {
    claims = JSON.parse(Buffer.from(payload, 'base64url').toString('utf8'));
  } catch {
    return null;
  }
  const now = Math.floor(Date.now() / 1000);
  if (claims.iss !== ISSUER || claims.aud !== 'authenticated') return null;
  if (typeof claims.exp !== 'number' || claims.exp <= now) return null;
  const user = [...users.values()].find((candidate) => candidate.id === claims.sub);
  if (!user) return null;
  return { id: user.id, email: claims.email ?? user.email };
}

function session(user) {
  const now = Math.floor(Date.now() / 1000);
  return {
    access_token: sign(user),
    token_type: 'bearer',
    expires_in: 3600,
    expires_at: now + 3600,
    refresh_token: `refresh-${user.id}`,
    user: {
      id: user.id,
      aud: 'authenticated',
      role: 'authenticated',
      email: user.email,
      email_confirmed_at: new Date().toISOString(),
      app_metadata: { provider: 'email' },
      user_metadata: {},
      created_at: new Date().toISOString(),
    },
  };
}

async function createUser(email, password) {
  const existing = users.get(email);
  if (existing) return { error: { message: 'User already registered', status: 422 } };
  const id = randomUUID();
  await db.query('insert into auth.users (id, email) values ($1, $2) on conflict (id) do nothing', [id, email]);
  await db.query(
    `insert into profiles (id, email, display_name) values ($1, $2, $3)
     on conflict (id) do update set email = excluded.email`,
    [id, email, email.split('@')[0]],
  );
  users.set(email, { id, email, password });
  return { user: { id, email } };
}

async function readBody(req) {
  const chunks = [];
  let size = 0;
  for await (const chunk of req) {
    size += chunk.length;
    if (size > 1_000_000) throw new Error('body too large');
    chunks.push(chunk);
  }
  if (chunks.length === 0) return undefined;
  try {
    return JSON.parse(Buffer.concat(chunks).toString('utf8'));
  } catch {
    return undefined;
  }
}

function json(res, status, body) {
  const payload = JSON.stringify(body);
  res.writeHead(status, { 'content-type': 'application/json', 'content-length': Buffer.byteLength(payload) });
  res.end(payload);
}

async function handleAuth(req, res, url) {
  if (url.pathname === '/auth/v1/settings') return json(res, 200, { external: {}, disable_signup: false, mailer_autoconfirm: true });
  if (url.pathname === '/auth/v1/signup' && req.method === 'POST') {
    const body = await readBody(req);
    if (!body?.email || !body?.password) return json(res, 422, { message: 'email and password are required' });
    const created = await createUser(body.email, body.password);
    if (created.error) return json(res, created.error.status, { message: created.error.message });
    return json(res, 200, session(created.user));
  }
  if (url.pathname === '/auth/v1/token' && req.method === 'POST') {
    const body = await readBody(req);
    const record = users.get(body?.email);
    if (!record || record.password !== body?.password) {
      return json(res, 400, { error: 'invalid_grant', error_description: 'Invalid login credentials' });
    }
    return json(res, 200, session(record));
  }
  if (url.pathname === '/auth/v1/user' && req.method === 'GET') {
    const claims = verifyJwt((req.headers.authorization ?? '').replace(/^Bearer\s+/i, ''));
    const found = claims ? users.get(claims.email) : null;
    if (!found) return json(res, 401, { message: 'invalid token' });
    return json(res, 200, session(found).user);
  }
  if (url.pathname === '/auth/v1/logout') {
    res.writeHead(204);
    return res.end();
  }
  return json(res, 404, { message: `no auth route ${url.pathname}` });
}

// --- API routes ----------------------------------------------------------------------------------
const CONFIG = {
  allowedOrigins: [ORIGIN],
  supabaseUrl: ORIGIN,
  serviceRoleKey: 'e2e-service-role',
  anonKey: 'e2e-anon-key',
  jwtSecret: JWT_SECRET,
  databaseUrl: 'pglite://memory',
  authConfigured: true,
  databaseConfigured: true,
  tenancyConfigured: true,
  storageConfigured: true,
  billingConfigured: true,
  billingMode: 'sandbox',
  billingLiveApproved: false,
  sandboxWebhookSecret: 'e2e-sandbox-webhook-secret',
  adminEmails: ['a@example.com'],
  resendConfigured: false,
  providers: { asr: '', mt: '', tts: '', separation: '' },
  pipelineConfigured: false,
  spendCapUsd: 0,
  maxConcurrentJobsPerUser: 2,
};

const deps = {
  repository,
  store,
  storage: {
    createSignedUpload: async () => ({ signedUrl: `${ORIGIN}/storage/upload`, token: 'e2e' }),
    getPublicUrl: (path) => `${ORIGIN}/storage/${path}`,
    createSignedUrl: async (path) => `${ORIGIN}/storage/${path}`,
    remove: async () => undefined,
    download: async () => Buffer.from(''),
  },
  /** Same signature/issuer/expiry checks the production verifier performs, against the shim's key. */
  billingProvider: createSandboxProvider({ secret: 'e2e-sandbox-webhook-secret' }),
  verifyToken: async (token) => verifyJwt(token),
};

/**
 * URL → handler spec. This is the same table `api/**` expresses through its file layout; keeping it
 * here lets the harness mount the real handlers with harness dependencies instead of the production
 * Supabase transport.
 */
const ROUTES = [
  ['/api/health', healthRoute, { auth: false }],
  ['/api/ready', readyRoute, { auth: false }],
  ['/api/system/status', systemStatusRoute, { auth: false }],
  ['/api/languages', languagesRoute, { auth: false }],
  ['/api/plans', plansRoute, { auth: false }],
  ['/api/credit-packs', creditPacksRoute, { auth: false }],
  ['/api/testimonials', testimonialsRoute, { auth: false }],
  ['/api/voices', voicesRoute, { auth: false }],
  ['/api/projects', projectsRoute, {}],
  ['/api/subtitles', subtitlesRoute, {}],
  ['/api/wallet', walletRoute, {}],
  ['/api/purchases', purchasesRoute, {}],
  ['/api/workspace/projects', workspaceProjectsRoute, {}],
  ['/api/workspace/jobs', dubJobsRoute, {}],
  ['/api/workspace/project', workspaceProjectRoute, {}],
  ['/api/workspace/subtitles', workspaceSubtitlesRoute, {}],
  ['/api/workspace/exports', workspaceExportsRoute, {}],
  ['/api/workspace/project-complete', projectCompleteRoute, {}],
  ['/api/workspace/media', mediaRoute, {}],
  ['/api/workspace/media/signed-url', signedUrlRoute, {}],
  ['/api/media/signed-url', signedUrlRoute, {}],
  ['/api/workspace/transcript', transcriptRoute, {}],
  ['/api/workspace/transcript/regenerate', transcriptRegenerateRoute, {}],
  ['/api/workspace/translations', translationRoute, {}],
  ['/api/workspace/translations/history', translationHistoryRoute, {}],
  ['/api/workspace/translations/request', translationRequestRoute, {}],
  ['/api/workspace/translations/regenerate', translationRegenerateRoute, {}],
  ['/api/workspace/voice', voiceRoute, {}],
  ['/api/workspace/voice/request', voiceRequestRoute, {}],
  ['/api/workspace/voice/regenerate', voiceRegenerateRoute, {}],
  ['/api/workspace/voice/capabilities', voiceCapabilitiesRoute, {}],
  ['/api/workspace/voice/pronunciation', pronunciationRoute, {}],
  ['/api/media/uploads', uploadsRoute, {}],
  ['/api/media/uploads/complete', uploadCompleteRoute, {}],
  ['/api/workspaces', workspacesRoute, {}],
  ['/api/workspace', workspaceRoute, {}],
  ['/api/workspace/members', membersRoute, {}],
  ['/api/workspace/invites', invitesRoute, {}],
  ['/api/workspace/audit-logs', auditRoute, {}],
  ['/api/account', accountRoute, {}],
  ['/api/billing/catalogue', billingCatalogueRoute, { auth: false }],
  ['/api/billing/subscription', billingSubscriptionRoute, {}],
  ['/api/billing/invoices', billingInvoicesRoute, {}],
  ['/api/billing/checkout', billingCheckoutRoute, {}],
  ['/api/billing/webhook', billingWebhookRoute, { auth: false }],
  ['/api/billing/sandbox-events', billingSandboxEventRoute, {}],
  ['/api/admin/billing-report', billingReportRoute, {}],
  ['/api/admin/reconciliation', reconciliationRoute, {}],
  ['/api/admin/health', adminHealthRoute, {}],
  ['/api/admin/usage', adminUsageRoute, {}],
  ['/api/auth/session', sessionRoute, {}],
];

// Longest prefix first so `/api/workspace/transcript/regenerate` wins over `/api/workspace/transcript`.
const MOUNTED = ROUTES.map(([path, spec]) => [
  path,
  makeRoute(spec, { getConfig: () => CONFIG, getDeps: () => deps }),
]).sort((a, b) => b[0].length - a[0].length);

function routeFor(pathname) {
  const match = MOUNTED.find(([path]) => pathname === path);
  return match ? match[1] : null;
}

/**
 * Fixture seeding for browser tests (`E2E_SEED=1` only).
 *
 * The pipeline needs ASR/MT/TTS providers, which this harness does not have, so a browser test can
 * never *produce* segments. Instead it seeds what a completed run would have stored — with the real
 * tables, constraints and provenance columns — and the specs then edit those rows through the real
 * API. Nothing here writes UI state: the page reads it back over HTTP.
 */
async function seedFixture() {
  const email = 'a@example.com';
  const projectId = 1;
  const owner = (await db.query('select id from auth.users where email = $1', [email])).rows[0].id;
  const existing = await db.query('select id from workspaces where slug = $1', ['ws-browser-test']);
  const workspace =
    existing.rows[0]?.id ??
    (
      await db.query('select (app.create_workspace($1::uuid, $2, $3, $4)).id as workspace', [
        owner,
        'Browser test workspace',
        'ws-browser-test',
        'seed',
      ])
    ).rows[0].workspace;
  await db.query(
    `insert into projects (id, workspace_id, created_by, title, target_language, source_language, consent_attested)
     values ($1, $2, $3, 'Seeded project', 'hi', 'en', true)
     on conflict (id) do update set workspace_id = excluded.workspace_id, title = excluded.title`,
    [projectId, workspace, owner],
  );
  await db.query(`delete from translation_segments where project_id = $1`, [projectId]);
  await db.query(`delete from transcript_segments where project_id = $1`, [projectId]);
  await db.query(`delete from transcription_runs where project_id = $1`, [projectId]);
  await db.query(`delete from translation_runs where project_id = $1`, [projectId]);
  await db.query(`delete from subtitles where project_id = $1`, [projectId]);

  const run = await db.query(
    `insert into transcription_runs (project_id, status, provider, model, language, chunks, segment_count, word_count)
     values ($1, 'succeeded', 'fixture-asr', 'fixture-v1', 'en', 1, 3, 18) returning id`,
    [projectId],
  );
  const lines = [
    [0, 0, 2000, 'Welcome to the studio.'],
    [1, 2000, 4500, 'This line is translated and editable.'],
    [2, 4500, 7000, 'The timeline follows the player clock.'],
  ];
  for (const [sequence, startMs, endMs, text] of lines) {
    await db.query(
      `insert into transcript_segments (project_id, sequence, start_ms, end_ms, text, language, words, source)
       values ($1, $2, $3, $4, $5, 'en', '[]'::jsonb, 'asr')`,
      [projectId, sequence, startMs, endMs, text],
    );
  }
  const translationRun = await db.query(
    `insert into translation_runs
       (project_id, status, source_language, target_language, tone, segment_count, translated_count,
        flagged_count, error_count, batches, chars_in, chars_out, requests, retries, cost_status, price,
        quality, attempts, provider, model)
     values ($1, 'succeeded', 'en', 'hi', 'neutral', 3, 3, 0, 0, 1, 82, 96, 1, 0, 'unknown', '{}'::jsonb,
             '{}'::jsonb, '[]'::jsonb, 'fixture-mt', 'fixture-v1')
     returning id`,
    [projectId],
  );
  const segments = await db.query(
    'select id, sequence, start_ms, end_ms, text from transcript_segments where project_id = $1 order by sequence',
    [projectId],
  );
  const hindi = [
    'स्टूडियो में आपका स्वागत है।',
    'यह पंक्ति अनुवादित और संपादन योग्य है।',
    'टाइमलाइन प्लेयर घड़ी के साथ चलती है।',
  ];
  for (const segment of segments.rows) {
    const text = hindi[segment.sequence] ?? segment.text;
    await db.query(
      `insert into translation_segments
         (project_id, transcript_segment_id, language, text, status, flags, qa)
       values ($1, $2, 'hi', $3, 'machine', '[]'::jsonb, '{}'::jsonb)`,
      [projectId, segment.id, text],
    );
    await db.query(
      `insert into subtitles (project_id, sequence, start_ms, end_ms, language, source_text, translated_text)
       values ($1, $2, $3, $4, 'hi', $5, $6)`,
      [projectId, segment.sequence, segment.start_ms, segment.end_ms, segment.text, text],
    );
  }
  // A paid subscription and its invoice, so the billing panel reads real rows rather than an empty shell.
  await db.query(
    `insert into subscriptions
       (workspace_id, plan_code, status, provider, provider_customer_id, provider_subscription_id,
        current_period_start, current_period_end, billing_cycle)
     values ($1, 'creator', 'active', 'stripe_sandbox', 'cus_e2e', 'sub_e2e', now(), now() + interval '30 days', 'monthly')
     on conflict (workspace_id) do update set plan_code = 'creator', status = 'active'`,
    [workspace],
  );
  await db.query(
    `insert into invoices
       (workspace_id, provider, provider_invoice_id, status, amount_due_cents, amount_paid_cents, currency, paid_at)
     values ($1, 'stripe_sandbox', 'in_e2e_creator', 'paid', 1900, 1900, 'usd', now())
     on conflict (provider, provider_invoice_id) do nothing`,
    [workspace],
  );
  await db.query(
    `insert into credit_ledger (workspace_id, delta_minutes, reason, reference_type, reference_id, note)
     values ($1, 300, 'subscription_grant', 'invoice', 'in_e2e_creator', 'creator allowance')
     on conflict (workspace_id, reason, reference_id)
       where reason in ('subscription_grant', 'pack_purchase', 'signup_grant') do nothing`,
    [workspace],
  );

  return {
    projectId,
    workspace,
    transcriptionRun: run.rows[0].id,
    translationRun: translationRun.rows[0].id,
    segments: segments.rows.length,
  };
}

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.webmanifest': 'application/manifest+json',
  '.woff2': 'font/woff2',
};

const server = createServer(async (req, res) => {
  const url = new URL(req.url ?? '/', ORIGIN);
  try {
    if (url.pathname.startsWith('/auth/v1')) return await handleAuth(req, res, url);

    if (url.pathname === '/api/__e2e/seed' && process.env.E2E_SEED === '1') {
      return json(res, 200, await seedFixture());
    }

    if (url.pathname.startsWith('/api/')) {
      const route = routeFor(url.pathname);
      if (!route) return json(res, 404, { error: { code: 'NOT_FOUND', message: 'no route' } });
      // The kernel reads config and deps from these accessors, exactly as the platform does.
      const patched = Object.assign(req, { query: Object.fromEntries(url.searchParams) });
      return await route(patched, res, { getConfig: () => CONFIG, getDeps: () => deps });
    }

    // Static SPA
    const relative = normalize(url.pathname).replace(/^\/+/, '');
    const candidate = join(ROOT, 'dist', relative || 'index.html');
    const file = existsSync(candidate) && relative.includes('.') ? candidate : join(ROOT, 'dist', 'index.html');
    const body = await readFile(file);
    res.writeHead(200, { 'content-type': MIME[extname(file)] ?? 'application/octet-stream' });
    res.end(body);
  } catch (error) {
    json(res, 500, { error: { code: 'E2E_SERVER_ERROR', message: error instanceof Error ? error.message : 'failed' } });
  }
});

server.listen(PORT, HOST, () => {
  console.log(`[e2e] serving dist + api + auth shim on ${ORIGIN}`);
});
