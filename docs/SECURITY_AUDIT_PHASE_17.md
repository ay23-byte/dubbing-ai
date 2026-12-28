# Security audit — Phase 17

**Scope:** the production surface as it exists in this repository at the Phase 17 branch tip: the API
(`server/`, `api/`), the worker (`worker/dubverse_worker/`), the database schema and its policies
(`db/migrations/`), the deployment manifests (`Dockerfile*`, `deploy/`), and the operational scripts
(`scripts/`).

**Method:** (1) read every authentication, authorisation, tenancy and upload path; (2) execute the tenant
isolation, upload-policy, secret-handling and route-contract test suites; (3) run the database drills and the
API smoke test against a real PostgreSQL 16.2 server and record what happened; (4) grep for the classes of
mistake that reviews usually miss (secrets in bundles, wildcard CORS, unbounded reads, SSRF, missing limits);
(5) run the dependency and licence audits.

**What this is not:** a penetration test. No external assessment was performed, no Supabase project was
available to test against, and no live billing account exists. Those are recorded as BLOCKED in
[`PHASE_17_REPORT.md`](PHASE_17_REPORT.md), not as passed.

---

## 1. Findings, by severity

Each finding below was **found by executing something**, not by reading. Where it is fixed, the commit
reference and the test or drill that now covers it are named.

### Critical (fixed)

| # | Finding | Why it mattered | Fix | Now covered by |
|---|---|---|---|---|
| C-1 | **`npm run db:migrate:postgres` failed for every operator.** `scripts/db-migrate.mjs` did `const { Pool } = await import('pg')`; `pg` is CommonJS with only a `default` export, so the destructure yielded `undefined` and every `--target=postgres` run died with `Pool is not a constructor`. | The only supported path to apply the schema to a real database — the first step of every deployment — did not work. A team following `docs/DEPLOYMENT.md` could not get past step 3, and would likely "fix" it by hand in production. | import `default`, then destructure. | Executed 14 migrations against PostgreSQL 16.2 (`docs/phase17/evidence/DB_DRILLS.json`, step `restore` replays the full migration set into a fresh database). |
| C-2 | **Permanent account deletion could never complete.** Three independent blockers, discovered in sequence by the retention drill: (a) `workspaces.owner_id … on delete restrict` keeps the profile referenced by the soft-deleted workspace; (b) `app.keep_workspace_owner()` raised on the *cascade* delete of the owner membership, so the workspace itself could not be removed; (c) `app.audit_logs_immutable()` and `app.credit_ledger_immutable()` refused the `on delete set null` referential actions, and `credit_ledger.workspace_id` was `NOT NULL` with `on delete cascade`. | The privacy policy and `docs/DATA_RETENTION.md` promise erasure. Every one of these turned that promise into a support ticket that could not be closed. GDPR erasure is a legal obligation, not a feature. | Migration `0014_deletion_completes.sql`: the owner guard narrows to "while the workspace still exists"; audit immutability permits only the FK's own nulling action (the record survives, pseudonymised); the credit ledger keeps its rows and loses only the tenant reference; the retention job removes soft-deleted workspaces before the profile. | Drill step `retention`: soft-deleted account purged, its storage object deleted, its workspace's projects gone, live tenants untouched, second run finds nothing to do. |
| C-3 | **The work-directory sweep had never deleted anything.** `sweep_workdirs()` compared directory names (`str`) with job ids returned as `uuid.UUID` by psycopg. The Phase 12 tests used a fake store of strings, so the mismatch was invisible in CI. | Killed workers' PCM and intermediate renders accumulated on the worker volume indefinitely — unbounded disk growth on the machine that also renders video. | compare `str(job_id)`. | Drill step `retention`: `succeeded` job directory removed, `running` job directory kept. |

### High (fixed)

| # | Finding | Why it mattered | Fix | Now covered by |
|---|---|---|---|---|
| H-1 | **No emergency stop.** No kill switch existed anywhere: not in `server/config.js`, not in the kernel, not in the manifests. The only way to stop taking work was to remove the deployment. | During a provider outage, a runaway spend or a bad migration, the operator's choices were "keep losing money" or "take the whole site down". | `server/switches.js` with four switches (`WRITES`, `JOBS`, `UPLOADS`, `BILLING`); enforced in the kernel before authentication; each returns `503 KILL_SWITCH_ACTIVE` naming the variable; reads are never governed. | `tests/qa/switches.test.ts`; smoke test checks the 503 and that `/api/health` still answers; the state is exported as `dubverse_kill_switch{scope}`. |
| H-2 | **Staging and production started on a guess.** Config validation checked CORS, secrets-in-bundle, billing approval and auth mode — but a production process would happily start with no `DATABASE_URL`, no identity secret, no metrics token and http-only origins. | A misconfigured production deployment looked healthy (`/api/health` 200) while every real request failed. | `APP_ENV` profile rules in `server/config.js`: production and staging refuse to start without `DATABASE_URL`, the Supabase pair, `SUPABASE_JWT_SECRET`, an explicit `AUTH_MODE`, `METRICS_TOKEN`, a stated `MONTHLY_SPEND_CAP_USD` and https-only origins; staging may not run live billing. | 8 new profile tests; the API smoke test starts under the production profile with exactly the required set. |
| H-3 | **No API metrics endpoint.** Only the worker exposed Prometheus text; the API exposed a JSON console behind a session, which a scraper cannot read. Queue depth and API error rate — the two numbers that page — were not scrapeable. | `deploy/alerts/*.yml` contained rules for worker metrics and for API probes, but a latency or error-rate alert on the API was impossible. | `server/ops/metrics.js` + `api/metrics.js`: counters, latency histogram, queue depth, oldest queued age, dead letters, worker liveness, kill-switch gauges, build info. Bearer-token protected (`METRICS_TOKEN`); **404 when the token is unset** so the endpoint cannot be exposed by omission. | `tests/qa/metrics.test.ts` (10 tests, including "no configuration is leaked" and "route labels never contain ids"); smoke test asserts 401 anonymous and a real scrape with queue numbers from PostgreSQL. |
| H-4 | **No retention job.** `docs/DATA_RETENTION.md` described erasure windows; `orchestrator/cleanup.py` held two sweeps, and nothing called them. There was no code at all for flagged media, deleted accounts, or expired rate-limit counters. | Every retention promise was documentation-only. Storage grew monotonically; deletion requests accumulated. | `worker/dubverse_worker/maintenance.py` (five steps, idempotent, JSON report, non-zero exit on failure) + `python -m dubverse_worker.maintenance` + `deploy/k8s/40-maintenance.yaml` (hourly CronJob, `concurrencyPolicy: Forbid`) + `maintenance_runs` bookkeeping table. | `worker/tests/test_maintenance.py` (10 tests); drill step `retention` executed the job twice against PostgreSQL and asserted both what it removed and what it kept. |
| H-5 | **The worker had no storage client**, so the export sweep could not delete an object anywhere. | A sweep function with no backend is a promise, not a control. | `worker/dubverse_worker/storage.py`: `LocalStorageBackend` and `SupabaseStorageBackend` behind `put/get/delete`, with key-escape refusal (absolute keys and `..` rejected) and `StorageNotFound` treated as success. | Storage tests, including parametrised traversal attempts. |
| H-6 | **The API pool ignored `DATABASE_SSL`.** `server/deps.js` forced TLS unless the DSN literally contained `sslmode=disable`, while the migration and backup scripts honoured `DATABASE_SSL=false`. | Against a socket or localhost server the API failed with "The database rejected the operation" — after the scripts had just migrated it successfully. Exactly the sort of half-configured deployment where an operator then disables TLS everywhere. | one decision, in `server/config.js` (`databaseSsl`), used by the pool. | The smoke test runs with `DATABASE_SSL=false` and reads real queue numbers from the same server. |

### Medium (fixed or accepted with a stated reason)

| # | Finding | Disposition |
|---|---|---|
| M-1 | Metric-name collision between the new API gauges and the worker's (`dubverse_jobs{status}`, `dubverse_queue_oldest_seconds`). Two targets exporting the same series makes a rule double-count. | Renamed to `dubverse_api_*`. Documented at the top of `server/ops/metrics.js`. |
| M-2 | The metrics route returned error objects from a text-typed route, producing `500 CONTRACT_VIOLATION` instead of `401`/`404` — a refusal that looked like a bug in the logs. | Errors now throw `HttpError`; the kernel keeps one error path. Covered by tests. |
| M-3 | The kernel's contract test asserted every route returns a JSON object; a text route cannot. | The test now exempts routes that declare a `text/*` content type, and only those. |
| M-4 | `maintenance_runs` table: RLS enabled with no policies, grants revoked from `anon`/`authenticated`, `select` to `service_role` when it exists. | Deliberate: operator-only. Verified by the migration running on a bare server without Supabase roles. |
| M-5 | Alert rules: 9 rules whose `runbook_url` anchors did not have a mechanical check. | `scripts/test-alert-delivery.mjs` validates every anchor against `docs/OPERATIONS.md`, delivers all 9 as synthetic Alertmanager v4 webhooks, and proves retry on a 500. |
| M-6 | `audit_logs` rows are retained with `workspace_id`/`actor_id` nulled on erasure rather than deleted; `credit_ledger` rows are retained with the tenant reference nulled. | Deliberate, documented in the migration and in `docs/DATA_RETENTION.md`. Financial and audit records have their own retention obligation; the privacy obligation is met by pseudonymisation, and the record of the erasure itself lives in `maintenance_runs` and the operator log. This is a legal judgement, and it is flagged for professional review (17.31). |

### Open (not fixed here — reported, with the reason)

| # | Finding | Status |
|---|---|---|
| O-1 | **Supabase authentication, JWT verification against a live project, and RLS on a real Supabase instance** were not exercised. RLS *was* verified against real PostgreSQL with a tenant claim (`SET LOCAL ROLE authenticated`), which is the same policy machinery, but PostgREST behaviour, Storage policy enforcement and the service-role-key scope were not. | BLOCKED: no authorised Supabase test project. Recorded in `PHASE_17_REPORT.md` §17.07. |
| O-2 | **SSRF surface of remote-media ingestion** could not be assessed because no remote-fetch code exists yet (`media/ingest.py` handles uploaded bytes only). The requirement is therefore BLOCKED-partial: there is nothing to test, and the checklist for when it is written is in `PHASE_17_REPORT.md` §17.10. | BLOCKED (no code). |
| O-3 | **No external destination for alerts** (Slack/PagerDuty/email). Delivery is proven to a local HTTP receiver; the authorised destination does not exist. | BLOCKED (no credentials/infrastructure). |
| O-4 | **No image build was performed on this host**: there is no `docker` binary. Image validity is evidenced by `scripts/validate-containers.mjs` (40 checks) and by the CI image jobs, not by a local build. | BLOCKED (no docker locally); CI coverage documented. |
| O-5 | **Rate limiting is per-handler spec**, not a global edge limit. A route added without `rateLimit` inherits no limit. | Accepted with a compensating control: the route-contract test enumerates every handler spec, so an unlisted route is a visible diff; the kill switches bound the blast radius. A global edge limit belongs at the ingress (documented in `docs/OPERATIONS.md`). |
| O-6 | **Upload validation** enforces size and a MIME/signature allow-list in `server/upload-policy.js` and `worker/dubverse_worker/media/signatures.py`, with tests. No malware scanning. | Accepted: scanning requires a service (charge + authorisation). Documented as a gap in the report. |
| O-7 | `usage_events` rows are deleted with the workspace (cascade) while `credit_ledger` is retained (pseudonymised). Usage events carry provider cost and no personal content, so this is a deliberate asymmetry. | Accepted; documented in the migration comment. |

---

## 2. Controls verified as present and working

| Control | Evidence |
|---|---|
| Tenant isolation under RLS | Drill `isolation`: tenant B sees only its own project (1 row), sees 0 rows of tenant A's project, and an insert into A's workspace is refused with `new row violates row-level security policy for table "projects"`. A soft-deleted account sees 0 rows. |
| 67–72 RLS policies across 44–45 tables, 2 private storage buckets | `schema_health` from the migration run; `pg_policies` count asserted in the restore drill. |
| No secrets in tracked files | `tests/qa/secret-handling.test.ts` + `gitleaks` job in `.github/workflows/security-scan.yml` (`.gitleaks.toml` allowlists test fixtures individually, not by rule). |
| No secret reachable from the browser bundle | `release:gate` — "no server secret is exposed to the browser bundle". |
| CORS allow-list, `*` refused, origins must be syntactically origins | `server/config.js` + tests; production profile additionally requires https. |
| Response contracts on every route | `tests/qa/route-contracts.test.ts` (6 tests) — every spec declares methods, a schema, a run function and an auth mode; anonymous routes are an explicit review list. |
| Rate limiting per handler, atomic under concurrency | Load test: 20 parallel calls against a limit of 5 allowed exactly 5, denied 15, overshoot 0. |
| Structured logs with request/correlation ids and redaction | `server/log.js`; the smoke test's metrics scrape is asserted free of configuration values. |
| Graceful shutdown | Smoke test: SIGTERM → exit code 0. |
| Dependency audit clean at high/critical | `npm audit --audit-level=high` and `pip-audit` in CI; 242 npm + 68 Python packages, no denied licences (`licenses:check`). |

---

## 3. Residual risk statement

The product can hold a customer's media, a signed-in identity and a payment intent. In this repository's
current state the *application* controls are enforced and tested; what remains unproven is everything that
depends on infrastructure this project does not have: an authorised Supabase project, an external alert
destination, a container registry, a production host, a Stripe account and a lawyer.

Anyone reading this audit should treat §1 Open as the list of things that must be closed before the product
takes real money or real customer media, and §2 as the list that has been demonstrated rather than asserted.
