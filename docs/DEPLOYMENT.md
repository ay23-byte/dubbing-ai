# Deployment

This document describes how DubVerse is deployed, what each piece needs, and what has actually been
verified. It replaces the Phase 01–03 version, which described a system that did not yet have a pipeline,
uploads or migrations.

**Status of the claims in this document.** The repository contains a complete, validated deployment plan.
No deployment is live: this project has no cloud account, domain, Supabase project or GPU host attached
to it, so nothing here has been executed against production infrastructure. What *has* been executed is
listed in §9, and the release report (`docs/PHASE_12_RELEASE_REPORT.md`) records deployment status as
**prepared and validated, not live**. Treat every command below as a tested procedure, not a description
of a running system.

---

## Profiles (Phase 17.03)

`APP_ENV` selects the boot rules. The API refuses to start when the profile's requirements are not met, and it
lists *every* missing variable at once rather than failing on the first:

| Profile | Requires | Notes |
|---|---|---|
| `development` | `ALLOWED_ORIGINS` | permissive; http origins allowed; integrations may be absent |
| `staging` | database, Supabase pair, JWT secret, `AUTH_MODE`, `METRICS_TOKEN`, `MONTHLY_SPEND_CAP_USD`, https origins | `BILLING_MODE=live` is refused outright |
| `production` | as staging, plus an approved owner before live billing | `AUTH_MODE=disabled` refused without `ALLOW_DISABLED_AUTH=true` |

Templates: `deploy/staging/.env.staging.example`, `deploy/production/.env.production.example`. The staged
deployment uses separate Supabase projects, separate buckets and separate Stripe keys from production.

Two things the examples document that a deployment must not omit: `METRICS_TOKEN` (without it `/api/metrics`
answers 404, and there is nothing to alert on) and the four `KILL_SWITCH_*` variables (`docs/OPERATIONS.md#kill-switches`).

## Retention job

`deploy/k8s/40-maintenance.yaml` runs `python -m dubverse_worker.maintenance` hourly. It deletes expired
export objects, flagged media past the grace window, soft-deleted accounts and old rate-limit counters, and
removes terminal jobs' scratch directories. It is idempotent and exits non-zero on failure. Docker Compose
deployments run it from the host scheduler:

```bash
docker compose -f deploy/production/docker-compose.production.yml run --rm worker \
  python -m dubverse_worker.maintenance --storage-root /data/storage --json
```

## 1. Topology

```
                    ┌──────────────────────────────┐
   browser ──HTTPS──▶│ edge: nginx / Ingress / CDN  │  TLS, HSTS, rate limit, 2 GB body cap
                    └───────┬──────────────┬───────┘
                            │ /            │ /api
                    ┌───────▼──────┐  ┌────▼─────────────┐
                    │ web (static) │  │ api (stateless)  │  auth, tenancy, entitlements, enqueue
                    └──────────────┘  └────┬─────────────┘
                                           │ enqueue (never render)
                    ┌──────────────────────▼───────────────────────┐
                    │ Postgres: jobs, stages, leases, dead letters │  Supabase or managed Postgres
                    │           workers, usage, credits, invoices  │
                    └───────┬───────────────────────┬──────────────┘
                            │ claim                 │ read/write objects
                    ┌───────▼────────┐      ┌───────▼────────────┐
                    │ worker (CPU)   │      │ private object     │
                    │ worker (GPU,   │      │ storage (Supabase  │
                    │  optional)     │      │ bucket, no public) │
                    └────────────────┘      └────────────────────┘
```

Four properties this topology provides, each of which the brief asks for explicitly:

1. **No long job runs in a request handler.** The API validates and enqueues; workers claim from the queue.
   An FFmpeg render or a model inference takes minutes — far beyond any serverless request budget — so it
   cannot live in one. See `docs/ARCHITECTURE.md`, "why the queue exists".
2. **The queue is durable.** A job is a row, every stage is a row, and a worker's claim is a lease with a
   heartbeat. Killing a worker mid-render does not lose the job; the reaper returns it after the lease
   expires (migration `0012`).
3. **CPU and GPU are separate pools that share one code path.** A job declares `pool=cpu|gpu|any`; a worker
   advertises what it can do. A CPU-only deployment is complete — it simply cannot claim `gpu` jobs.
4. **Storage is private.** Objects live under a workspace-prefixed key in a private bucket; the API issues
   short-lived signed URLs. There is no public bucket and no public object URL in the codebase.

## 2. Choose a profile

| Profile | Files | When |
|---|---|---|
| Single host, compose | `deploy/production/docker-compose.production.yml` + `deploy/nginx-tls.conf` | ≤ a few thousand minutes/month, one operator, a VM with a public IP |
| Kubernetes | `deploy/k8s/*.yaml` + Prometheus | needs HPA, rolling deploys with PDBs, separate GPU node pool |
| Managed platform | `Dockerfile.api.prod` (API), `Dockerfile` (web), `worker/Dockerfile` (worker) | run the three images on your platform of choice; keep the queue in Postgres |

All three use the same three images and the same environment contract (§3). A compose deployment and a
Kubernetes deployment differ in *scheduling*, not in behaviour.

## 3. Images

| Image | Dockerfile | Entrypoint | Health |
|---|---|---|---|
| `dubverse-api` | `Dockerfile.api.prod` | `node scripts/serve-api.mjs` | `/api/health` (live), `/api/ready` (ready) |
| `dubverse-worker` | `worker/Dockerfile` | `python -m dubverse_worker` | `/health`, `/ready`, `/metrics` on 8081 |
| `dubverse-web` | `Dockerfile` | nginx (unprivileged, 8080) | `/` |

The API image is built from production dependencies only (`npm ci --omit=dev --ignore-scripts`), runs as
uid 10001, and starts by importing every route module (`scripts/serve-api.mjs --check`), so a syntax error
fails the container at startup instead of on the first customer request.

`Dockerfile.api` and `web.Dockerfile` are **development** images (dev API adapter, Vite dev server). They
are not part of any production path; `scripts/validate-deploy.mjs` asserts the production Dockerfile does
not reference the dev adapter.

## 4. Environment

Copy `deploy/production/.env.production.example` and fill it in. The variables that decide behaviour:

| Variable | Required | Effect when missing |
|---|---|---|
| `DATABASE_URL` | yes | the API answers 503 on tenancy routes; workers never start claiming |
| `ALLOWED_ORIGINS` | yes | the API refuses every request (500 `CONFIG_INVALID`) rather than answering an unknown origin |
| `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, `SUPABASE_ANON_KEY`, `SUPABASE_JWT_SECRET` | for hosted auth and storage | auth falls back to 503 `FEATURE_NOT_CONFIGURED`; uploads are refused |
| `ASR_PROVIDER`, `MT_PROVIDER`, `TTS_PROVIDER` | for dubbing | the worker reports `not_ready` and claims nothing (never a simulated result) |
| `SEPARATION_PROVIDER` | optional | jobs needing separation stay queued with a named reason |
| `PROVIDER_API_KEY_*` | only for hosted providers | the capability probe reports the provider unavailable |
| `MONTHLY_SPEND_CAP_USD` | recommended | `0` means **no cap**; the console shows which is in force |
| `PLATFORM_ADMIN_EMAILS` | recommended | `/api/admin/*` answers 403 to everyone |
| `BILLING_MODE`, `BILLING_LIVE_APPROVED`, `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET` | for billing | billing UI shows "not configured"; `live` additionally needs explicit approval |
| `STRIPE_PRICE_CREATOR`, `STRIPE_PRICE_PROFESSIONAL`, `STRIPE_PRICE_BUSINESS`, `STRIPE_PRICE_PACK_60`, `STRIPE_PRICE_PACK_200` | price ids, one per sellable code | without them the catalogue keeps its `price_sandbox_*` seeds; `live` refuses to sell those (`503 PRICE_NOT_CONFIGURED`) |
| `DUBVERSE_MODEL_DIR` | for local models | readiness fails with the missing path |

Rules that the code enforces rather than documents:

* `AUTH_MODE=disabled` is refused when `NODE_ENV=production` unless `ALLOW_DISABLED_AUTH=true`.
* `ALLOWED_ORIGINS` may not be `*`.
* `BILLING_MODE=live` requires `BILLING_LIVE_APPROVED=true` (a deliberate two-key action, tested in
  `tests/config.test.ts`).

**Environment separation.** Staging and production must use different Supabase projects, different Stripe
keys and different buckets. The deploy workflow reads secrets from GitHub *environments* (`staging`,
`production`), never from repository-level secrets, so a staging deploy cannot pick up a production
credential by accident.

## 5. Database and storage

**Managed Postgres (recommended).** Supabase: *Project settings → Database → Connection string* (session
pooler). Enable point-in-time recovery on a paid plan; the free tier has daily backups only.

**Migrations.** `npm run db:migrate:postgres` applies `db/migrations/*.sql` in order, records a checksum per
file, and refuses to run if an already-applied file changed. The deploy pipeline runs it as a separate job
before any new code serves traffic. Migrations are additive by policy (new columns are nullable or have
defaults; no destructive change ships in the same release as a code change that depends on it).

**Storage.** Create a **private** bucket (`media` and `artefacts` in the code — one bucket, two prefixes, or
two buckets with matching names). Do not enable public access. The API creates signed URLs; retention is
enforced by the worker's purge job, which removes objects and then marks the `media_assets` row deleted.

**Backups.** Two layers:

1. the provider's continuous/physical backup (Supabase PITR), which is what you use for "restore to 14:32";
2. `scripts/db-backup.mjs`, a logical JSON dump with a sha256 manifest, for an off-provider copy and for
   restore drills. Run it nightly, store it outside the database provider, encrypt at rest.

```bash
npm run db:backup -- --out /backups/$(date -u +%Y-%m-%dT%H).json   # uses DATABASE_URL
npm run db:restore -- --in /backups/2026-12-26T02.json --target=postgres --yes-really --verify
```

The restore drill is automated: `tests/backup-restore.test.ts` seeds a database, dumps it, restores into a
fresh one and verifies row counts, and asserts that a tampered dump is refused and that a second restore
into a populated database rolls back rather than overwriting. Run it after any schema change.

## 6. Workers

* **CPU worker** — the default. Set `WORKER_POOL=cpu` and `WORKER_CONCURRENCY` (start at 1; each concurrent
  job needs roughly 2 GB and 2 vCPU at the measured RTF).
* **GPU worker** — set `WORKER_POOL=gpu`, reserve one device, mount the models read-only. Enable the compose
  `gpu` profile or apply `deploy/k8s/20-data-plane.yaml` with the GPU Deployment. Only jobs that request the
  GPU pool will be claimed by it.
* **Scaling** — scale on queue depth, not CPU alone: `dubverse_jobs{status="queued"}` per replica is the
  signal (HPA custom metric or KEDA). The HPA on CPU in the manifests is the floor, and says so.
* **Shutdown** — the worker stops claiming on SIGTERM and finishes the job it holds. Give it a termination
  grace period of at least 300 s; a rolling restart must not kill a render at 90%.

## 7. HTTPS

Either let the platform terminate TLS (Ingress with cert-manager, or a cloud load balancer) and keep
`deploy/nginx.conf`, or terminate in the web container with `deploy/nginx-tls.conf`. Both configurations:

* redirect HTTP with `308` (except ACME challenges);
* require TLS 1.2+ with a modern cipher list and no session tickets;
* send HSTS for a year, including subdomains;
* send `X-Content-Type-Options`, `Referrer-Policy`, `X-Frame-Options: DENY`, `Permissions-Policy` and a
  `Content-Security-Policy`;
* proxy `/api/` on the same origin, so production has no CORS surface.

When using `deploy/nginx-tls.conf`, replace the `connect-src https://REPLACE_ME.supabase.co` placeholder in
the CSP with your project URL — a CSP that blocks the auth service is a login page that never loads.

## 8. Rollout and rollback

```bash
# 1. gate (same as CI, plus the release gate)
npm run verify && node scripts/release-gate.mjs

# 2. build and push the three images (a tag push runs gate + build; only a manual dispatch deploys)
docker build -f Dockerfile.api.prod -t ghcr.io/<owner>/dubverse-api:<tag> .
docker build -f worker/Dockerfile -t ghcr.io/<owner>/dubverse-worker:<tag> .
docker build -t ghcr.io/<owner>/dubverse-web:<tag> .

# 3. migrate
DATABASE_URL=... npm run db:migrate:postgres

# 4. deploy (compose)
docker compose -f deploy/production/docker-compose.production.yml --env-file .env.production up -d

# 5. smoke: liveness, readiness, and that a worker is alive
BASE_URL=https://app.example.com ADMIN_TOKEN=... node scripts/smoke-deploy.mjs
```

**A tag builds; a person deploys.** `.github/workflows/deploy.yml` triggers on `workflow_dispatch` and on
`push: tags`, but `migrate`, `deploy` and `smoke` carry `if: github.event_name == 'workflow_dispatch'`. Pushing
`v0.12.0-rc.3` therefore proves the three images build and push to GHCR without touching a database. Phase 12
learned this the expensive way: before the guard existed, the first tag push ran the whole pipeline.

**Rollback.** `kubectl rollout undo` (or `docker compose up -d` with the previous image tag) restores the
previous code. Schema changes are additive, so the previous code runs against the new schema; that is the
property that makes a one-command rollback honest. If a migration itself is wrong, fix it forward with a new
migration — never edit an applied file (`schema_migrations` will refuse it anyway).

Roll back when: readiness fails after a deploy, `JobFailureRate` fires with a new error code, or the smoke
test fails. Do not roll back to escape a dead letter; that hides the cause and keeps the customer waiting.

## 9. What has been verified, and what has not

Verified in this repository (reproducible commands):

| Item | Evidence |
|---|---|
| Every deployment file parses and satisfies 126 structural checks | `node scripts/validate-deploy.mjs` — 126 checks, 0 problems; also a CI test (`tests/deploy-plan.test.ts`) |
| The production API server starts, serves health, refuses a non-production `NODE_ENV`, and shuts down cleanly on SIGTERM | `tests/api-server.test.ts` |
| All 51 route modules load under production dependencies | `node scripts/serve-api.mjs --check` |
| Logical backup → restore → verify, including refusal of a tampered dump | `tests/backup-restore.test.ts` (5 cases) |
| The smoke test fails when jobs are queued with no live worker | `tests/deploy-plan.test.ts` |
| Worker `/metrics` renders valid Prometheus text and reports 503 rather than a fake zero | `worker/tests/test_observability.py` (9 cases) |
| Alert rules agree with the dashboard thresholds | `scripts/validate-deploy.mjs` + `tests/frontend/ops-health.test.ts` |

Not verified, because the infrastructure is not attached:

| Item | Why | What would close it |
|---|---|---|
| Container image builds | no Docker daemon in this environment | `docker build` of the three Dockerfiles in CI |
| A live deployment | no cloud account, domain or cluster | run §8 against a real target |
| Supabase-specific behaviour (auth, signed URLs, RLS under real JWTs) | no project | apply `db/migrations`, run the RLS suite from `tests/qa/` against the project |
| TLS certificate issuance and renewal | no domain | `cert-manager` against a real DNS name |
| Restore from the provider's PITR | no provider | a scheduled drill on the managed instance |
| Alert delivery to a real pager | no Alertmanager receiver | one test alert to the configured route |
| GPU worker | no GPU host | `docker compose --profile gpu up` on a machine with the NVIDIA runtime |

## 10. Cost model

Unit costs and the measured basis for them are in `docs/PRICING_MODEL.md`. The summary that matters for
deployment sizing: the local engines cost **$0 in provider fees** per minute; the cost is compute. At the
measured real-time factor of 1.06–1.40 (Phase 11), one dubbed minute consumes 1.1–1.4 minutes of worker
time. A 2 vCPU / 4 GB worker running at $0.09/hour therefore costs roughly **$0.002 per dubbed minute** plus
storage. Hosted providers change that entirely — set `MONTHLY_SPEND_CAP_USD` before you enable one.

## Billing price ids

The repository ships sandbox price ids, because a price id belongs to a Stripe account rather than to the code.
Before flipping `BILLING_MODE=live`, set one variable per sellable code (see `docs/PRICING_MODEL.md` §8) and run:

```bash
node scripts/check-billing-config.mjs          # what is configured, what is still a placeholder
BILLING_MODE=live node scripts/check-billing-config.mjs   # fails while any placeholder remains
```

`GET /api/admin/health` reports the same thing as `billing.live_ready`; the console's providers card shows
"sandbox price ids remaining" until the last one is replaced.
