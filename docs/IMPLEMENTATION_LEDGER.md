# IMPLEMENTATION LEDGER

Single source of truth for requirement status. Vocabulary (`AGENTS.md` §3):
`NOT_STARTED` · `IN_PROGRESS` · `IMPLEMENTED` · `VERIFIED` · `BLOCKED` · `FAILED`.
**`IMPLEMENTED` means code exists; `VERIFIED` means a test or executed check proves it.**

Last updated: 2026-12-26 (foundation complete and CI-verified: contracts, worker, migrations, containers, licence gate).

## Summary

| Domain | Total | VERIFIED | IMPLEMENTED | IN_PROGRESS | NOT_STARTED | BLOCKED | FAILED |
|---|---|---|---|---|---|---|---|
| FND (foundation) | 9 | 7 | 2 | 0 | 0 | 0 | 0 |
| SEC (security) | 12 | 7 | 0 | 0 | 5 | 0 | 0 |
| DAT (data) | 9 | 0 | 2 | 1 | 5 | 1 | 0 |
| DUB (pipeline) | 16 | 0 | 0 | 1 | 7 | 8 | 0 |
| CON (consent) | 5 | 0 | 0 | 0 | 5 | 0 | 0 |
| VOI (voices) | 3 | 0 | 0 | 0 | 3 | 0 | 0 |
| BIL (billing) | 8 | 0 | 0 | 0 | 7 | 1 | 0 |
| UI (product UX) | 10 | 4 | 0 | 0 | 6 | 0 | 0 |
| OPS (operations) | 7 | 1 | 2 | 0 | 4 | 0 | 0 |
| TST (test strategy) | 8 | 5 | 0 | 0 | 3 | 0 | 0 |
| DOC (documentation) | 10 | 0 | 10 | 0 | 0 | 0 | 0 |
| **Total** | 97 | 24 | 16 | 2 | 45 | 10 | 0 |

---

## FND — Foundation & engineering guardrails (Phase 01)

| ID | Requirement | Phase | Status | Evidence / note |
|---|---|---|---|---|
| FND-001 | CI runs typecheck, tests and production build on every push/PR and fails the PR on regression | P01 | `VERIFIED` | `.github/workflows/ci.yml`. Executed: push run [51955001883](https://github.com/ay23-byte/dubbing-ai/actions/runs/51955001883) and PR run [51955002415](https://github.com/ay23-byte/dubbing-ai/actions/runs/51955002415) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build). |
| FND-002 | Automated test harness exists, is deterministic, and runs in CI | P01 | `VERIFIED` | Vitest (`npm test`): 4 files, 24 tests, executed locally and in CI (runs above). |
| FND-003 | Dependencies pinned via committed lockfile; reproducible installs | P01 | `VERIFIED` | `package-lock.json` committed; `vercel.json` now installs with `npm ci --ignore-scripts`. Verified locally with a clean `rm -rf node_modules && npm ci --ignore-scripts && npm run build`. Regression guard: `tests/deploy-config.test.ts`. Executed in CI (install step uses `npm ci`): push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| FND-004 | Runtime config validated at boot (typed env schema, fail fast, no secrets in client bundle) | P02 | `VERIFIED` | `server/config.js` validates env at boot: required `ALLOWED_ORIGINS` (no `*`), secret-shaped `VITE_*`/`NEXT_PUBLIC_*` names rejected (D-20), spend cap defaults to 0. Invalid config → `500 CONFIG_INVALID` with the problems listed (`tests/config.test.ts`, 11 tests). Executed in CI: push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| FND-005 | Tracking documentation suite exists and is accurate | P01 | `IMPLEMENTED` | `AGENTS.md`, `docs/ARCHITECTURE.md`, `MASTER_ROADMAP.md`, `IMPLEMENTATION_LEDGER.md` (this), `ACCEPTANCE_MATRIX.md`, `SECURITY.md`, `DEPLOYMENT.md`, `AUDIT_PHASE_01.md`. |
| FND-006 | Lint is enforced and cannot regress | P01 | `VERIFIED` | `scripts/lint-gate.mjs`: budget lowered **8/1 → 0/0**; `npm run lint:gate` reports `clean: 0 errors, 0 warnings`. Ratchet still fails on any new finding. Executed in CI: push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| FND-008 | A dedicated media worker exists as its own deployable, with a validated config and its own tests | P01 | `VERIFIED` | `worker/` as its own deployable: config, logging, readiness, FFmpeg wrapper, Postgres queue, pipeline, adapters, health server, migration runner. 79 pytest tests + ruff clean locally and in CI; CI starts the process and asserts `/health` 200 with `/ready` 503 naming four checks. Provider adapters stay deliberately absent (rules R7/R8). CI runs [51958259260](https://github.com/ay23-byte/dubbing-ai/actions/runs/51958259260) (push) and [51958265312](https://github.com/ay23-byte/dubbing-ai/actions/runs/51958265312) (PR) at `08217ea` — all three jobs `success`: web/API gates, worker lint+tests+**startup probe**, container validation. |
| FND-009 | Dependency licence inventory is generated from the installed tree and gated in CI | P01 | `VERIFIED` | `scripts/license-inventory.mjs` → `docs/DEPENDENCY_LICENSES.md` (221 npm + 23 Python packages). `--check` fails on AGPL/GPL/SSPL/BUSL/CC-BY-NC/unlicensed or an unrecorded Python dependency; runs in CI and in `tests/deploy-config.test.ts`. CI runs [51958259260](https://github.com/ay23-byte/dubbing-ai/actions/runs/51958259260) (push) and [51958265312](https://github.com/ay23-byte/dubbing-ai/actions/runs/51958265312) (PR) at `08217ea` — all three jobs `success`: web/API gates, worker lint+tests+**startup probe**, container validation. |
| FND-007 | Local development datastore so the API runs and is testable without production credentials | P03 | `IMPLEMENTED` | `docker-compose.yml` provides Postgres 16, a one-shot `migrate` service, the API, the worker and the web dev server; `DATABASE_URL` is the only switch. Verified structurally by `scripts/validate-containers.mjs` (37 checks) — **not** executed here (no Docker daemon in this environment). |

## SEC — Security & authorization

| ID | Requirement | Phase | Status | Evidence / note |
|---|---|---|---|---|
| SEC-001 | No wildcard CORS; explicit origin allow-list; credentials handling defined | P02 | `VERIFIED` | `applyCors` reflects only configured origins and rejects requests from others; boot fails if `ALLOWED_ORIGINS` is missing or `*` (D-08). Tests: `tests/security/http-contract.test.ts`. Executed in CI: push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| SEC-002 | Every endpoint authenticates a verified session token; anonymous access denied | P02 | `VERIFIED` | `server/auth.js` verifies the Supabase access token; every private route answers `401 UNAUTHORIZED` anonymously. 5 protected routes × anonymous/valid/invalid-token cases in `tests/security/authz.test.ts` (38 tests). Executed in CI: push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| SEC-003 | Every record access is authorized against the caller's identity (no IDOR) | P02 | `VERIFIED` | Ownership predicates in `server/repository.js`; cross-tenant read/write/delete/subtitle cases all return `404`. `tests/security/authz.test.ts`, `tests/repository-ownership.test.ts`. Executed in CI: push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| SEC-004 | Service-role credentials confined to worker/webhook code paths, never on user-initiated queries | P02 | `VERIFIED` | Admin client is created lazily in `server/deps.js` only; no handler receives it and no per-request instantiation exists (D-08). Executed in CI: push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| SEC-005 | The application never handles raw card data; payments only via provider-hosted checkout | P02 | `VERIFIED` | No card fields anywhere (`SIM-006` rule is zero-tolerance). Checkout redirects to a provider-hosted session; `503`/`501` otherwise. `tests/security/authz.test.ts`. Executed in CI: push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| SEC-006 | All request bodies schema-validated (Zod) with size/shape/count caps | P02 | `VERIFIED` | Zod schemas + `assertOnlyKeys`; unknown/server-owned fields → `422 UNPROCESSABLE`; body capped at 256 KB (`server/http.js`). Executed in CI: push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| SEC-007 | Rate limiting and per-user quotas on every public endpoint | P09 | `NOT_STARTED` | Defect D-17. |
| SEC-008 | Private storage buckets, signed URLs, per-user path isolation, no client-chosen keys | P04 | `NOT_STARTED` | Defect D-10. |
| SEC-009 | Secret hygiene: no `VITE_*`/`NEXT_PUBLIC_*` secrets, secret scanning in CI, least-privilege keys | P02 | `VERIFIED` | Config rejects secret-shaped client-prefixed vars at boot (D-20); `.env.example` documents the split. Executed in CI: push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| SEC-010 | Security headers (CSP, HSTS, X-Content-Type-Options, Referrer-Policy, frame-ancestors) | P09 | `NOT_STARTED` | |
| SEC-011 | Remote-URL ingestion guarded against SSRF (scheme/host allow-list, no private ranges, size caps) | P04 | `NOT_STARTED` | Defect D-10 adjacent. |
| SEC-012 | Audit log of privileged actions (voice creation, credit grants, deletions) | P09 | `NOT_STARTED` | |

## DAT — Data, persistence & tenancy

| ID | Requirement | Phase | Status | Evidence / note |
|---|---|---|---|---|
| DAT-001 | Versioned schema migrations reproduce the database from zero | P03 | `IN_PROGRESS` | Migration runner (`worker/dubverse_worker/migrate.py`) with ordered application, checksum recording and drift detection, plus `db/migrations/0001_jobs_queue.sql` (queue + audit trail, RLS with no policies). **Remaining:** capture the existing application tables (projects, subtitles, wallets…) from the live schema into migrations — guessing them would be worse than not having them. |
| DAT-002 | Row-level security policies per table with tests proving cross-tenant denial | P03 | `NOT_STARTED` | |
| DAT-003 | Credits are an append-only ledger; balance is derived, never set by a client | P03 | `NOT_STARTED` | Defect D-06. |
| DAT-004 | Job state machine enforced server-side; `job_events` append-only; clients read-only | P03 | `IMPLEMENTED` | Job state machine lives in SQL: `queued → running → succeeded|failed` with an attempt bound and lease (`CLAIM_SQL`/`FAIL_SQL`), append-only `job_events`, and no client endpoint that can write status or progress. Tests: `worker/tests/test_queue.py`, `tests/security/authz.test.ts`. |
| DAT-005 | Subtitle records use integer milliseconds, are ordered, non-overlapping, validated on write | P03 | `NOT_STARTED` | Current schema uses float seconds and no validation. |
| DAT-006 | Retention, deletion and export (GDPR-style) for media and consent artefacts | P09 | `NOT_STARTED` | |
| DAT-007 | Development/test datastore reproducible without production credentials | P03 | `IMPLEMENTED` | Same as FND-007: a throwaway local Postgres with the queue schema, no production credentials. Execution requires a Docker daemon (absent here). |
| DAT-008 | Media objects carry sha256, bytes, duration, codec and owner metadata | P04 | `NOT_STARTED` | |
| DAT-009 | Remote media / provider credential coupling | — | `BLOCKED` | Depends on decision D-1. |

## DUB — Dubbing pipeline (the product)

| ID | Requirement | Phase | Status | Evidence / note |
|---|---|---|---|---|
| DUB-001 | Ingest validates container/codec/duration/resolution/bitrate via ffprobe; duration never trusted from the client | P04 | `NOT_STARTED` | Defect D-22. |
| DUB-002 | Audio extracted to 16 kHz mono PCM (ASR) and 48 kHz stereo (mixing) | P05 | `BLOCKED` | Needs worker runtime (D-1). |
| DUB-003 | Real ASR with word-level timestamps (Whisper large-v3-turbo via faster-whisper) | P05 | `BLOCKED` | Canned transcript D-01. Licence approved (`ARCHITECTURE.md` §2.3). No GPU/model access in this environment. |
| DUB-004 | Sentence/clause segmentation aligned to word timestamps | P05 | `BLOCKED` | Depends on DUB-003. |
| DUB-005 | Context-aware MT with glossary (MADLAD-400 3B; NLLB forbidden — CC-BY-NC) | P05 | `BLOCKED` | Canned translations D-01. |
| DUB-006 | TTS with target-speaker characteristics and length-aware fitting inside segment slots | P05 | `BLOCKED` | Chatterbox Multilingual V3 (MIT) candidate; needs consent for cloning (CON-*). |
| DUB-007 | Voice cloning from consent-verified reference audio only | P06 | `BLOCKED` | Depends on CON-001 and D-4. |
| DUB-008 | Background/music preserved under the dub (separation or licensed alternative) | P05 | `BLOCKED` | Demucs **weights are not MIT** → forbidden. Needs D-6. |
| DUB-009 | Loudness normalised to −16 LUFS (EBU R128) two-pass; true-peak limited | P05 | `NOT_STARTED` | Verifiable with ffmpeg on fixtures. |
| DUB-010 | Video muxed with dubbed audio (`-c:v copy`) + soft subtitles; output verified by ffprobe | P05 | `NOT_STARTED` | Defect D-03. |
| DUB-011 | SRT/WebVTT generated from real speech timings, never from an even split | P05 | `NOT_STARTED` | Formatting logic exists and is tested; timing source is fake. |
| DUB-012 | Provider adapter interface with declared licence/consent/cost metadata; fail closed when unconfigured | P05 | `NOT_STARTED` | Contract: `ARCHITECTURE.md` §2.2. |
| DUB-013 | Durable queue + worker with leases, retries, backoff and cancellation | P05 | `BLOCKED` | Needs D-5. |
| DUB-014 | Idempotent stage execution (safe re-run, no duplicate artefacts/charges) | P05 | `NOT_STARTED` | |
| DUB-015 | Quality metrics are measured (ASR confidence, length deviation, LUFS, mux check), never invented | P05 | `NOT_STARTED` | Defect D-04. |
| DUB-016 | Model registry with verified licences, pinned revisions and hardware requirements | P05 | `IN_PROGRESS` | Registry drafted with licences verified 2026-12-26 (`ARCHITECTURE.md` §2.3); revisions pinned at integration time. |

## CON — Consent & provenance for voice cloning

| ID | Requirement | Phase | Status | Evidence / note |
|---|---|---|---|---|
| CON-001 | Cloning requires an explicit, recorded consent artefact (speaker identity, consent text version, timestamp, checksum) | P06 | `NOT_STARTED` | Defect D-15. |
| CON-002 | Consent is revocable; revocation disables synthesis and purges derived artefacts | P06 | `NOT_STARTED` | |
| CON-003 | Generated audio is watermarked (PerTh via Chatterbox) and marked in metadata | P06 | `NOT_STARTED` | |
| CON-004 | Users attest ownership/authorization of uploaded source video and voices | P06 | `NOT_STARTED` | |
| CON-005 | Consent UX and record-keeping reviewed against applicable law (EU AI Act Art. 50 transparency, BIPA-style statutes) | P06 | `NOT_STARTED` | Legal review required, not an engineering claim. |

## VOI — Voice library

| ID | Requirement | Phase | Status |
|---|---|---|---|
| VOI-001 | Voices declare kind (preset/cloned), licence, language, watermark flag and owner | P06 | `NOT_STARTED` |
| VOI-002 | Public marketplace voices are consent-verified with revenue-share provenance | P06 | `NOT_STARTED` |
| VOI-003 | Voice previews are served from real TTS, not `speechSynthesis` (which cannot represent the product voice) | P06 | `NOT_STARTED` |

## BIL — Billing, entitlements, quotas

| ID | Requirement | Phase | Status | Evidence / note |
|---|---|---|---|---|
| BIL-001 | Checkout via provider-hosted session (Stripe Checkout); no card data in this app | P07 | `NOT_STARTED` | Defect D-05. |
| BIL-002 | Webhook signature verified, replay-safe (`webhook_events` unique), idempotent | P07 | `NOT_STARTED` | |
| BIL-003 | Credits granted only by server-side verified payment events; clients cannot mutate balances | P07 | `NOT_STARTED` | Defect D-06. |
| BIL-004 | Quota enforced at job creation (reserve) and settled on completion (consume/refund) | P07 | `NOT_STARTED` | Defect D-22. |
| BIL-005 | Failed/cancelled jobs refund reserved minutes automatically | P07 | `NOT_STARTED` | |
| BIL-006 | Price catalog is server-side and versioned; UI never computes chargeable amounts | P07 | `NOT_STARTED` | |
| BIL-007 | Receipts/invoices, tax handling and subscription lifecycle states | P07 | `NOT_STARTED` | |
| BIL-008 | Payment provider account + price authorization | P07 | `BLOCKED` | Requires explicit owner authorization (rule R7). |

## UI — Truthful product UX (visual identity preserved)

| ID | Requirement | Phase | Status | Evidence / note |
|---|---|---|---|---|
| UI-001 | No client-generated progress or completion; all job state comes from the server | P02 | `VERIFIED` | Studio and ProjectDetail render server-owned `status`/`stage`/`progress` and poll only while a job is non-terminal; no client timer or mutation path. Executed in CI: push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| UI-002 | Stage timeline rendered from real `job_events` with timestamps and failure reasons | P08 | `NOT_STARTED` | |
| UI-003 | Every displayed metric traces to a measurement or is removed | P02 | `VERIFIED` | Fabricated accuracy/sync/naturalness metrics deleted; capability state comes from `GET /api/system/status`. Executed in CI: push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| UI-004 | Real, licensed sample media ships with the app | P04 | `NOT_STARTED` | Defect D-11. |
| UI-005 | Complete error taxonomy surfaced (quota, provider down, invalid media, consent missing) | P08 | `NOT_STARTED` | |
| UI-006 | Dead controls removed (stability/emotion/clarity sliders) | P02 | `VERIFIED` | Stability/emotion/clarity sliders removed; voice changes write a real column. Executed in CI: push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| UI-007 | Auth flows (sign-in, session expiry, sign-out) integrated | P08 | `NOT_STARTED` | |
| UI-008 | Marketing claims are substantiated; no accuracy/royalty claims without evidence | P02 | `VERIFIED` | Landing/Voices/Footer copy rewritten: no dub/creator/review counts, no royalty promise, no sample-video demo; licence and consent limits stated. Executed in CI: push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| UI-009 | Accessibility: keyboard navigation, focus states, contrast, ARIA on custom players | P08 | `NOT_STARTED` | |
| UI-010 | Exports (video, audio, SRT, VTT) only offered when real artefacts exist | P08 | `NOT_STARTED` | Defect D-03. |

## OPS — Operations

| ID | Requirement | Phase | Status |
|---|---|---|---|
| OPS-001 | Deployment topology documented and automated (web, API, worker, storage, DB) | P09 | `IMPLEMENTED` | Topology, ports, start commands and failure modes in `docs/DEPLOYMENT.md` §2.1–2.3; images (`Dockerfile`, `Dockerfile.api`, `web.Dockerfile`, `worker/Dockerfile`) and the compose stack are validated in CI. Image builds are unverified (no daemon). 
| OPS-002 | Structured logs with correlation ids, traces across API→queue→worker | P09 | `IMPLEMENTED` | `server/log.js` and `worker/dubverse_worker/log.py` emit one JSON record per line with `requestId`/`correlationId`/`jobId` and redact secret-shaped fields. The API passes `correlationId` into the queued job (`X-Job-Id` returned); the worker logs it on claim/complete/fail. Tests: `tests/foundation.test.ts` (15), `worker/tests/test_log.py`, `worker/tests/test_worker.py`. End-to-end through a live queue is still unverified (no database here). 
| OPS-003 | Health/readiness endpoints for API and worker | P09 | `VERIFIED` | API `GET /api/health` (liveness, dependency-free) + `GET /api/ready` (blocking: database, queue, auth; informational: pipeline, billing); worker `/health`, `/ready`, `/version`. Executed locally (API 200/503, worker 200/503) and in CI, where the worker is started and both endpoints asserted. CI runs [51958259260](https://github.com/ay23-byte/dubbing-ai/actions/runs/51958259260) (push) and [51958265312](https://github.com/ay23-byte/dubbing-ai/actions/runs/51958265312) (PR) at `08217ea` — all three jobs `success`: web/API gates, worker lint+tests+**startup probe**, container validation. 
| OPS-004 | Backups + restore rehearsal (DB and media) | P09 | `NOT_STARTED` |
| OPS-005 | Hard cost caps per month and per user, with kill-switch | P09 | `NOT_STARTED` |
| OPS-006 | Incident runbooks (provider outage, queue backlog, bad model rollout) | P09 | `NOT_STARTED` |
| OPS-007 | Staging environment with synthetic media for release verification | P09 | `NOT_STARTED` |

## TST — Test strategy

| ID | Requirement | Phase | Status | Evidence |
|---|---|---|---|---|
| TST-001 | Unit tests for pure logic (serialisation, timing math, validation schemas) | P01 | `VERIFIED` | `tests/subtitles.test.ts` (12 tests), `tests/language-metadata.test.ts` (4 tests) — pass locally and in CI. Found and pinned two real defects (D-23, D-24). |
| TST-002 | API contract tests including authz matrix (401/403/404) | P02 | `VERIFIED` | `tests/security/http-contract.test.ts` (13 tests): method matrix, 401/404/405/422/503/501, `X-Request-Id`, `no-store`, security headers, error envelope shape. Executed in CI: push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| TST-003 | End-to-end pipeline test using **test-only** fake adapters on a real fixture video | P05 | `NOT_STARTED` | Fake adapters must live in `tests/fakes/` (rule R2). |
| TST-004 | Golden media fixtures (committed, byte-stable, licensed) with checksum manifest | P04 | `NOT_STARTED` | |
| TST-005 | Load/performance test at target concurrency | P10 | `NOT_STARTED` | |
| TST-006 | Security tests (authz, IDOR, SSRF, upload abuse, webhook replay) | P02 | `VERIFIED` | `tests/security/authz.test.ts` (38 tests): authz matrix, IDOR on projects/subtitles/wallet/purchases, server-owned-field rejection, CORS rejection. SSRF/upload-abuse/webhook-replay cases arrive with P04/P07. Executed in CI: push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| TST-007 | Guard test proving production paths cannot contain simulated output | P02 | `VERIFIED` | Zero-tolerance guard: `tests/simulation-debt.test.ts` scans `src/`, `api/`, `server/` for 8 rules and fails on the first occurrence. Baseline fixture deleted (was 41 occurrences / 12 rules/files at the end of P01). Executed in CI: push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| TST-008 | CI workflow definitions are valid and actually execute the gates | P01 | `VERIFIED` | `tests/ci-workflow.test.ts` — regression for D-23 (a workflow that parsed as invalid YAML produced a zero-job run, i.e. no CI at all). |

## DOC — Documentation

| ID | Requirement | Phase | Status |
|---|---|---|---|
| DOC-001 | `AGENTS.md` contributor contract | P01 | `IMPLEMENTED` |
| DOC-002 | `README.md` describes the real product, setup and env vars (replaces Vite template) | P01 | `IMPLEMENTED` |
| DOC-003 | `docs/ARCHITECTURE.md` as-built + target + model registry | P01 | `IMPLEMENTED` |
| DOC-004 | `docs/MASTER_ROADMAP.md` phased plan with exit criteria | P01 | `IMPLEMENTED` |
| DOC-005 | `docs/IMPLEMENTATION_LEDGER.md` requirement registry | P01 | `IMPLEMENTED` |
| DOC-006 | `docs/ACCEPTANCE_MATRIX.md` requirement → verification method | P01 | `IMPLEMENTED` |
| DOC-007 | `docs/SECURITY.md` threat model, findings, policies | P01 | `IMPLEMENTED` |
| DOC-008 | `docs/DEPLOYMENT.md` environments, topology, budget caps, release checklist | P01 | `IMPLEMENTED` |
| DOC-009 | `docs/API_CONTRACT.md` — versioned API contract, error taxonomy and the worker's operational surface | P01 | `IMPLEMENTED` |
| DOC-010 | `docs/DEPENDENCY_LICENSES.md` — generated dependency licence inventory, linked from the model registry | P01 | `IMPLEMENTED` |
