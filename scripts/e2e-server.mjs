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
import { translationRoute, translationRequestRoute, translationRegenerateRoute } from '../server/handlers/translations.js';
import { uploadsRoute, uploadCompleteRoute } from '../server/handlers/uploads.js';
import { voiceRoute, voiceRequestRoute, voiceRegenerateRoute, voiceCapabilitiesRoute, pronunciationRoute } from '../server/handlers/voice.js';
import { workspaceProjectsRoute, workspaceProjectRoute, workspaceSubtitlesRoute, workspaceExportsRoute, projectCompleteRoute, mediaRoute, signedUrlRoute } from '../server/handlers/workspace-projects.js';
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
  billingConfigured: false,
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
  ['/api/workspace/project', workspaceProjectRoute, {}],
  ['/api/workspace/subtitles', workspaceSubtitlesRoute, {}],
  ['/api/workspace/exports', workspaceExportsRoute, {}],
  ['/api/workspace/project-complete', projectCompleteRoute, {}],
  ['/api/workspace/media', mediaRoute, {}],
  ['/api/workspace/media/signed-url', signedUrlRoute, {}],
  ['/api/workspace/transcript', transcriptRoute, {}],
  ['/api/workspace/transcript/regenerate', transcriptRegenerateRoute, {}],
  ['/api/workspace/translations', translationRoute, {}],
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
