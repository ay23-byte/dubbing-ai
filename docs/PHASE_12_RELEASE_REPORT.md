# Phase 12 — Release Report: `v0.12.0-rc.3`

**Product:** DubVerse — an open, self-hostable dubbing pipeline (video in, translated and re-voiced video out).
**Release:** `v0.12.0-rc.3` (release candidate, not a general-availability release). `rc.2` closed the three gaps
this report originally listed as partial (and one the new tests found, §11); `rc.3` fixes what the first real image
build exposed (§12) and stops a tag push from being able to deploy.
**Branch:** `arena/501947aa-dubbing-ai`, based on `main` at `01a92d1`.
**Commit under test:** `f2a124a` (CI run [52115881506](https://github.com/ay23-byte/dubbing-ai/actions/runs/52115881506), all four jobs
green). `rc.2` is `rc.1` plus §11, so this report describes the release that exists now; the earlier `rc.1` evidence
(run [52112528878](https://github.com/ay23-byte/dubbing-ai/actions/runs/52112528878)) remains valid for the parts rc.2 did not touch.
**Report written:** 2026-12-27. **Environment:** Linux sandbox, Python 3.12, Node.js 22, no container daemon, no cloud account.

This report answers one question: **what can a buyer, an operator, or a sceptical engineer verify about this release without trusting
the authors?** Every number below was produced by a command in this repository, and every claim that could not be produced that way is
labelled. The release gate (`node scripts/release-gate.mjs`) reads this document and refuses to declare the release ready if any of the
required sections or numbers are missing.

**Verdict: READY AS A RELEASE CANDIDATE — NOT PRODUCTION-READY FOR A PAYING CUSTOMER.** The code, the tests, the deployment
artefacts and the documentation are complete and verifiable. What is *not* done is everything that requires an account, a machine or a
lawyer outside this sandbox: no image has been built, no cluster has run the stack, no domain has a certificate, no alert has ever
reached a pager, and the privacy policy and terms of service are drafts. Section 8 lists this in full, and Section 4 lists what is
blocked and by whom.

---

## 1. What was implemented

### 1.1 One transport, three entrypoints

Phase 9 added a hand-rolled routing layer, a dev server and a test harness that each understood URLs slightly differently. Phase 12
collapses that into `server/http-adapter.js`: a single request listener that resolves a route module, enforces a body limit, applies
CORS, and calls the handler. Three thin entrypoints sit on top:

| Entrypoint | Purpose | Verified behaviour |
| --- | --- | --- |
| `scripts/serve-api.mjs` | production API process | `--check` loads **51** route modules; refuses to start when `NODE_ENV` is not `production` (exit 2); SIGTERM drains for 15 s then exits 0 |
| `scripts/dev-api.mjs` | local development on :8787 | same adapter, `NODE_ENV=development`, permissive origin allowlist |
| `tests/api-server.test.ts` | the adapter itself | unknown route → 404 `NOT_FOUND`; body over 256 KiB → 413; allowlisted origin echoed, unlisted origin refused |

The body limit is deliberately small (256 KiB): every endpoint in this product accepts a job description, not a file, and media
travels through signed URLs to object storage. `DEFAULT_MAX_BODY_BYTES` is a constant in the adapter so a reviewer can see the number
without reading the routing code.

### 1.2 Deployment artefacts

| Artefact | What it encodes | Checked by |
| --- | --- | --- |
| `Dockerfile.api.prod` | uid 10001, `--omit=dev --ignore-scripts`, `HEALTHCHECK` against `/api/ready`, `CMD node scripts/serve-api.mjs` | `validate-deploy.mjs` (non-root, no build toolchain in final layer, healthcheck present) |
| `deploy/production/docker-compose.production.yml` | `migrate` one-shot, `api`, `worker-cpu`, `worker-gpu` (profile `gpu`), `web`, `prometheus` + `alertmanager` (profile `observability`) | `deploy-plan.test.ts` parses the file and asserts the dependency order, `${VAR:?}` on every secret, and that no service publishes a database port |
| `deploy/k8s/00…30-*.yaml` | namespace, config, PVCs, data plane, edge: probes, PDBs, HPAs, TLS Ingress, network policy | `validate-deploy.mjs` with `parseAllDocuments` |
| `deploy/nginx-tls.conf` | TLS termination, HSTS, gzip, SPA fallback, `/api` proxy | structural assertions |
| `deploy/prometheus/prometheus.yml`, `deploy/alerts/dubverse.rules.yml` | scrape config and **10** alert rules, each linked to a runbook anchor in `docs/OPERATIONS.md` | `validate-deploy.mjs` asserts every rule has `severity` and `runbook_url`, and that each anchor exists in the operations document |
| `.github/workflows/deploy.yml` | `gate → build → migrate → deploy → smoke`, manually dispatched, environment-protected | YAML parses; job graph asserted by `deploy-plan.test.ts` |
| `scripts/smoke-deploy.mjs` | `/api/health` → `/api/ready` → `/api/admin/health`, exit 1 when no worker is live | run against a local stack in `tests/deploy-plan.test.ts` |

`scripts/validate-deploy.mjs` is the single source of truth for "the deployment files are internally consistent": **126 checks, 0
problems**. It is offline and deterministic — it parses YAML, reads files, and asserts relationships — so it runs in CI on every push
without a cluster.

### 1.3 Observability

* **Worker:** `worker/dubverse_worker/observability.py` renders Prometheus text from the worker's own state — queue depth and oldest
  queued age, failure counters, job latency histogram, live/stale worker counts by pool, readiness checks, spend against the cap,
  storage bytes, and process metrics. 9 tests in `tests/test_observability.py`. The exposition never reports `ok` for a check it did
  not run: "no workers and no completed jobs" renders as **unknown**, not healthy.
* **API:** `server/ops/health.js` composes the same view from Postgres; `api/admin/health.js` and `api/admin/usage.js` expose it to the
  console behind an administrator allowlist (`ADMIN_EMAILS`), answering **503** rather than a fabricated zero when the store is absent.
  10 tests in `tests/admin-health.test.ts`.
* **Console:** `src/pages/AdminHealthPage.tsx` at `/admin/health`, with `src/lib/ops.ts` turning the API payload into a verdict
  (`ok` / `degraded` / `unknown`). 11 tests in `tests/frontend/ops-health.test.ts`.
* **Alerts:** 10 rules with thresholds derived from the measured Phase 11 numbers, not invented: `QueueStalled` > 600 s,
  `NoLiveWorkers` critical when queued > 0 and live = 0, `JobFailureRate` ≥ 5 in 24 h, `DeadLettersOpen` ≥ 1,
  `SpendCapApproaching` > 80 % of the cap, plus scrape, storage, provider and restore alerts.

### 1.4 Backup and recovery

`scripts/db-backup-lib.mjs` implements a **logical** backup: a JSON dump plus a manifest carrying `format:
'dubverse-logical-backup/1'`, `created_at`, `source`, `sha256`, `bytes`, `row_counts` and `skipped_missing_tables`.

* `scripts/db-backup.mjs` writes with mode `0600`, refuses to overwrite, and prints the checksum.
* `scripts/db-restore.mjs` restores inside one transaction, verifies the checksum first (mismatch → exit 3), refuses a non-empty target
  without `--yes-really` (exit 4 on verification mismatch), and restores `auth.users` before `profiles`.
* Seeded catalogue tables are restored with `on conflict do nothing`; trigger-derived tables upsert `from excluded`. `plans` and
  `credit_packs` are **schema, not customer data**, so they are excluded from dumps — a price change ships as a migration, not as a
  restored row.
* `tests/backup-restore.test.ts` seeds rows in PGlite, dumps, restores into a fresh database, and asserts the rows survive — including
  a tampered-payload case that must fail.

### 1.5 Commercial and legal readiness

* **Disclosure:** every rendered video now carries a synthetic-media disclosure in its container metadata
  (`render/commands.py` → `comment`/`description`, sourced from `SYNTHETIC_DISCLOSURE` in `tts/consent.py`). This is a metadata tag,
  **not a visible watermark and not a perceptual watermark** — Section 10 says so plainly, because a buyer will ask.
* **Honest marketing:** `src/pages/Landing.tsx` now states what the product does not do, in a section with
  `data-testid='limitations'`; `tests/qa/marketing-claims.test.ts` (8 tests) fails the build if the landing page, footer, voices page
  or pricing page claims watermarking, self-service cloning, per-language accuracy that was never measured, or a live deployment.
* **Documents:** 18 operator and buyer documents were written or rewritten this phase (Section 9 lists them). The privacy policy and
  terms of service carry a visible `Draft, not legal advice` banner and the release gate requires that banner to still be there —
  shipping them un-bannered would be a claim that counsel reviewed them.

### 1.6 The release gate

`scripts/release-gate.mjs` is the phase's conscience. It is offline, deterministic, and fails closed. Mandatory gates:

1. 27 required documents exist and meet per-file line minimums (README 120, DEPLOYMENT 120, PHASE_11_QA_REPORT 250, this report 200,
   BUYER_DOCUMENTATION 80, …).
2. No unresolved double-brace template markers in shipped documents (legal drafts exempt, they are drafts by design).
3. One version string across `package.json`, `package-lock.json`, `worker/pyproject.toml`, `worker/dubverse_worker/__init__.py`.
4. `CHANGELOG.md` cites the version being released.
5. The Phase 11 artefacts exist and are non-empty (`enus-30s-dubbed.mp4`, `enus-30s-subtitles.srt`, `thresholds.json`,
   `EVIDENCE.md`, `LISTENING_REVIEW.md`).
6. `thresholds.json` still contains the agreed numbers (0.6 / 0.35 / 0.8 / 120 / 40 / −14 / 1.6 / 0.05).
7. The QA report cites the measured values (0.315 / 0.180 / 0.019 / 1.291 / 744.4), so prose and artefact cannot drift apart.
8. `scripts/validate-deploy.mjs --json` reports zero problems.
9. A licence inventory exists and contains no copyleft dependency.
10. No tracked `.env`, key or certificate material; no `VITE_`-prefixed server secret.
11. The landing page contains the limitations section and its exact heading.
12. Both legal drafts still carry the draft banner.

It prints an explicit **unverifiable** list (Section 8) rather than pretending those items passed. This report is written last because
the gate requires it to exist — a nice property: the release cannot be declared without its own evidence.

---

## 2. What was verified

All commands were run on `599e122` (or the merge base it sits on) in this sandbox. "Verified" means *the command exited 0 and the
number comes from its output*, not "a human believes it".

| # | Claim | Command | Result |
| --- | --- | --- | --- |
| 1 | Typecheck, app and tests | `npm run typecheck` | clean (`tsc -b && tsc -p tsconfig.test.json`) |
| 2 | Lint ratchet (rule R11: debt may only shrink) | `npm run lint:gate` | 0 errors, 0 warnings |
| 3 | Frontend/API/QA test suite | `npx vitest run` | **420 passed**, 35 files |
| 4 | Worker suite | `env -u ASR_PROVIDER -u TTS_PROVIDER .venv/bin/python -m pytest` | **505 passed, 1 skipped** |
| 5 | Worker lint | `python -m ruff check .` | clean (9 findings fixed this phase) |
| 6 | Dependency licences | `npm run licenses:check` | clean, no copyleft |
| 7 | Deployment files internally consistent | `node scripts/validate-deploy.mjs` | **126 checks, 0 problems** |
| 8 | Production entrypoint self-test | `node scripts/serve-api.mjs --check` | **51 route modules load cleanly** |
| 9 | Production build | `npm run build` | 2 230 modules, 808 kB JS (235 kB gzip), 71 kB CSS |
| 10 | End-to-end verify | `npm run verify` | exit 0 (1–3, 6, 7, 9 chained) |
| 11 | Release gate | `node scripts/release-gate.mjs` | **42/42 gates pass → READY** (after this report was written) |
| 12 | CI | GitHub Actions run `52112095039` | 4/4 jobs success |

Additional targeted evidence produced this phase: backup/restore 5 tests, deploy plan 5, marketing claims 8, admin health 10, console
health 11, observability 9, API transport 10, render engine 38 (including the new disclosure assertion).

### 2.1 The suite caught two real defects during this phase

CI on `3e8dad9` failed, and the failure was correct: `tests/qa/secret-handling.test.ts` flagged a documentation example in
`docs/SUPABASE_SETUP.md` that shaped a real Supabase DSN (`user:password@host`). The local run had passed because the document was
still untracked and the scanner reads `git ls-files`. The example was rewritten to instruct the operator to paste the connection string
instead of templating its shape.

CI on `8b484ec` then failed a second time, also correctly: `deploy/production/.env.production.example` was **not tracked**, because
`.gitignore`'s `.env.*` rule swallowed it. Locally the file existed on disk so `validate-deploy.mjs` passed; on a fresh clone it would
have been missing, and the deploy documentation would have referenced a file that does not exist. Fixed with an explicit negation and
a comment explaining why the template is not a credential.

Both failures are recorded here rather than squashed out of the history, because "CI was green on the first try" would not be true.

---

## 3. What failed or is partial

Nothing in this release is a *test* failure: 380 + 505 tests pass, and the two CI failures above were fixed in later commits on the same
branch. What follows is partial *capability*, which is different from a broken one.

| ID | Item | State | Evidence / reason |
| --- | --- | --- | --- |
| P-1 | Multi-speaker dubbing quality | **FAIL** | Phase 11 acceptance: WER 0.538 / CER 0.410, speaker-number accuracy 0.500, name accuracy 0.667 — both below the 0.80 threshold |
| P-2 | Educational-content dubbing quality | **FAIL** | Phase 11 acceptance: WER 0.676 / CER 0.631 |
| P-3 | Japanese real-time factor | **FAIL** | 1.849–1.891 vs the 1.6 ceiling (slower than real time) |
| P-4 | Hindi, Hindi-Latin, Spanish quality | **PARTIAL / BLOCKED** | hi 0.876–0.894, hi-Latn 0.952–0.996, es 1.157–1.177; measured on one clip each, quality verdict blocked pending human review |
| P-5 | Stripe price IDs | **PARTIAL (mechanism complete)** | `STRIPE_PRICE_<CODE>` overrides the seeded `price_sandbox_*` ids, live mode refuses to sell a placeholder (`503 PRICE_NOT_CONFIGURED`), `npm run billing:check` audits it and admin health reports `live_ready`. Still partial because no live product exists: creating five prices in a real account is an operator task (see §11) |
| P-6 | Account data export | **IMPLEMENTED (see §11.1)** | `GET /api/account/export` + Settings → *Download my data*; scoped by membership, capped with a manifest, audited, rate limited. 11 API tests, 6 browser tests. Its own limits are documented rather than hidden |
| P-7 | Voice cloning | **OPERATOR-ONLY** | consent-gated, no self-service path; `voices_clone_disclosure` constraint enforced at the schema |
| P-8 | Automatic retention purge | **PARTIAL** | `deleted_at` + a hardcoded 30-day window; no scheduled job deletes objects yet |
| P-9 | Landing language count | **FIXED (see §11.3)** | the count is derived (`TARGET_LANGUAGE_COUNT`, 12) with no numeric fallback, and the catalogue now equals the engine's generated capability registry — which it did not: three languages were offered that no engine implements |
| P-10 | Visible or perceptual watermark | **NOT IMPLEMENTED** | metadata disclosure only; the landing page says so |
| P-11 | Local synthesis inside the worker image | **BLOCKED** | `worker/requirements-tts.txt` is not installable (`mojimoji==0.1.8` does not exist on PyPI) so the extras are not baked in; see §12.1 |

### 3.1 The quality numbers in one table (Phase 11 artefacts, unchanged)

| Clip | WER | CER | RTF | Verdict |
| --- | --- | --- | --- | --- |
| `enus-30s` | 0.315 | 0.180 | 1.062–1.096 | **PASS** |
| `enus-120s` | 0.229 | 0.119 | 1.101 | **PASS** |
| `enus-300s` | 0.219 | 0.107 | 1.291 | **PASS** |
| noisy | 0.382 | 0.243 | — | **PASS** |
| multi_speaker | 0.538 | 0.410 | — | **FAIL** |
| educational | 0.676 | 0.631 | — | **FAIL** |
| `ja` | — | — | 1.849–1.891 | **FAIL** (RTF) |
| `hi` / `hi-Latn` / `es` | 0.876–0.894 / 0.952–0.996 / 1.157–1.177 | — | — | **PARTIAL** |

Thresholds: WER ≤ 0.60, CER ≤ 0.35, number/name accuracy ≥ 0.80, TTS lexical CER ≤ 0.45, alignment ≤ 120 ms, drift ≤ 40 ms,
−14.0 LUFS ± 1.0, true peak ≤ −1.0 dBTP, clipped samples 0, duration delta ≤ 0.10 s, RTF ≤ 1.6, cost ≤ $0.05/min. Only en-US has been
measured end to end; no per-language accuracy claim is made anywhere in this release.

---

## 4. What is blocked, and by whom

| Blocker | Blocks | Owner | What "done" would look like |
| --- | --- | --- | --- |
| No container daemon in this environment | building/pushing `DUBVERSE_{API,WORKER,WEB}_IMAGE`; `docker compose up` of the production file | whoever has Docker | `docker build -f Dockerfile.api.prod .` succeeds and the smoke script passes against the running stack |
| No cloud account, domain or DNS | a live deployment, TLS issuance, uptime history | the operator | `docs/DEPLOYMENT.md` steps executed once, `docs/DEPLOYMENT.md#verification` output pasted into a follow-up report |
| No Supabase project | behaviour under real JWTs, RLS with real users, storage signed URLs | the operator | migrations 0001–0013 applied to a real project; three users, one project, one dub, one restore drill |
| No pager, no Alertmanager receiver | proof that an alert reaches a human | the operator | one alert fired deliberately (stop the worker), acknowledged, runbook followed |
| No GPU host | the `gpu` compose profile and `worker-gpu` deployment | the operator | one render on GPU with RTF recorded |
| No legal counsel | privacy policy and terms of service remain drafts | the buyer's counsel | reviewed, dated, published |
| No human listening panel | Phase 11 "quality BLOCKED" for hi/hi-Latn/es | a reviewer with those languages | blind listening scores recorded in `docs/PHASE_11_QA_REPORT.md` |

None of these is an engineering task that was skipped; each requires access this environment does not have. The release is therefore
prepared and validated, never "deployed".

---

## 5. CI results

| Run | Commit | Result | What it proved |
| --- | --- | --- | --- |
| 52108805593 | `b249e3b` | success | Phase 11 head, merged into `main` at `47ab80b` |
| 52111658458 | `3e8dad9` | **failure** | `tests/qa/secret-handling.test.ts` found a credential-shaped DSN in `docs/SUPABASE_SETUP.md` |
| 52111838782 | `8b484ec` | **failure** | `tests/deploy-plan.test.ts` found `.env.production.example` untracked (`.gitignore` `.env.*`) |
| 52112095039 | `599e122` | **success** | all four jobs: typecheck + lint ratchet + 380 tests + licences + build; Playwright against the real handlers; Docker configuration validity; worker lint + 505 tests + startup |
| 52115588797 | `b1723fb` | **failure** | the studio deletion browser spec timed out at its "confirm if visible" click (the flake, fixed in `f2a124a`) |
| 52115881506 | `f2a124a` | **success** | all four jobs on `rc.2`: 420 tests, the fixed browser spec, worker suite, docker validation |
| 52116390219 | tag `v0.12.0-rc.2` | **failure (useful)** | the `Deploy` workflow ran on a tag push: release gate passed, **API image built and pushed**, worker image failed at `pip install -r requirements.lock.txt` — see §12 |
| 52117472317 | `af8e73d` | **success** | CI on `rc.3`: 420 Vitest, 511 pytest, licences, deploy validation, build |
| 52117642923 | tag `v0.12.0-rc.3` | **success (gate + build)** | **all three images built and pushed** (API, worker, web); `migrate`, `deploy` and `smoke` **skipped by design** — a tag builds, a person deploys |

The pipeline jobs are: **Typecheck, lint ratchet, tests, licence inventory, build**, **Browser tests (Playwright against the real API
handlers)**, **Docker configuration is valid**, **Worker lint, tests and startup (Python)**. The database schema is installed from zero
(migrations + RLS + buckets) before the test job runs, so a migration that only works on an already-migrated database fails CI.

The browser spec that had been the estate's only known flake (`tests/e2e/studio.spec.ts:17`, runs `52108047007` and `52115588797`) is
**fixed rather than re-run** in `rc.2`. It clicked an in-page confirm button "if visible"; deletion is confirmed by `window.confirm`, so
on a slower runner the locator resolved to a button that had already gone and the click sat until the 60 s timeout. It now accepts the
native dialog and waits for the row to disappear — the outcome the test cares about. Run `52115881506` is the first to exercise it.

---

## 6. Acceptance results

The acceptance matrix (`docs/ACCEPTANCE_MATRIX.md`) is the contract; this table is its Phase 12 delta. Statuses are `PASS`, `PARTIAL`
or `BLOCKED`, and "PASS" always cites the artefact.

| Requirement | Status | Evidence |
| --- | --- | --- |
| `OPS-01` One transport for every API entrypoint | **PASS** | `server/http-adapter.js`; 51 routes via `--check`; 10 transport tests |
| `OPS-02` Production entrypoint refuses non-production `NODE_ENV`; drains on SIGTERM | **PASS** | `tests/api-server.test.ts` (exit 2, exit 0 on drain) |
| `OPS-03` Logical backup with checksum manifest | **PASS** | `tests/backup-restore.test.ts`; manifest format `dubverse-logical-backup/1` |
| `OPS-04` Restore is atomic and refuses tampering | **PASS** | checksum mismatch → exit 3; `--target=postgres` needs `--yes-really` |
| `OPS-05` Restore drill restores real rows into a fresh database | **PASS** | `tests/backup-restore.test.ts` seeds, dumps, restores, verifies |
| `OBS-01` Worker exposes queue, failures, latency, workers, spend, storage | **PASS** | `observability.py`; 9 tests |
| `OBS-02` Health is never "ok" when it is unknown | **PASS** | unknown verdict path in `observability.py` and `src/lib/ops.ts` |
| `OBS-03` Admin health/usage behind an administrator allowlist, 503 without a store | **PASS** | `tests/admin-health.test.ts` (403 for member, 403 with no admins, 503) |
| `OBS-04` Console health dashboard | **PASS** | `src/pages/AdminHealthPage.tsx`; 11 tests |
| `OBS-05` Ten alert rules, each with a runbook anchor | **PASS** | `deploy/alerts/dubverse.rules.yml` + `validate-deploy.mjs` |
| `OBS-06` An alert has reached a human | **BLOCKED** | no pager, no receiver; see Section 4 |
| `COM-01` Renders carry a synthetic-media disclosure | **PASS** | `render/commands.py`, `render/engine.py`; asserted in `tests/test_render_engine.py` |
| `COM-02` Landing page states limitations; marketing claims are tested | **PASS** | `tests/qa/marketing-claims.test.ts` (8) |
| `COM-03` Operator/legal documentation set | **PASS** | 18 documents; release gate line minimums |
| `COM-04` Legal documents reviewed by counsel | **BLOCKED** | drafts with a banner; the gate enforces the banner |
| `REL-01` Single version across the repository | **PASS** | release gate gate 3 |
| `REL-02` Changelog, QA report and artefacts agree | **PASS** | release gate gates 4–7 |
| `REL-03` Release gate 42/42 | **PASS** | `node scripts/release-gate.mjs` → READY |
| `COM-05` Whole-account data export | **PASS** | `GET /api/account/export`; `tests/account-export.test.ts` (11) + `tests/frontend/account-export.test.ts` (6) |
| `COM-06` Price ids configurable; placeholders cannot be sold live | **PASS (mechanism)** | `server/billing/prices.js`; `tests/billing-prices.test.ts` (15) + 2 route cases; `npm run billing:check` |
| `COM-07` Language catalogue equals the engine registry | **PASS** | `tests/language-metadata.test.ts` asserts equality with both generated capability files |
| `INF-01` Production compose file is runnable as written | **PARTIAL** | 126 structural checks pass; the API image is now built and pushed by CI, the worker image is fixed and awaiting its first successful build (§12) |
| `INF-02` Live deployment on a public domain | **NOT DEPLOYED** | Section 4 |
| `INF-03` A tag cannot deploy | **PASS** | `migrate`/`deploy`/`smoke` require `workflow_dispatch`; asserted by `worker/tests/test_container_lock.py` |

---

## 7. Security findings

The security posture is unchanged in kind from Phase 11 and unchanged in its honesty: this is a small self-hosted application with a
conservative defaults posture, **not** an audited system.

**Verified in this release**

* **Secret scanning is a test, not a policy.** `tests/qa/secret-handling.test.ts` walks `git ls-files` and fails on JWT-shaped strings,
  credential-bearing non-local DSNs, and long literals assigned to `*_KEY`/`*_SECRET`/`*_PASSWORD`. It caught a real leak-shaped
  example in this phase (Section 2.1). Server secrets are refused in `VITE_`-prefixed variables, which Vite would inline into the
  browser bundle; the release gate re-checks the same rule.
* **No tracked environment files.** Only `*.example` templates are committed as of this phase — and the production template is now
  genuinely tracked, which is what CI's second failure was about.
* **Authorisation is server-side and tested.** Administrator endpoints require an entry in `ADMIN_EMAILS`; a workspace member who is
  not an administrator receives 403 (tested), and an empty allowlist refuses everyone rather than allowing everyone (tested).
* **Configuration is validated per request.** A missing `ALLOWED_ORIGINS` produces a 500 `CONFIG_INVALID` rather than a permissive
  default — noisy, deliberately.
* **Non-root containers.** `Dockerfile.api.prod` runs as uid 10001 and installs production dependencies only.
* **Body limit.** 256 KiB at the adapter; media never traverses the API process.
* **Voice cloning is consent-gated and operator-only**, with a schema-level `voices_clone_disclosure` constraint.

**Not verified, and not claimed**

* No penetration test, no threat model review by a third party, no dependency-CVE triage beyond the licence inventory.
* No rate limiting beyond the existing per-user quota; no WAF; no DDoS story.
* RLS policies are exercised by the test suite against PGlite and by CI against a fresh Postgres, **not** against a real Supabase
  project with real JWTs.
* TLS configuration is a file that has never terminated a real connection.
* Alert delivery has never been observed (Section 4).

**Known accepted risks:** the spend cap defaults to $1 in development (`MONTHLY_SPEND_CAP_USD=1`) and must be raised deliberately in
production; the `migrate` service in the production compose file runs with database owner credentials, so it must be treated as a
privileged one-shot rather than a long-lived service.

---

## 8. Deployment status

**Status: IMAGES BUILD AND PUSH IN CI; NOTHING IS DEPLOYED.**

| Stage | State | Evidence |
| --- | --- | --- |
| Production API image definition | written | `Dockerfile.api.prod`; structural checks pass |
| Images built and pushed (API, worker, web) | **done in CI** | run `52117642923` on tag `v0.12.0-rc.3`: job "Build and push images" pushed all three to GHCR. The `rc.2` run had built the API image and failed the worker (§12) |
| Compose/k8s manifests exercised against those images | **not done** | no cluster or daemon here; `migrate`, `deploy` and `smoke` were correctly skipped on the tag |
| Compose stack brought up | **not done** | no container daemon in this environment |
| Kubernetes manifests | written, 126 checks pass | `deploy/k8s/*` parsed with `parseAllDocuments` |
| Applied to a cluster | **not done** | no cluster, no `kubectl` |
| Migrations on a real database | run in CI against a fresh Postgres | CI job "Install the schema from zero" |
| TLS certificate issued | **not done** | no domain |
| Smoke test against a live stack | script written, exercised against local handlers | `tests/deploy-plan.test.ts` |
| Alert reached a pager | **not done** | no receiver |

The release gate prints exactly this list under `unverifiable`, and this report repeats it verbatim so no reader can miss it:
**live deployment, Supabase behaviour under real JWTs, TLS issuance, alert delivery to a pager, GPU worker execution.**

*(Container image builds used to be on that list. As of `rc.3` they are not: run `52117642923` built and pushed all three images.)*

What *is* provided is a path a competent operator can follow: `docs/DEPLOYMENT.md` (pre-flight, migrate, up, verify, roll back),
`docs/DOCKER_DEPLOYMENT.md` (single-host), `docs/OPERATIONS.md` (ten runbook sections, one per alert), and
`docs/INSTALLATION.md` (from zero, including the Supabase project).

---

## 9. Cost and performance

Measured on this sandbox's CPU, on the Phase 11 artefacts. Nothing here is a cloud price; the cloud figures are arithmetic on published
rates and are labelled as such.

### 9.1 Measured

| Metric | Value | Source |
| --- | --- | --- |
| Real-time factor, 30 s clip | 1.062–1.096 | `docs/qa/…/enus-30s.json` |
| Real-time factor, 120 s clip | 1.101 | `enus-120s.json` |
| Real-time factor, 300 s clip | 1.291 | `enus-300s.json` |
| Peak RSS, 300 s clip | **1 744.4 MB** | `enus-300s.json` `audit.peak_rss_mb` |
| Word error rate, clean en-US | 0.315 (30 s) / 0.229 (120 s) / 0.219 (300 s) | Phase 11 report |
| Cost per dubbed minute, local CPU | ≈ $0.0025 | `docs/PRICING_MODEL.md` §3 |
| Cost per dubbed minute, GPU | ≈ $0.015 | §4 |
| Gross margin at the modelled price | 93–96 % | §5, with its assumptions listed |

The RSS figure is why the worker containers are sized as they are: 1 744 MB peak means a 2 GB container is a coin flip and a 4 GB
container has headroom. It is cited in `docs/OPERATIONS.md`, in the alert runbook for memory pressure, and in the Phase 11 QA report —
one number, three documents, all generated from the artefact.

### 9.2 Assumptions that could move the numbers

Model quality drives wall-clock more than hardware does: the Japanese RTF failure (1.849–1.891) is a model-behaviour issue, not a
capacity one. A GPU changes RTF by roughly an order of magnitude and does not change quality. Spend is capped by
`MONTHLY_SPEND_CAP_USD`, and the alert fires at 80 % rather than at 100 %, because a cap is only a cap if someone is told before it
bites.

---

## 10. Remaining limitations

These are stated here, in the README, on the landing page and in the buyer pack, because a release report that only lists successes is
marketing.

1. **English is the only language with measured end-to-end quality.** Nothing in this release claims per-language accuracy. The
   supported-language matrix (`docs/SUPPORTED_LANGUAGES.md`) lists 13 machine-translation languages and 9 TTS voices, and says which
   ones are measured (en-US), which are partial (hi, hi-Latn, es), and which are untested (the rest).
2. **Multi-speaker and educational content fail acceptance.** Two voices in one clip confuse both diarisation and translation; dense
   lecturing prose drives WER to 0.676. A customer with those use cases should not buy this release.
3. **Japanese runs slower than real time** (RTF ≈ 1.87). It works; it is not usable for live workflows.
4. **No watermarking.** Disclosure is a metadata field. A copy re-encoded by a third-party tool loses it. If provenance matters, that
   is a separate product decision.
5. **No self-service voice cloning.** Cloning exists behind an operator and a consent record. There is no upload-your-voice flow, and
   the landing page no longer implies one.
6. **The export is a document, not an archive.** `GET /api/account/export` covers your account's records, but media bytes are listed by storage key rather than bundled, co-members' identities are excluded by design, and large studios can hit a per-collection cap (`manifest.truncated` says so).
7. **Retention purge is not scheduled.** Soft delete plus a 30-day window that a human must execute.
8. **No live deployment has been performed.** The images build and push in CI; nothing has run them. Section 8.
9. **Nothing has been reviewed by counsel.** Privacy policy and terms are drafts with a banner the release gate enforces.
10. **The previously flaky browser spec is fixed, and that is all the evidence there is for it**: it has passed once since the fix (Section 5).
11. **No external security audit**, no penetration test, no CVE process beyond dependency licences.
12. **The console's health page is read-only.** Acknowledge/act actions live in the runbooks, not in the UI.

---

## 11. Follow-up: the gaps this report listed, closed

`v0.12.0-rc.1` was tagged with three partials and one suspected inconsistency. All four were closed after the tag,
in `v0.12.0-rc.2`, and each closure added tests rather than prose.

### 11.1 Whole-account data export (`P-6` → implemented)

`GET /api/account/export` returns one JSON document (`dubverse-account-export/1`) with the caller's profile,
workspaces and roles, projects, media listing, jobs, transcripts, translations, subtitles, owned voices and
consents, subscriptions, invoices, credit ledger, usage events and own audit trail.

The design decisions are the interesting part, because "export everything" is easy to implement badly:

* **Scope is membership, computed in SQL.** Every query's only parameter is the caller's id and every scope is
  a subquery against `workspace_members`, so a bug in the collector cannot widen the export.
* **Other people's identities are not in it.** A co-member appears as a role and a join date. Exporting a
  colleague's e-mail address to every member of a studio is a leak, not a feature, and `manifest.omitted` says so
  instead of leaving a reader to notice the gap.
* **Truncation is loud.** Caps are per collection (1 000 projects, 5 000 segments, …); hitting one sets
  `manifest.truncated` and `X-Export-Truncated: true`.
* **It is operational.** `Content-Disposition: attachment`, `Cache-Control: no-store`, three per hour per user,
  and an `account.exported` audit row carrying the row counts. A profile with a pending deletion request is
  refused — the request to erasure revokes the read too.

Verified by `tests/account-export.test.ts` (11 cases against the real migrations: scope, co-member privacy,
manifests, audit, 401, suspended account, truncation, 429) and `tests/frontend/account-export.test.ts` (6).

### 11.2 Stripe price ids (`P-5` → mechanism complete, still an operator task)

The catalogue's `price_sandbox_*` ids were honest placeholders with no way out: nothing stopped a live deployment
from attempting to charge against an id Stripe has never heard of. `server/billing/prices.js` now resolves price
ids in one place — `STRIPE_PRICE_<CODE>` overrides the seeded row, a malformed value is refused rather than
silently ignored, and live mode answers `503 PRICE_NOT_CONFIGURED` for a placeholder, naming the variable. The
webhook reads the same resolved catalogue, so checkout and `invoice.paid` cannot disagree.

`npm run billing:check` (offline, now part of `npm run verify`) fails when a real price id is committed to git,
when live mode still has placeholders, or when a `STRIPE_PRICE_*` variable matches no sellable code.
`GET /api/admin/health` reports `billing.live_ready` + `required_variables`, shown on the console's providers card.

What remains partial, and cannot be closed in this sandbox: creating the five prices in a live Stripe account,
setting the five variables, and taking one real payment. That is an operator task in §4.

### 11.3 The language catalogue (`P-9` → fixed, and worse than reported)

The landing page rendered `targetLanguages.length || 12`; the fallback was recorded as a cosmetic wart. Writing a
test for it found the real defect: `src/lib/languages.ts` offered Dutch, Turkish and Indonesian — languages the
translation registry does not implement — while omitting Hinglish, Bengali, Tamil and Telugu, which it does. The
hero said "12 target languages" and three of the twelve could not be translated, while four that could were
missing from the picker.

Now: the catalogue equals the generated capability registry (`server/translation-capabilities.json`), Italian is
labelled voice-only (a voice exists, no translation model), the count is derived (`TARGET_LANGUAGE_COUNT`), and
`tests/language-metadata.test.ts` asserts all of it against both generated capability files and against the
published matrix in `docs/SUPPORTED_LANGUAGES.md`.

### 11.4 Housekeeping found on the way

Two lint-ratchet violations and a stale worker version assertion surfaced while re-running `npm run verify`; both
were fixed in code (typed payloads in a test instead of `any`, a package-relative version assertion) rather than by
raising the budget, which rule R11 forbids.

---

## 12. What the first real build found

`rc.2` was the first release whose tag pushed after the deploy workflow existed, so it was the first time the
worker image was ever built. CI run `52116390219`: the release gate passed, the **API image built and pushed** to
GHCR, and the worker image failed at `pip install --no-cache-dir -r requirements.lock.txt` (exit 1).

Two causes, both structural rather than incidental:

1. **The image installed the developer's lock.** `requirements.lock.txt` is a `pip freeze` of the development
   virtualenv, so it carries pytest, ruff, httpx, pgserver and iniconfig into a container that runs customer media.
2. **The interpreter did not match the lock's provenance.** The lock was frozen on Python 3.11; the image said
   `python:3.12-slim`. `pocketsphinx==5.1.1` publishes cp311 wheels only, so pip fell back to the source
   distribution and asked for a compiler and cmake that a slim image does not have.

`rc.3` fixes both: `worker/requirements.runtime.lock.txt` (24 runtime pins, frozen from a clean 3.11 virtualenv),
`python:3.11-slim`, and `worker/tests/test_container_lock.py` — six offline tests that fail if the image lock
gains a dev tool, if the two locks disagree about a version, if a declared runtime dependency is unpinned, if the
Dockerfile installs the wrong lock or moves to an interpreter without wheels, or if the synthesis extras appear
silently. The development lock also gained `opentelemetry-api==1.46.2`, a `fastapi==0.168.5` dependency its old
freeze predated.

The fix is proven, not asserted: run `52117642923` on tag `v0.12.0-rc.3` built and pushed **all three images** (API, worker,
web), and skipped `migrate`, `deploy` and `smoke` — which is the next paragraph working as intended.

**A safety defect surfaced at the same time.** The deploy workflow triggered on `push: tags`, so with environment
secrets configured, tagging a release would have migrated and deployed production with nobody deciding to. `migrate`,
`deploy` and `smoke` now require `workflow_dispatch`: a tag builds, a person deploys. The rule is asserted by a
test rather than by a comment, because comments do not fail builds.

### 12.1 `P-11`: the synthesis extras are not installable as written

Attempting to resolve `worker/requirements-tts.txt` — the ~200 MB of ONNX runtime a local-speech deployment needs —
fails at `mojimoji==0.1.8`: that version does not exist on PyPI (the newest published version is `0.1.3b1`). The
extras are therefore not baked into the worker image, and this release does not pretend otherwise: the Dockerfile
says so, `docs/DOCKER_DEPLOYMENT.md` says so, and this row exists so a buyer sees it before discovering it.

What it means in practice: a deployment that synthesises speech locally needs either a corrected, lock-verified
extras set (someone must resolve it on a machine with disk to spare and re-run the TTS suite) or a hosted TTS
provider (`TTS_PROVIDER` pointing at one). Transcription, translation, rendering and every quality gate work
without the extras.

---

## Appendix A — Reproducing every number in this report

```bash
npm ci
npm run typecheck          # 1
npm run lint:gate          # 2
npx vitest run             # 3  → 420 passed, 35 files
npm run licenses:check     # 6
node scripts/validate-deploy.mjs   # 7 → 126 checks, 0 problems
node scripts/serve-api.mjs --check # 8 → 51 route modules
npm run build              # 9
npm run verify             # 10 → chains 1,2,3,6,7,9 + billing:check
node scripts/check-billing-config.mjs  # price ids, offline
node scripts/release-gate.mjs      # 11 → 42/42 READY

cd worker
env -u ASR_PROVIDER -u TTS_PROVIDER .venv/bin/python -m pytest   # 4 → 505 passed, 1 skipped
.venv/bin/python -m ruff check .                                 # 5 → clean
```

## Appendix B — Documents written or rewritten this phase

`DEPLOYMENT.md`, `OPERATIONS.md`, `INSTALLATION.md`, `DEVELOPMENT_LINUX.md`, `DEVELOPMENT_WINDOWS.md`, `DOCKER_DEPLOYMENT.md`,
`SUPABASE_SETUP.md`, `PROVIDERS.md`, `SUPPORTED_LANGUAGES.md`, `USER_GUIDE.md`, `TROUBLESHOOTING.md`, `API.md`, `PRICING_MODEL.md`,
`DATA_RETENTION.md`, `PRIVACY_POLICY.md`, `TERMS_OF_SERVICE.md`, `VOICE_CONSENT_AND_AUP.md`, `SUPPORT_AND_FEEDBACK.md`,
`BUYER_DOCUMENTATION.md`, `CHANGELOG.md`, plus updates to `README.md`, `SECURITY.md`, `API_CONTRACT.md`,
`IMPLEMENTATION_LEDGER.md`, `ACCEPTANCE_MATRIX.md` and `PHASE_11_QA_REPORT.md`.

## Appendix C — Sign-off

| Question | Answer |
| --- | --- |
| Can this be tagged as a release candidate? | **Yes**, once `node scripts/release-gate.mjs` prints 42/42 READY on the tag commit |
| Can this be sold to a paying customer today? | **No.** Section 8: nothing has run outside this sandbox, and Section 3: quality fails on two content classes |
| What would change that? | One real deployment, one restore drill against it, one alert delivered to a human, and counsel's review of two documents |
| Who should read this first? | The operator who will deploy it (Sections 4 and 8), then the buyer's engineer (Section 2 and Appendix A) |
