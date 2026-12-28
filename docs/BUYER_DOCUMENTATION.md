# Buyer documentation — handover package

This is the document a buyer, a technical due-diligence team or an incoming engineer reads before touching the
repository. It describes what exists, how to reproduce it, what it costs to run, what is verified and **what is not
built**. Every claim names the file or command that proves it. Where something is missing, the section says so instead
of describing the intention.

The release verdict is [`docs/PHASE_18_FINAL_AUDIT.md`](PHASE_18_FINAL_AUDIT.md). The requirement registry is
[`docs/IMPLEMENTATION_LEDGER.md`](IMPLEMENTATION_LEDGER.md) (358 requirements, each with a status and evidence).

**Current version:** `0.18.0-rc.1` — a release candidate, not a release. `npm run release:gate` passes 42/42 mandatory
gates and lists six things it cannot verify in this environment (image builds, a live deployment, real Supabase
tokens, TLS issuance, a real pager, GPU execution).

---

## 1. What the product is

A self-hostable AI video-dubbing application. A user uploads a video, the pipeline validates it by its bytes, extracts
audio, transcribes it with timing, translates the transcript, synthesises the translated speech in a chosen voice,
fits each segment into its original time slot, masters the result to broadcast loudness, mixes it back under the
preserved background, renders a new video with synchronised subtitles, and offers the result for download. Around that
sit accounts, workspaces, projects, entitlements, credits, retention and deletion.

Two facts shape everything else:

- **Every engine is local.** Recognition (PocketSphinx / faster-whisper), translation (NLLB / OPUS-MT), synthesis
  (Kokoro), separation, mixing and rendering (FFmpeg) run on the machine. There is no per-minute API bill.
- **The shipped image contains no translation model.** Same-language dubbing works out of the box; genuinely
  cross-language dubbing requires an operator to install a translation model and set `MT_PROVIDER`. This is why the
  cross-language quality matrix is blocked rather than passed (§12).

## 2. Status in one table

| Area | State | Evidence |
|---|---|---|
| Dub pipeline end to end (same language) | **Verified**, executed 2026-12-26 | `docs/phase18/evidence/demo/CASE-enus-30s.json` — WER 0.1364 (gate ≤ 0.6), CER 0.1152, number recall 1.0, timing error 0 ms, −14.10 LUFS, all eight render gates true, RTF 1.281 → **overall FAIL on name recall 0.75 vs 0.8** |
| Cross-language dubbing quality | **Blocked** — 2 of 25 matrix cells executed, both fail their gates | `docs/PHASE_16_REPORT.md`, `docs/phase16/acceptance/` |
| Web studio, editing, settings, billing UI | **Verified** in a real browser against real handlers | `tests/e2e/*.spec.ts`, CI job "Browser tests" green on PR #17 |
| API, tenancy, entitlements, billing logic | **Verified** by 449 JS tests over 37 files | `npm test` |
| Worker pipeline, audio, render, retention | **Verified** by 887 Python tests (3 skipped) | `cd worker && pytest` |
| Operations: backup/restore, retention, metrics, kill switches, alerts, rollback, load | **Verified** on real PostgreSQL 16 | `docs/phase17/evidence/*.json` |
| Deployment | **Prepared and validated, never deployed** | `npm run deploy:check` (126 checks), `deploy/` |
| Legal layer | **Draft** | `docs/PRIVACY_POLICY.md`, `docs/TERMS_OF_SERVICE.md` carry a draft banner the release gate enforces |
| Sample media | **Does not ship** | `public/` holds icons only |

## 3. Architecture in one page

```
browser (React 18 + Vite + TypeScript)
  │  same-origin /api/* in production, vite proxy in dev
  ▼
API (Node, serverless-style handlers in api/*.js, business logic in server/*.js)
  ├── auth: Supabase JWT (or AUTH_MODE=disabled for a local single-tenant run)
  ├── data: PostgreSQL via server/store-postgres.js, 14 migrations in db/migrations/
  ├── storage: S3-compatible or filesystem (WORKER_STORAGE), signed URLs only
  └── queue: durable jobs table with leases, heartbeats, dead letters (migration 0012)
  ▼
worker (Python 3.11, worker/dubverse_worker/, one process per CPU/GPU pool)
  validate → extract → asr → diarise → translate → synthesise → fit → master → separate → mix → render → subtitles
```

Stage-by-stage design, the model registry and the failure taxonomy are in [`docs/ARCHITECTURE.md`](ARCHITECTURE.md).
The API contract is [`docs/API_CONTRACT.md`](API_CONTRACT.md); the data model is [`docs/DATA_MODEL.md`](DATA_MODEL.md).

## 4. Technical inventory

| Layer | What it is | Where |
|---|---|---|
| Frontend | React 18, TypeScript, Vite, Tailwind; no CSS framework lock-in | `src/` |
| API | Node 20+, plain ESM handlers; no framework to keep cold starts low | `api/`, `server/` |
| Database | PostgreSQL 16 with RLS policies; PGlite in tests | `db/migrations/`, `server/store-postgres.js` |
| Queue | Durable table with leases, heartbeats, backoff, dead letters, redrive | migration `0012` |
| Worker | Python 3.11, FastAPI health server, spool-based job runner | `worker/dubverse_worker/` |
| ASR | PocketSphinx (en-US model in the wheel), faster-whisper optional | `worker/dubverse_worker/asr/` |
| MT | NLLB / OPUS-MT local, or a hosted provider behind a spend cap | `worker/dubverse_worker/mt/` |
| TTS | Kokoro ONNX (8 languages executed), Piper optional | `worker/dubverse_worker/tts/` |
| Media | FFmpeg/FFprobe (external binaries), PyAV fallback | `worker/dubverse_worker/render/` |
| Runtime deps | 328 npm packages, 68 Python packages, both pinned | `package-lock.json`, `worker/requirements*.lock.txt` |
| Bill of materials | CycloneDX 1.5, 396 components | `docs/phase18/SBOM.cdx.json` (`npm run sbom`) |

Exact versions, digests and licence flags: [`docs/DEPENDENCY_LICENSES.md`](DEPENDENCY_LICENSES.md). Models and their
licences: [`docs/ARCHITECTURE.md`](ARCHITECTURE.md) §2.3.

## 5. Reproducing the verified system

Requirements: Node 20+, Python 3.11, FFmpeg and FFprobe on `PATH`. PostgreSQL 16 is optional for a local run
(`AUTH_MODE=disabled`, `WORKER_STORAGE=filesystem`) and mandatory for a production-shaped one.

```bash
# 1. web and API
cp .env.example .env            # 150 lines, every variable commented
npm ci --ignore-scripts         # reproducible install from package-lock.json
npm run typecheck && npm run lint:gate && npm test && npm run build

# 2. worker
cd worker
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.lock.txt -r requirements-dev.txt
ruff check . && pytest -q
uvicorn dubverse_worker.main:app --port 8020   # /health, /ready

# 3. the repository's own audit and gates
npm run audit:phase18           # 0 problems expected
npm run release:gate            # 42/42 mandatory gates
npm run sbom                    # 396 components
```

A clean-room reproduction of this sequence (fresh clone, no `node_modules`, no worker virtualenv) is recorded in
[`docs/PHASE_18_FINAL_AUDIT.md`](PHASE_18_FINAL_AUDIT.md) §6 with the command output.

**Demonstration.** The repository's own harness produces a real dubbed video from a synthetic, in-repo fixture — no
third-party media, so nothing needs licensing:

```bash
cd worker
export TTS_PROVIDER=kokoro TTS_KOKORO_MODEL=/path/kokoro-v1.0-q8.onnx TTS_KOKORO_VOICES=/path/voices-v1.0.npz
export ASR_PROVIDER=pocketsphinx
python -m dubverse_worker.qa.phase16 run --out /tmp/demo --passes 1 --seconds 30
```

That command was executed on 2026-12-26; its artefacts (the rendered MP4, SRT, case record with every measurement and
the SHA-256 manifest) are in `docs/phase18/evidence/demo/`. The reading is important: the file renders, passes all
eight render gates, hits −14.10 LUFS and 0 ms timing error, and **fails the name-recall gate at 0.75 against 0.8**.

## 6. Deployment

| Topology | Artefacts | Verified how |
|---|---|---|
| Single host, containers | `docker-compose.yml`, `deploy/production/docker-compose.production.yml`, `Dockerfile.api.prod`, `Dockerfile.worker*` | Static validation (`deploy:check`, 126 assertions) and CI image builds; **no local image build** (no Docker daemon) |
| Kubernetes | `deploy/k8s/{00-namespace-config,10-storage,20-data-plane,30-edge,40-maintenance}.yaml` | Same static validation; never applied to a cluster |
| Edge/TLS | `deploy/nginx-tls.conf` (TLS 1.2+, HSTS, CSP), Ingress with cert-manager annotations | Config validated; **no certificate issued** (no domain) |

Migrations: `npm run db:migrate` (forward-only by design — `scripts/deploy-rollback.mjs` says so instead of inventing
down-migrations). Backups: `scripts/db-backup.mjs` writes a `0600` dump with a SHA-256 manifest; restore is
`scripts/db-restore.mjs`. Rollback: `scripts/deploy-rollback.mjs --plan` prints the six-step plan.

Operator must supply: a domain and certificate, a PostgreSQL 16 instance (or Supabase project), object storage with a
private bucket, a Supabase project with JWT secret if hosted auth is wanted, TTS/ASR model files, a translation model
if cross-language dubbing is wanted, and a Stripe account for real billing.

## 7. Data model

14 migrations, 47 `create table` statements, RLS on tenant tables. Core entities: `profiles`, `workspaces`,
`workspace_members`, `projects`, `media_assets`, `transcripts`, `transcript_segments`, `translations`, `voices`,
`voice_consents`, `jobs`, `job_events`, `artefacts`, `credit_ledger`, `subscriptions`, `purchases`.

Tenancy is enforced in two places on purpose: SQL policies (67 in the drill database) and the API's ownership checks
(`tests/security/authz.test.ts`). Deletion is two-phase: the row is marked, then `worker/dubverse_worker/maintenance.py`
purges storage objects and derived rows asynchronously (migration `0014_deletion_completes.sql`).

Detail and rationale: [`docs/DATA_MODEL.md`](DATA_MODEL.md), retention rules in [`docs/DATA_RETENTION.md`](DATA_RETENTION.md).

## 8. API surface

Grouped by prefix under `api/`; every route is listed with auth, ownership scope and error codes in
[`docs/API.md`](API.md) and [`docs/API_CONTRACT.md`](API_CONTRACT.md).

| Group | Routes |
|---|---|
| Auth/session | `api/auth/` (Supabase-compatible), `AUTH_MODE=disabled` for local single-tenant |
| Workspaces | `api/workspaces.js`, `api/workspace/` |
| Projects and jobs | `api/projects.js`, job events, cancellation, retry |
| Media | `api/media/` — upload (bytes-validated), signed URLs |
| Transcripts/translations/subtitles | `api/subtitles.js` and the project sub-routes |
| Voices | `api/voices.js` — list, preview (real synthesis), assignment |
| Billing | `api/billing/`, `api/plans.js`, `api/credit-packs.js`, `api/purchases.js`, `api/wallet.js` |
| Account | `api/account/export.js` (single-document export), deletion |
| Operations | `api/health.js`, `api/ready.js`, `api/metrics.js` (token-gated), `api/admin/` |

## 9. Licence inventory and model policy

`npm run licenses:check` keeps [`docs/DEPENDENCY_LICENSES.md`](DEPENDENCY_LICENSES.md) current: **242 npm and 68
Python packages, no denied licence**, copyleft flags surfaced in CI for review. The SBOM
(`docs/phase18/SBOM.cdx.json`) carries a purl per component for automated scanning.

Model licences and the policy for shipped weights (Apache-2.0 where the upstream permits, attribution recorded, no
model redistributed contrary to its terms) are in [`docs/ARCHITECTURE.md`](ARCHITECTURE.md) §2.3 and
[`docs/PROVIDERS.md`](PROVIDERS.md). **No lawyer has reviewed the obligations** — the inventory is engineering work,
not legal clearance.

## 10. Security posture

- Threat model, findings and policies: [`docs/SECURITY.md`](SECURITY.md); Phase 17 audit:
  [`docs/SECURITY_AUDIT_PHASE_17.md`](SECURITY_AUDIT_PHASE_17.md).
- Enforcement: `tests/security/` proves every route is authenticated and ownership-scoped (IDOR, 401/403/404 matrix,
  upload abuse, webhook replay); `tests/simulation-debt.test.ts` fails on any simulated output in `src/`, `api/` or
  `server/`.
- Credentials: the release gate fails on tracked secret material and on any secret-shaped `VITE_*`/`NEXT_PUBLIC_*`
  variable. Gitleaks runs in CI. No production credential exists anywhere in the repository.
- Kill switches (`KILL_SWITCH_JOBS|UPLOADS|BILLING|WRITES`), monthly spend caps (default 0) and per-user concurrency
  limits are enforced server-side.
- Unverified: Supabase RLS under real JWTs, Storage policies against real Supabase Storage, TLS termination against a
  real certificate.

## 11. Test and CI evidence

| Suite | Result | Command |
|---|---|---|
| JS/TS unit, contract, frontend | 449 tests in 37 files | `npm test` |
| Python worker | 887 passed, 3 skipped; `ruff` clean | `cd worker && pytest` |
| Browser (Chromium desktop + Pixel 5) | accessibility, responsive, studio, editing, settings, billing, screenshots | `npx playwright test` (CI) |
| Deploy validation | 126 checks, 0 problems, 40 container checks | `npm run deploy:check`, `npm run containers:check` |
| Release gate | 42/42 mandatory | `npm run release:gate` |
| Repository audit | 0 problems over 358 requirements | `npm run audit:phase18` |
| Operations drills | 6/6 × 3 runs; API smoke 10/10; alerts 6/6; rollback 2/2; load 5/5 | `docs/phase17/evidence/` |
| Demo dub | end-to-end complete; 8/8 render gates; overall FAIL on name recall | `docs/phase18/evidence/demo/` |
| CI on the release branch | 18/18 checks SUCCESS (PR #17) | GitHub Actions |

## 12. What is genuinely unfinished

Nothing in this list is a documentation gap; each is work that has not been done.

1. **The 25-cell acceptance matrix is unexecuted.** 2 cells ran and both failed registered gates; 23 are blocked (no
   translation provider, compute window, disk). Consequence: there is no recorded cross-language quality evidence.
2. **No deployed environment.** No cloud account, domain, cluster, Supabase project, pager or GPU host. The topology
   is validated statically and exercised locally.
3. **No translation provider in the image.** `MT_PROVIDER` must be configured by the operator.
4. **Legal layer is draft.** Privacy, terms, retention and the AI-disclosure position await professional review; the
   consent record stores the signed artefact but not a consent-text version or checksum (`CON-001`).
5. **No marketplace.** `VOI-002` is `NOT_STARTED`: no listing, payout or revenue-share model exists.
6. **No sample media.** `UI-004` is `NOT_STARTED`.
7. **GPU inference unverified** — the GPU image builds in CI and has never run on a device.
8. **Name recall is the product's weakest measured gate** (0.75 in the demo, threshold 0.8): proper nouns are
   sometimes not preserved. This is the single most valuable quality improvement available.

## 13. Maintenance and operations

- Runbooks for provider outage, queue backlog, bad model rollout and rollback: [`docs/OPERATIONS.md`](OPERATIONS.md).
- Alerts: nine Prometheus rules with runbook anchors, delivery tested to a local receiver; an operator must point them
  at a real receiver.
- Backups: dump + manifest, restore rehearsed; schedule is an operator task (the repository ships the scripts, not a
  cron).
- Retention: configured windows in [`docs/DATA_RETENTION.md`](DATA_RETENTION.md), enforced by the maintenance job.
- Upgrades: migrations are forward-only and applied by `npm run db:migrate`; the rollback plan freezes intake,
  snapshots, moves the image tag and replays the smoke test.
- Support expectations: [`docs/SUPPORT_AND_FEEDBACK.md`](SUPPORT_AND_FEEDBACK.md).

## 14. Cost assumptions

Measured, not guessed:

- **Engine cost $0.00 per dubbed minute** — every stage is local; the demo record writes `cost_usd_per_minute: 0.0`
  with the reason.
- **Compute:** RTF 1.281 on this 2-vCPU host (demo), 1.17–1.30 across the Phase 16 measurements, i.e. one CPU core
  produces roughly one programme minute in 70–78 s. Peak RSS 993–1122 MB for a 30 s cell and 2.3 GB for 120 s — the
  mix stage dominates, which is the largest engineering lever on instance size.
- **Infrastructure** prices, the derived cost per dubbed minute, the margin implied by the published plans and the
  explicit limits of those assumptions: [`docs/PRICING_MODEL.md`](PRICING_MODEL.md) §1–§5.

## 15. Ownership and third-party disclosures

- **Code:** first-party, written for this project; no proprietary third-party codebase is vendored in `src/`, `api/`,
  `server/` or `worker/dubverse_worker/`.
- **Third-party components** are consumed as pinned dependencies (SBOM lists all 396) and are governed by their own
  licences; the worker shells out to FFmpeg, which is a separately licensed binary the operator installs.
- **Models:** Kokoro, PocketSphinx, NLLB/OPUS-MT, faster-whisper and any hosted provider are third-party works with
  their own terms; the registry in [`docs/ARCHITECTURE.md`](ARCHITECTURE.md) §2.3 records what each is used for.
- **Synthetic media:** synthesised speech is watermarked (`worker/dubverse_worker/audio/watermark.py`) and delivered
  files carry a synthetic-media disclosure in container metadata (`render/commands.py`); the gate
  `synthetic_disclosure` is asserted on every render.
- **User data:** this repository and its distributables contain **no** credentials, customer records or personal
  media. Fixtures are public-domain speech (LibriVox, JFK inaugural) and in-repo synthetic audio.
- **No claim of legal conformance:** EU AI Act Art. 50 transparency, BIPA-style consent statutes and any local
  synthetic-media law remain an operator/legal review item.

## 16. Handover checklist

- [ ] Read [`docs/PHASE_18_FINAL_AUDIT.md`](PHASE_18_FINAL_AUDIT.md) and accept the verdict as the starting truth.
- [ ] Reproduce §5 on a clean machine; compare `npm run release:gate` and `npm run audit:phase18` output.
- [ ] Attach infrastructure: PostgreSQL, object storage, domain + TLS, Supabase (or `AUTH_MODE=disabled`), pager.
- [ ] Install a translation model and re-run the Phase 16 matrix for the languages you intend to sell.
- [ ] Commission legal review of privacy, terms, consent record and synthetic-media disclosure.
- [ ] Decide the commercial position on the name-recall weakness, then re-run the acceptance matrix.
- [ ] Only then call it a release: the repository deliberately does not.
