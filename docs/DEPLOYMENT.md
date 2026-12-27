# DEPLOYMENT

Status: the frontend, the authenticated API and the Python worker are all runnable (locally and in
containers), and the queue schema is versioned. What is still missing is the pipeline itself
(provider adapters, Phase 05), uploads (Phase 04) and the app-schema migrations (Phase 03). This
document defines the topology, the environment contract, the local stack, and the hard rules that
protect the owner's money.

---

## 1. Environments

| Env | Purpose | Data | Providers |
|---|---|---|---|
| `local` | Development, tests | Synthetic fixtures only | test-only fakes; no network calls to paid APIs |
| `staging` | Release verification | Synthetic + licensed sample media | real providers with the lowest tier + spend cap |
| `production` | Customers | Real | real providers, spend caps, alerts |

Rules: staging and production never share credentials, storage buckets, or payment keys. Staging
data is never copied to production.

## 2. Target topology

```
CDN/edge ─► static SPA (Vercel / any static host)
                │  Bearer JWT
                ▼
        API (serverless, Node 22, authenticated, rate-limited)
                │            │
                │            └─► Stripe (checkout + webhook)
                ▼
        Postgres (Supabase, RLS) ──► private object storage (signed URLs)
                ▲
                │ job lease / state
        Worker container (ffmpeg + ASR/MT/TTS adapters)
                │
                └─► GPU if self-hosted models; or HTTPS to managed APIs
```

Why a separate worker is mandatory: serverless functions cannot run ffmpeg with GPU, cannot hold a
10-minute transcription within request limits, and cannot stream model weights. The worker is a
long-running container (Cloud Run / Fly.io / Runpod / on-prem) polling a durable queue table.

### 2.1 What runs today

| Component | Where | Start command | Health |
|---|---|---|---|
| SPA | static host / `npm run dev` / `web` container | — | — |
| API | Vercel functions (`api/**`) or `npm run dev:api` | `node scripts/dev-api.mjs` | `GET /api/health` (liveness), `GET /api/ready` (readiness) |
| Worker | container (`worker/Dockerfile`) | `python -m dubverse_worker` | `GET /health`, `GET /ready` |
| Migrations | one-shot job/container | `python -m dubverse_worker --migrate` | exit code |
| Database | Supabase Postgres or local `postgres:16` | — | `pg_isready` |

## 2.2 Local stack (Docker Compose)

```bash
cp .env.example .env.local     # every integration is optional; unset ones disable a feature
docker compose up -d postgres  # database only — fastest inner loop
docker compose up              # postgres + migrate + api + worker + web
docker compose --profile gpu up   # adds worker-gpu (NVIDIA container runtime required)
docker compose ps              # api/web/worker should be "healthy"
```

Service contract:

| Service | Port | Depends on | Fails how |
|---|---|---|---|
| `postgres` | 5432 | — | container unhealthy |
| `migrate` | — | postgres healthy | non-zero exit, compose stops |
| `api` | 8787 | postgres healthy | `/api/ready` returns 503 with named checks |
| `worker` | 8081 | migrate completed | `/ready` returns 503; claims no jobs |
| `worker-gpu` | 8082 | migrate completed | same code, GPU device reserved |
| `web` | 5173 | api started | Vite proxies `/api` to `api:8787` |

`docker compose config` is validated in CI by `scripts/validate-containers.mjs`, together with the
Dockerfiles (pinned base images, non-root users, entrypoints). Image *builds* are not exercised in CI
(no daemon) — treat a build failure as unverified until someone runs `docker compose build`.

### 2.3 CPU vs GPU

The worker image is CPU-compatible: ffmpeg and any CPU-capable adapter run as-is. `worker-gpu` runs
the **same code** with an NVIDIA device reserved; only an adapter that uses CUDA benefits. Until an
adapter exists (Phase 05, needs budget authorization), both report `providers: false` and claim no
jobs — the honest outcome, not a silent fallback.

## 3. Environment variables (target contract — see `SECURITY.md` §4)

| Variable | Scope | Required | Notes |
|---|---|---|---|
| `VITE_SUPABASE_URL`, `VITE_SUPABASE_ANON_KEY` | client | yes | RLS-restricted; safe to expose |
| `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` | server | yes | never prefixed `VITE_`/`NEXT_PUBLIC_` |
| `DATABASE_URL` | worker | yes | if a direct Postgres connection is used |
| `BILLING_MODE` ∈ `off`, `sandbox`, `live` | server | yes | default `off`; `live` refuses to boot unless `BILLING_LIVE_OWNER_APPROVED=true` |
| `BILLING_SANDBOX_WEBHOOK_SECRET` | server | sandbox | HMAC secret for the local sandbox provider; no network call is made |
| `BILLING_LIVE_OWNER_APPROVED` | server | live only | the authorized owner's explicit approval of live charges |
| `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`, `STRIPE_PRICE_*` | server | live only | test keys in staging; never in CI, where the sandbox provider is used |
| `PLATFORM_ADMIN_EMAILS` | server | optional | who may read `/api/admin/billing-report` and `/api/admin/reconciliation` |
| `ASR_PROVIDER`, `MT_PROVIDER`, `TTS_PROVIDER`, `SEPARATION_PROVIDER` | server | P05 | adapter ids; unset ⇒ jobs fail closed with `PROVIDER_NOT_CONFIGURED` |
| `ASR_PROVIDER` ∈ `pocketsphinx`, `faster_whisper`, `hosted_whisper` | worker | P03 | the engine; unset ⇒ `/ready` fails and a transcribe job is released back to the queue, never silently degraded |
| `ASR_MODEL_DIR` | worker | P03 | PocketSphinx model directory; defaults to the model shipped in the wheel (en-US only) |
| `FASTER_WHISPER_MODEL`, `FASTER_WHISPER_MODEL_PATH`, `FASTER_WHISPER_DEVICE`, `FASTER_WHISPER_COMPUTE_TYPE` | worker | P03 | multilingual weights (default `small`, `cpu`, `int8`); absent weights raise `ASR_MODEL_UNAVAILABLE` |
| `PROVIDER_API_KEY_ASR`, `ASR_BASE_URL`, `ASR_MODEL`, `ASR_ALLOWED_HOSTS` | worker | P03 | hosted engine; https only, host allow-list defaults to `api.openai.com,api.groq.com`, and a zero `MONTHLY_SPEND_CAP_USD` refuses the provider outright |
| `DIARIZATION_PROVIDER` ∈ `clustered` (default), `pyannote`, `none` | worker | P03 | `pyannote` needs gated weights via `HF_TOKEN` and fails closed without them; `none` disables speaker labels; labels are always `SPK_n`, never identities |
| `PROVIDER_API_KEY_*` | server | if managed APIs | per-vendor |
| `MONTHLY_SPEND_CAP_USD`, `MAX_CONCURRENT_JOBS_PER_USER` | server | yes | enforced in code (`OPS-005`) |
| `ALLOWED_ORIGINS` | server | yes | comma-separated CORS allow-list (`SEC-001`) |

`.env.example` in the repo lists the same keys with empty values. `FND-004` adds boot-time
validation so a missing secret fails fast instead of producing a half-working system.

## 4. Release checklist (must be complete before a production deploy)

1. `npm run verify` green (typecheck, tests, lint ratchet, production build).
2. CI green on the merge commit; no open S1/S2 defect that this release touches.
3. Migrations applied and reversible on staging; RLS tests pass.
4. Smoke test on staging: `GET /api/ready` is 200 → sign-in → upload → real dub → download dubbed MP4
   → webhook-credited
   purchase in Stripe test mode.
5. Spend caps and alert thresholds verified; kill-switch tested.
6. Rollback plan stated (previous image tag + migration down-path).
7. `docs/ACCEPTANCE_MATRIX.md` updated with the evidence links for this release.

## 5. Cost control (rule R7 — mandatory)

* No metered provider is enabled without written authorization that names the provider, the unit
  price, and a **hard monthly cap**.
* `MONTHLY_SPEND_CAP_USD` is enforced in code: the worker refuses to start a stage whose projected
  cost would exceed the remaining budget, and a global kill-switch stops the queue.
* Per-user quotas: reserved minutes at job creation; concurrent job cap; upload size/duration caps.
* Every job records `cost_estimate` and (after completion) `cost_actual` per stage so unit economics
  are measurable from day one.
* Default for v1 pricing (derived from `pricing` page, to be re-validated against real costs):
  1 credit = 1 dubbed minute; a 3-minute dub must cost materially less than its sale price at the
  chosen provider tier — this must be checked with measured numbers before launch.

## 6. Observability & SLOs (target)

| Signal | Target |
|---|---|
| Job success rate | ≥ 98 % (excluding invalid media) |
| p95 dub turnaround | ≤ 0.6 × media duration for ≤ 10 min videos |
| API p95 latency | ≤ 400 ms (non-media endpoints) |
| Error budget policy | freeze feature work if success rate < 95 % over 24 h |

Logs: JSON with `request_id`, `user_id`, `project_id`, `stage`, `provider`, `model_revision`,
`duration_ms`, `cost_usd`. Alerts: queue backlog age, provider error rate, spend at 70/90/100 % of cap,
storage growth, webhook failures.

## 7. Known deployment hazards in the current repo

| Hazard | Effect | Fix |
|---|---|---|
| `vercel.json` `npm install --ignore-scripts` | ignores lockfile → non-reproducible builds | use `npm ci` (P02) |
| API handlers assume auto-parsed JSON bodies | silent 400s when body parsing differs between runtimes | explicit body parsing + `SEC-006` |
| Base64 uploads through the function | >4.5 MB requests rejected by the platform | presigned direct upload (P04) |
| No schema/migrations | environment cannot be recreated | P03 |
