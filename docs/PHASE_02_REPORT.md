# PHASE 02 — AUTHENTICATION, AUTHORIZATION & DATA SECURITY

Owner: engineering · Branch `arena/501947aa-dubbing-ai` · Scope: Supabase Auth integration,
workspaces and roles, RLS, private storage, deletion workflows, audit/rate-limit/CORS, and 22
versioned entities. Everything below was executed in this workspace on 2026-12-26.

> Rule followed throughout: **no security policy was disabled, weakened or bypassed to make a check
> pass.** Where a control could not be exercised against a hosted service, that is stated in §7
> rather than papered over.

---

## 1. What was built

| Area | Artefact |
|---|---|
| Schema (22 entities + infra) | `db/migrations/0001…0007` (~1 900 lines of SQL) |
| Migration runner | `scripts/db-migrate.mjs` (`npm run db:migrate`, `:postgres`, `:check`) |
| Token verification | `server/jwt.js` (HS256 + JWKS/RS256, expiry/audience/issuer/alg checks) |
| Tenancy & roles | `server/tenancy.js`, `server/store-postgres.js` |
| Invitations | `server/invites.js` (256-bit token, SHA-256 at rest, single use, address-matched) |
| Private storage | `server/storage.js`, `db/migrations/0006_storage_private.sql` |
| Endpoints | `server/handlers/workspaces.js`, `server/handlers/workspace-projects.js` + 12 `api/**` routes |
| Client flows | `src/lib/auth.ts` (register, sign-in, magic link, reset, password update, sign-out, session), `src/components/SignInPanel.tsx` |
| Tests | `tests/db/*` (40), `tests/api-tenancy.test.ts` (27), `tests/security/tokens.test.ts` (15), `tests/storage.test.ts` (5) = 87 new tests |
| Docs | `docs/DATA_MODEL.md`, this report, updated `SECURITY.md`, `API_CONTRACT.md`, `IMPLEMENTATION_LEDGER.md` |

## 2. Executed evidence

### 2.1 Fresh database installation from an empty server

```
$ npm run db:migrate
applied 0001_identity_and_tenancy.sql
applied 0002_projects_and_media.sql
applied 0003_dubbing_jobs.sql
applied 0004_billing_and_usage.sql
applied 0005_workspace_operations.sql
applied 0006_storage_private.sql
applied 0007_service_grants.sql
schema is at 7 migrations (7 applied this run)
schema_health: {"core_tables":22,"rls_policies":48,"rls_tables":25,"private_buckets":2}
```

The same runner is executed in CI before the test suite (`.github/workflows/ci.yml`, step
*"Install the schema from zero (migrations + RLS + buckets)"*), so a schema that cannot be installed
from zero fails the build. `tests/db/schema.test.ts` re-asserts it in-process: 22 named tables, RLS on
all 21 tenant tables, ≥40 policies, both buckets `public = false`, plus the constraints of the
remaining entities (voices, consents, speakers, jobs, attempts, subscriptions, usage, webhooks).

### 2.2 Two users, two workspaces, no leakage

`tests/api-tenancy.test.ts` (27 tests) drives the real kernel, handlers and SQL store against a
PGlite database with the real migrations applied:

* Alice and Bob register (profile created by the `auth.users` trigger), each creates a workspace
  (`201`, role `owner`, 15-minute grant in the ledger), each creates a project.
* Bob requesting Alice's project list, project, subtitles, media list or gateway-signed URL receives
  **404** — the resource is not confirmable, let alone readable.
* Carol (viewer) can read but gets **403** on create/invite; Dave (admin) can rename the workspace and
  read the audit log but **cannot** remove the owner; Bob cannot read Alice's audit log.
* Signed URLs: 300 s TTL, `Cache-Control: no-store`, provider called with the correct bucket/key;
  foreign asset → 404; a client-requested 3600 s TTL → 422 rather than a long-lived link.
* Invitations: token returned once to the inviter, only the SHA-256 hash stored, the invited address
  must accept, replay → 409, viewer cannot invite.
* Sessions: missing token 401, expired token `401 TOKEN_EXPIRED`, forged signature 401, service-role
  token as a session 401, 3rd request in a 2-request window 429, foreign Origin gets no CORS header.
* Account deletion: `DELETE /api/account` → `{workspaces_deleted:1, memberships_removed:0,
  media_flagged:1, retention_days:30}`, the token then gets **403** and the profile is
  `deletion_requested`.

### 2.3 Policies proven at the database level

`tests/db/tenant-isolation.test.ts` (17 tests) switches to the real `authenticated` role and sets the
JWT claim, exactly as PostgREST does:

* Alice sees her project, Bob sees his, Carol (member) sees Alice's, Dave (editor) can insert, and
  nobody sees the other tenant's rows **even with an explicit `where id = …`**.
* Subtitles, media assets, exports and `storage.objects` all filter by workspace.
* Alice cannot insert a storage object under Bob's prefix (`row-level security`), a key that is not
  namespaced by a workspace is invisible to everyone, and `anon` gets `permission denied` on
  `storage.objects` and `storage.buckets`.
* Engine tables (`dubbing_jobs`, `job_attempts`, `processed_webhooks`, `rate_limit_counters`) are
  `permission denied` for client roles; `usage_events` is empty for a viewer.

### 2.4 Token verification

`tests/security/tokens.test.ts` (15 tests): valid token accepted; clock-skew tolerance; expired →
`TOKEN_EXPIRED`; missing `exp`; wrong secret; tampered payload; `alg: none`; RS256 token against an
HMAC-only key (algorithm confusion); wrong issuer; wrong audience; `service_role` token; `nbf` in the
future; non-uuid subject; garbage.

### 2.5 Gates

```
$ npm run verify
typecheck            ok
lint:gate            [lint-gate] clean: 0 errors, 0 warnings.
tests                15 files, 207 tests passed
licenses:check       ok — 239 npm + 23 Python packages, no denied licences
build                dist/assets/index-*.js 734.62 kB │ gzip: 215.11 kB

$ cd worker && .venv/bin/python -m ruff check .      All checks passed!
$ cd worker && .venv/bin/python -m pytest tests      79 passed
```

### 2.6 Live probes against the running API

`npm run dev:api` (no Supabase credentials configured — the honest "unconfigured" case):

```
GET /api/health            200 {"status":"ok",…}
GET /api/ready             503 {"status":"not_ready",… "database":{"ok":false,…}}
GET /api/workspaces        503 {"error":{"code":"FEATURE_NOT_CONFIGURED","message":"Authentication is not configured on this deployment."}}
GET /api/auth/session      503 same
GET /api/media/signed-url  405 GET is not allowed on this resource
```

The new routes load and fail **closed**: with no identity provider they refuse to answer rather than
invent a user, and the method matrix is enforced before authentication is reached.

## 3. Security decisions worth reviewing

1. **Two authorization layers, both mandatory.** Handlers resolve the caller's role from
   `workspace_members` (`server/tenancy.js`); the database resolves it again in RLS. The API uses the
   service role for its own queries, so RLS alone would not protect it — the handler checks are not
   decoration, and the RLS is not decoration either (it protects storage, PostgREST and any future
   direct client).
2. **Foreign resources answer 404, not 403.** "Forbidden" would confirm that a project id exists.
   Where the resource is the caller's own (e.g. removing the owner), 403 is used deliberately.
3. **Invites are capabilities, not identities.** A token only proves "someone was invited"; the
   acceptance path still requires a verified session whose address equals the invited address.
4. **Money is append-only.** `credit_ledger` has no update/delete path for any role (trigger raises
   `42501`); balance is `sum(delta_minutes)`. Even the service role had `update`/`delete` revoked.
5. **Service-role blast radius.** `app_service`/`service_role` receive DML on the tables it serves and
   `EXECUTE` on the reviewed functions only (`0007`), not DDL and not `auth.*`.
6. **Signed URLs are bearer tokens.** TTL is clamped to 30–900 s in the schema *and* in the handler,
   and the response is `no-store`.
7. **No demo identity anywhere.** `AUTH_MODE=disabled` is refused in production without an explicit
   override, and there is no code path that synthesises a user.

## 4. Acceptance criteria → evidence

| Criterion | Evidence |
|---|---|
| Two independent users register and create projects | `tests/api-tenancy.test.ts` §registration/workspace/projects (executed) |
| User A cannot access B's projects, media, subtitles or exports | same file (404s) + `tests/db/tenant-isolation.test.ts` (empty result sets at the DB) |
| Expired/invalid sessions rejected | `tests/security/tokens.test.ts` + `tests/api-tenancy.test.ts` §sessions |
| Private storage not anonymously accessible | `tests/db/tenant-isolation.test.ts` §artefacts and files (`anon` → `permission denied`), `tests/storage.test.ts`, bucket rows `public=false` |
| Fresh database installation succeeds via migrations | `npm run db:migrate` output above, asserted in `tests/db/schema.test.ts`, executed in CI |
| Authorization and tenant-isolation tests pass | 23 schema + 17 RLS isolation + 27 API + 15 token + 5 storage = 87 tests, all green (suite total: 207) |
| No security policy disabled | No `disable row level security`, no `security definer` policy bypass: `select count(*) from pg_policies` = 48 and unchanged semantics; grep proves `alter table … disable row level security` appears nowhere |

## 5. Files added/changed

* **Added:** `db/migrations/000{1..7}_*.sql`, `scripts/db-migrate.mjs`, `server/{jwt,tenancy,store-postgres,storage,invites,serialize,validation-tenancy,contracts-tenancy}.js`,
  `server/handlers/{workspaces,workspace-projects}.js`, 12 `api/**` route files, `tests/{support,tests/db/*}`,
  `tests/api-tenancy.test.ts`, `tests/security/tokens.test.ts`, `tests/storage.test.ts`,
  `docs/DATA_MODEL.md`, this report.
* **Changed:** `server/{auth,config,deps,kernel,http}.js`, `scripts/dev-api.mjs`, `src/lib/auth.ts`,
  `src/contexts/{session-context.ts,SessionContext.tsx}`, `src/components/SignInPanel.tsx`,
  `worker/tests/test_migrate.py`, `.env.example`, `package.json`, `.github/workflows/ci.yml`,
  `docs/{SECURITY,API_CONTRACT,IMPLEMENTATION_LEDGER,DEPENDENCY_LICENSES}.md`.

## 6. Known gaps carried forward (not hidden)

* **Retention worker (DAT-006).** Account deletion marks and flags; the purge job that removes storage
  objects and hard-deletes profiles after 30 days is not implemented yet. The API reports
  `retention_days: 30` and the audit row records what was flagged.
* **Legacy catalogue/wallet endpoints.** `/api/projects`, `/api/subtitles`, `/api/wallet`,
  `/api/purchases` still read the pre-existing Supabase tables through PostgREST with e-mail-keyed
  ownership. They keep their 401/404 tests, but the workspace-scoped replacements are the endpoints
  new clients should use; retiring the legacy ones is part of the Phase 03 cutover.
* **Rate limits** are per-route fixed windows in Postgres; there is no global per-IP shield (that
  belongs to the edge/CDN).

## 7. What was *not* executed here (and why)

| Not executed | Reason | Consequence |
|---|---|---|
| Applying the migrations to a **hosted Supabase project** | no Supabase project or MCP connection is available in this environment | migrations are verified against a real PostgreSQL engine (PGlite, same SQL) and are written to be no-ops where Supabase already provides `auth`/`storage`; a hosted run is a one-command step for the operator |
| Creating buckets on a live Storage API | same | the bucket rows and their policies are created by `0006`; signed-URL issuance is covered by a `fetch` double, not a live call |
| Real Supabase-issued JWTs | same | verification is covered with HS256 tokens minted with a test secret, including every rejection class |
| Docker/Compose, ffmpeg, GPU | not available in this sandbox | unchanged from Phase 01: containers are validated structurally, media pipeline stages remain unexecuted |

## 8. Operator runbook (hosted Supabase)

1. `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, `SUPABASE_ANON_KEY`, `SUPABASE_JWT_SECRET`,
   `DATABASE_URL` (session mode, port 5432) in the server environment; `VITE_SUPABASE_URL` and
   `VITE_SUPABASE_ANON_KEY` for the client.
2. `npm run db:migrate:postgres` — applies the seven migrations and prints `schema_health`.
3. In Auth settings: enable "Confirm email", set the site URL and the redirect allow-list
   (`/studio`, `/?reset=1`).
4. Verify: `select * from schema_health;` → `core_tables = 22`, `private_buckets = 2`;
   `select id, public from storage.buckets;` → both `false`.
5. Smoke test: register two users, create a workspace each, confirm each sees only its own project.
