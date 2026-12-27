# Changelog

All notable changes to this project. Versions follow [Semantic Versioning](https://semver.org/); the release
candidate in this file is `v0.12.0-rc.3`, produced by Phase 12 and its follow-up.

The rule for this file: **a version is only listed as released when the release gate passed for it**, and a
number that was measured is written as a number. Where something is unverified, it says so.

---

## [v0.12.0-rc.3] — 2026-12-27 — release candidate (the image actually builds)

The `rc.2` tag triggered the deploy workflow for the first time. It ran the release gate, then failed building
the worker image — which is exactly what a build job is for. Two defects, both fixed here, plus a safety guard
the failure exposed.

### Fixed — the worker image could not build

- **`worker/requirements.runtime.lock.txt`** (new): 24 runtime pins, frozen from a clean Python 3.11 virtualenv
  containing only `requirements.txt`. The image was installing the *development* lock, which drags pytest, ruff,
  httpx, pgserver and iniconfig into a container that runs customer media.
- **`worker/Dockerfile`** now uses `python:3.11-slim` — the interpreter the lock was frozen from. On 3.12,
  `pocketsphinx==5.1.1` has no wheel, so pip falls back to a source build that needs a compiler a slim image does
  not have. That is the exact failure CI reported (`pip install -r requirements.lock.txt` → exit 1).
- **`opentelemetry-api==1.46.2`** added to the development lock: it is a transitive dependency of
  `fastapi==0.168.5` that the old freeze predates. The two locks now agree on every shared pin.
- **`worker/tests/test_container_lock.py`** (6 tests): exact pins, no development tools in the image lock,
  agreement between the two locks, every declared runtime dependency pinned, the Dockerfile installs the runtime
  lock on a base image that has wheels for it, synthesis extras are absent *and* the Dockerfile says why.

### Fixed — a tag push could have migrated a production database

- `.github/workflows/deploy.yml` ran `gate → build → migrate → deploy → smoke` on `push: tags`. With environment
  secrets configured, tagging a release would have migrated and deployed production with nobody deciding to.
  `migrate`, `deploy` and `smoke` now carry `if: github.event_name == 'workflow_dispatch'`: **a tag builds, a
  person deploys.** Asserted by a test, not a comment.

### Known, and stated as known

- `worker/requirements-tts.txt` is **not installable as written** (`mojimoji==0.1.8` does not exist on PyPI; the
  newest published version is 0.1.3b1). The synthesis extras are therefore not baked into the worker image, and a
  local-speech deployment needs either a corrected, lock-verified extras set or a hosted TTS provider. Recorded
  as `P-11` in `docs/PHASE_12_RELEASE_REPORT.md`.
- ~~The worker image has not yet completed a build.~~ Fixed and proven: run `52117642923` built and pushed
  API, worker and web images.

### Verified

| Check | Result |
| --- | --- |
| `npm run verify` | PASS |
| Vitest | 420 passed in 35 files |
| Worker pytest | **511 passed, 1 skipped** (505 + 6 container-lock tests) |
| `worker/Dockerfile` build | **PASS** — run [52117642923](https://github.com/ay23-byte/dubbing-ai/actions/runs/52117642923) built and pushed all three images; `migrate`/`deploy`/`smoke` skipped by design |
| `node scripts/release-gate.mjs` | 42/42 gates, READY for `0.12.0-rc.3` |

## [v0.12.0-rc.2] — 2026-12-27 — release candidate (follow-up)

Closes the three gaps the Phase 12 audit listed as partial, and one more the new tests found.

### Added — whole-account data export

- **`GET /api/account/export`** returns the caller's whole account as one JSON document
  (`dubverse-account-export/1`): profile, workspaces and roles, projects, media listing, jobs, transcripts,
  translations, subtitles, owned voices and consents, subscriptions, invoices, credit ledger, usage and the
  caller's own audit trail. Scope is workspace membership, derived in SQL from `workspace_members` with the
  caller's id as the only parameter — there is no request field that names another user.
- **Honest manifest.** `manifest.row_counts`, `manifest.limits`, `manifest.truncated` and `manifest.omitted`
  state what was included, what hit a cap, and what was left out and why (co-members' identities, media bytes,
  job payloads, anti-abuse records). `X-Export-Truncated` carries the same fact as a header.
- **Operational behaviour.** `Content-Disposition: attachment`, `Cache-Control: no-store`, three exports per
  hour per user, audited as `account.exported` with row counts; a profile that has requested deletion is refused.
- **Console.** Settings → Account → *Download my data*, with a busy state and an explicit message when the
  document was capped.
- **Tests:** 11 against the real migrations (scope, co-member privacy, manifests, audit, 429, truncation) and 6
  in the browser helper (filename from `Content-Disposition`, truncation, error codes, no download on failure).

### Added — Stripe price ids are configurable, and placeholders cannot be sold live

- **`server/billing/prices.js`** is the single resolution point for price ids: `STRIPE_PRICE_<CODE>` overrides
  the seeded row, a malformed value is a `500 PRICE_CONFIG_INVALID` instead of a silent fallback, and
  `BILLING_MODE=live` refuses to create a checkout for an item still on a `price_sandbox_*` id
  (`503 PRICE_NOT_CONFIGURED`, naming the variable). The webhook reads the same resolved catalogue, so a
  checkout and its `invoice.paid` event cannot disagree.
- **`npm run billing:check`** (offline, part of `npm run verify`) prints every item and its source, and fails
  when a real price id is committed to git, when live mode still has placeholders, or when a `STRIPE_PRICE_*`
  variable matches no code.
- **`GET /api/admin/health`** gained `billing: { mode, live_ready, placeholders, required_variables }`, rendered
  on the console's providers card.
- **Docs:** `docs/PRICING_MODEL.md` §8, `docs/DEPLOYMENT.md` (variables + audit command),
  `deploy/production/.env.production.example` (five variables, with the reason they are not committed).
- **Tests:** 15 unit tests for resolution, refusal and the audit; 2 route-level cases proving a live checkout of
  a placeholder answers 503 and that an override actually changes what is sent to the provider.

### Fixed — the language catalogue disagreed with the engine

- `src/lib/languages.ts` offered Dutch, Turkish and Indonesian, which no engine implements, and was missing
  Hinglish, Bengali, Tamil and Telugu, which are implemented. It now equals the generated capability registry
  (`server/translation-capabilities.json`), and `tests/language-metadata.test.ts` asserts that equality.
- Italian is labelled **voice-only**: the voice library can speak it, the translation registry cannot produce it,
  so it is not a dubbing target (`VOICE_ONLY_LANGUAGE_META`, and the card shows a name instead of a bare `it`).
- The landing page's target-language count is now derived (`TARGET_LANGUAGE_COUNT`, 12) instead of
  `targetLanguages.length || 12`, so the first paint cannot state a number the catalogue does not support.
- `docs/SUPPORTED_LANGUAGES.md` states the two matrices explicitly (13 translation languages, 9 voice languages,
  12 dubbing targets) and marks Italian as voice-only.

### Fixed — the flaky studio deletion spec

- `tests/e2e/studio.spec.ts:17` clicked an in-page confirm button "if visible". Deletion is confirmed by
  `window.confirm`, so on a slower runner the locator resolved to a button that had already gone and the click
  waited out the 60 s timeout (CI runs `52108047007`, `52115588797`). It now accepts the native dialog and waits
  for the row to disappear. Fixed rather than re-run.

### Changed

- `npm run verify` now also runs `npm run billing:check`.
- Route surface: 51 modules (was 50).

### Verified

| Check | Result |
| --- | --- |
| `npm run verify` (typecheck, lint gate, tests, licences, deploy plan, billing audit, build) | PASS |
| Vitest | **420 passed in 35 files** (was 380 in 32) |
| Worker pytest | 505 passed, 1 skipped |
| `node scripts/validate-deploy.mjs` | 126 checks, 0 problems |
| `node scripts/serve-api.mjs --check` | 51 route modules |
| `node scripts/release-gate.mjs` | 42/42 gates, READY for `0.12.0-rc.2` |
| CI run [52115881506](https://github.com/ay23-byte/dubbing-ai/actions/runs/52115881506) on `f2a124a` | 4/4 jobs success, including the browser suite with the fixed spec |

## [v0.12.0-rc.1] — 2026-12-26 — release candidate

Production deployment preparation, observability and the final release-readiness audit.

### Added — deployment

- **Production topology** in `deploy/production/docker-compose.production.yml`: API, CPU worker, optional GPU
  worker (`--profile gpu`), one-shot migrations, static web image, optional Prometheus/Alertmanager
  (`--profile observability`), no container-local database.
- **Kubernetes manifests** in `deploy/k8s/`: namespace with restricted pod security, config and secret shape,
  migration Job, API Deployment with liveness on `/api/health` and readiness on `/api/ready`, CPU and GPU
  worker Deployments, HPAs, PodDisruptionBudgets, Ingress with forced HTTPS and HSTS, NetworkPolicies that keep
  the workers unreachable from anything but Prometheus.
- **Production API image** (`Dockerfile.api.prod`): production dependencies only, non-root, healthcheck, and a
  new production entrypoint `scripts/serve-api.mjs` with request timeouts, graceful shutdown and a startup
  route self-test (`--check` loads all 50 route modules at that tag).
- **TLS edge** (`deploy/nginx-tls.conf`): HTTP→HTTPS 308, TLS 1.2+, HSTS, CSP and the rest of the security
  headers, same-origin `/api` proxying, 2 GB body cap, rate limiting.
- **Deployment workflow** (`.github/workflows/deploy.yml`): `gate → build → migrate → deploy → smoke`, per
  environment secrets, serialised deploys, an explicit rollback path, and fail-closed credential checks.
- **Deployment validation** (`scripts/validate-deploy.mjs`): 126 structural assertions over the compose file,
  manifests, alert rules, scrape config, TLS config, Dockerfile and workflow. Wired into `npm run verify`.
- **Smoke test** (`scripts/smoke-deploy.mjs`): asserts liveness, readiness, **and** that a worker is alive when
  jobs are waiting — the failure a green API hides.
- **Backups and restore** (`scripts/db-backup.mjs`, `scripts/db-restore.mjs`, `scripts/db-backup-lib.mjs`):
  logical JSON dump with a sha256 manifest, restore in one transaction, checksum refusal, and a verified drill.

### Added — observability

- **`GET /metrics` on the worker**: Prometheus text with queue depth by status, oldest queued age, failures in
  24 h, open dead letters, job duration, worker liveness vs stale heartbeats, per-capability readiness, spend,
  storage and process footprint. A scrape that cannot read the database returns `503` — never a reassuring zero.
- **`GET /api/admin/health` and `/api/admin/usage`**: the same facts as JSON for the console, platform-admins
  only, read-only by construction.
- **Admin health dashboard** (`/admin/health`): verdict (`operational` / `degraded` / `not processing` /
  `unknown`), queue, failures, workers, spend, storage, provider configuration and the alert catalogue.
- **Alert rules** (`deploy/alerts/dubverse.rules.yml`): 9 rules with non-zero `for:` windows, severities and
  runbook links, threshold-matched to the dashboard.
- **Operations runbook** (`docs/OPERATIONS.md`): every alert, what it means, and what to do — including the
  restore procedure.

### Added — documentation

README rewritten; `docs/INSTALLATION.md`, `DEVELOPMENT_LINUX.md`, `DEVELOPMENT_WINDOWS.md`,
`DOCKER_DEPLOYMENT.md`, `SUPABASE_SETUP.md`, `PROVIDERS.md`, `API.md`, `USER_GUIDE.md`, `TROUBLESHOOTING.md`,
`OPERATIONS.md`, `DATA_RETENTION.md`, `PRIVACY_POLICY.md` (draft), `TERMS_OF_SERVICE.md` (draft),
`VOICE_CONSENT_AND_AUP.md`, `SUPPORT_AND_FEEDBACK.md`, `SUPPORTED_LANGUAGES.md`, `PRICING_MODEL.md`,
`BUYER_DOCUMENTATION.md`, and a rewritten `DEPLOYMENT.md`.

### Changed

- **Rendered files now carry a synthetic-media disclosure** in container metadata (`comment` and
  `description`), written from the voice engine's own consent text rather than a hard-coded string.
- **Marketing copy corrected** on the landing page, footer and voice page: "12 languages" now states that
  English is the verified language; the claim that the picker "never promises more than the engine can
  deliver" was false and is gone; "generated audio is watermarked" was true only for the Chatterbox provider
  and is now described as a metadata tag; a limitations section lists the measured weaknesses with numbers.
- `Dockerfile.api` is now explicitly a development image; production uses `Dockerfile.api.prod`.
- `scripts/dev-api.mjs` is a thin wrapper over a shared transport (`server/http-adapter.js`), so development
  and production run the same routing code.

### Fixed (found during Phase 12)

- `serve-api.mjs` refused to start outside `NODE_ENV=production` but the check ran *after* the socket opened;
  moved before `listen()`.
- The GPU worker had no liveness probe, so a wedged GPU process looked healthy to the kubelet.
- The compose observability profile mounted Prometheus rules from a path that did not exist.
- The restore drill failed on `profiles` because inserting `auth.users` fires the profile trigger; the restore
  now reconciles the trigger's row instead of colliding with it.

### Verification for this candidate

| Item | Result |
|---|---|
| `npm run verify` (typecheck, lint gate, 380 Vitest cases in 32 files, licences, deploy plan, build) | PASS |
| Worker suite (`env -u ASR_PROVIDER -u TTS_PROVIDER pytest`) | 505 passed, 1 skipped |
| Deployment plan (`node scripts/validate-deploy.mjs`) | 126 checks, 0 problems |
| Backup/restore drill (`tests/backup-restore.test.ts`) | 5 cases PASS |
| Real dubbing acceptance (Phase 11, `b59e360`) | en-US PASS (WER 0.315, TTS CER 0.019, RTF 1.06–1.32); noisy PASS; multi-speaker FAIL; educational FAIL; ja FAIL (RTF 1.85–1.89) |
| Container image builds | **NOT VERIFIED** — no Docker daemon in this environment |
| Live deployment | **NOT DEPLOYED** — no cloud account, domain or cluster attached |

---

## [v0.11.0] — 2026-12-24 — QA and acceptance

- 30 case-executions of the acceptance harness across 14 distinct configuration cells; thresholds
  pre-registered in `docs/phase11/thresholds.json`.
- Three consecutive full-pipeline runs on identical fixtures produced identical verdicts and identical metric
  digests; 120 s and 300 s extended runs added RTF 0.864–1.396 and a 1 744 MB peak.
- 17 defects found and fixed (`QA-001`…`QA-017`), each with a regression test; the delivered file's loudness
  was wrong (−17.0 LUFS) until QA-011.
- Security: 4 dependency advisories closed, 1 response-contract hole fixed.
- Report: `docs/PHASE_11_QA_REPORT.md`. Evidence: `docs/phase11/`.

## [v0.10.0] — 2026-12-23 — billing, commerce and sandbox

- Stripe-shaped sandbox provider, checkout sessions, subscriptions, credit ledger, invoices, webhooks with
  HMAC verification and replay protection, billing reports and reconciliation.
- Entitlements enforced before any row is written; concurrent jobs cannot overspend credits.

## [v0.09.0] — 2026-12-22 — render, exports and subtitles

- FFmpeg muxing with stream-copy video, loudness mastering to −14 LUFS, true-peak limiting, SRT/WebVTT,
  soft and burned captions, seven render gates.

## [v0.08.0] — 2026-12-21 — durable pipeline

- Jobs as rows, stages as checkpoints, leases with heartbeats, exponential backoff, pause/cancel/redrive,
  dead letters, worker pools (`cpu`/`gpu`), reaper.

## [v0.07.0] — 2026-12-20 — translation engine

- Local NLLB translation across 13 languages, glossaries, tone, entity preservation, chrF/TER evaluation.

## [v0.06.0] — 2026-12-19 — voice engine

- Kokoro/Piper/eSpeak synthesis, per-language voice catalogue, pronunciation, TTS cache, consent model.

## [v0.05.0] — 2026-12-18 — speech and media

- PocketSphinx and faster-whisper adapters, WER/CER metrics, media ingest with magic-byte sniffing.

## [v0.04.0] — 2026-12-17 — uploads and transcripts

- Signed uploads, transcript editing with attribution, subtitle generation.

## [v0.03.0] — 2026-12-16 — durable schema

- Migrations 0001–0013 with checksums, RLS on every tenant table, tenancy functions.

## [v0.02.0] — 2026-12-15 — tenancy and API kernel

- Route kernel, contracts validated before sending, JWT verification, workspaces, members, invites, audit log.

## [v0.01.0] — 2026-12-14 — foundation

- Vite SPA, Node API, worker skeleton, health/readiness, configuration that fails closed.
