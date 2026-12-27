# Docker deployment

Three images, one compose file for development and one for production. This guide is the container
specifics; the topology and the release procedure are in `docs/DEPLOYMENT.md`.

## Images

| Image | Built from | Base | User | Port | Size (approx, uncompressed) |
|---|---|---|---|---|---|
| `dubverse-api` | `Dockerfile.api.prod` | `node:22-slim` | 10001 | 8787 | ~320 MB |
| `dubverse-worker` | `worker/Dockerfile` | `python:3.11-slim` | `worker` (10001) | 8081 | ~1.2 GB (models mounted, not baked) |
| `dubverse-web` | `Dockerfile` | `nginxinc/nginx-unprivileged:1.27-alpine` | 101 | 8080 | ~55 MB |

Development images (`Dockerfile.api` with the dev adapter, `web.Dockerfile` with Vite) are not used in
production and `scripts/validate-deploy.mjs` asserts the production API image does not reference the dev
adapter.

## Development stack

```bash
cp .env.example .env.local
docker compose up -d postgres            # database only: the fastest inner loop
docker compose up                        # postgres + migrate + api + worker + web
docker compose --profile gpu up           # adds the GPU worker (NVIDIA runtime required)
docker compose run --rm worker python -m dubverse_worker --migrate
```

Every service has a healthcheck and a dependency order, so `docker compose up` waits for Postgres before
migrating and for migrations before starting the worker. A worker whose providers are unconfigured reports
`not_ready` and consumes nothing — it does not produce placeholder output.

## Production stack

```bash
cp deploy/production/.env.production.example .env.production    # fill in, never commit
docker compose -f deploy/production/docker-compose.production.yml --env-file .env.production pull
docker compose -f deploy/production/docker-compose.production.yml --env-file .env.production up -d
BASE_URL=https://app.example.com ADMIN_TOKEN=... node scripts/smoke-deploy.mjs
```

Differences from the development stack, and why each exists:

| Production | Development | Reason |
|---|---|---|
| no `postgres` service | `postgres:16-alpine` | a container-local database has no off-host backup; use managed Postgres |
| `migrate` one-shot with `restart: no` | same | a restart-looping migration is a restart-looping deploy |
| `api` not published on the host | `8787:8787` | only the TLS terminator may reach the API |
| `web` from the production nginx image | Vite dev server | the dev server is not a production server |
| `worker-gpu` behind `--profile gpu` | same | a CPU-only host is a complete deployment |
| `prometheus`/`alertmanager` behind `--profile observability` | absent | observability is opt-in, not a dependency |
| images pinned by tag/digest via env | built locally | staging promotes to production by digest |

## Health, readiness and restart behaviour

| Service | Liveness | Readiness | Restart policy |
|---|---|---|---|
| api | `GET /api/health` | `GET /api/ready` (database capability) | `unless-stopped` |
| worker | `GET /health` | `GET /ready` (ffmpeg, database, asr, mt, tts) | `unless-stopped` |
| web | `GET /` | — | `unless-stopped` |
| migrate | exit code | — | `no` |

A container that fails readiness is *not* restarted on purpose: a worker with a missing model file would
restart forever and hide the reason. Read `/ready`, fix the capability.

## Volumes

| Volume | Mount | Contents | Backup |
|---|---|---|---|
| `work` | `/work` | per-job scratch space, TTS cache | no (regenerated) |
| `dubverse-models` (bind or PVC) | `/models`, read-only | model weights | yes, or rebuild from the download script |
| `prometheus-data` | `/prometheus` | metrics retention (15 days) | no |
| `alertmanager-data` | `/alertmanager` | silences and notification state | no |

Media artefacts are **not** on a volume: they live in the private object store, so a host replacement does
not lose a customer's render.

## Resource sizing

Measured in Phase 11 (`docs/PHASE_11_QA_REPORT.md`):

* a 30 s dub takes 32–39 s wall time at RTF 1.06–1.32;
* a 300 s dub takes 388 s at RTF 1.29, peaking at **1 744 MB RSS**;
* the render gate is the expensive step (FFmpeg `libx264`, two-pass loudness).

So: 2 vCPU and 4 GB per concurrent job, and one concurrent job per worker unless you have measured the
alternative. The compose file ships `WORKER_MEMORY_LIMIT=4g` and `WORKER_CPU_LIMIT=2` as defaults.

## GPU

```bash
docker run --rm --gpus all nvidia/cuda:12.4.0-base-ubuntu22.04 nvidia-smi   # host must pass this
docker compose -f deploy/production/docker-compose.production.yml --profile gpu up -d worker-gpu
```

The GPU worker runs the same code and advertises `pool=gpu`; only jobs that ask for the GPU pool are claimed
by it. Without a GPU the deployment is still correct — it simply cannot run those jobs, and the health
console shows them waiting.

## Logs

Both the API and the worker log structured JSON to stdout (`server/log.js`, `dubverse_worker/log.py`), one
object per line, with `requestId`/`correlationId` so an API request and the job it enqueued can be joined.
Compose writes with a `json-file` driver capped at 20 MB × 5 files; on a platform, ship stdout to the
platform's log store and do not mount a log file.

```bash
docker compose -f deploy/production/docker-compose.production.yml logs -f --tail=100 api worker-cpu
docker compose -f deploy/production/docker-compose.production.yml logs worker-cpu | jq -c 'select(.level=="error")'
```

## Upgrades and rollback

```bash
# upgrade
DUBVERSE_API_IMAGE=...:0.13.0 docker compose ... up -d --no-deps api worker-cpu web
# rollback: bring the previous tag back; the schema is additive, so the old code still runs
DUBVERSE_API_IMAGE=...:0.12.0 docker compose ... up -d --no-deps api
```

Migrations are additive by policy and recorded with checksums (`schema_migrations`), so a rollback never has
to un-apply a schema change. If a migration is wrong, fix it forward with a new file.

## Troubleshooting containers

| Symptom | Likely cause | Check |
|---|---|---|
| `api` unhealthy | `ALLOWED_ORIGINS` empty (every request is a 500) | `docker compose logs api | head -20` |
| `worker` healthy but never ready | missing model or provider | `docker exec ... wget -qO- localhost:8081/ready` |
| `migrate` exits 1 | checksum drift in `db/migrations` | `npm run db:check`, read the checked-in checksum list |
| `web` 502 on `/api` | API not up, or the proxy target differs | `docker exec web wget -qO- http://api:8787/api/health` |
| GPU worker starts but claims nothing | `WORKER_POOL` not `gpu`, or no `nvidia` runtime | `docker inspect` → `DeviceRequests`, worker log |

## The worker image, and why it has its own lock

The image installs `worker/requirements.runtime.lock.txt`, not `requirements.lock.txt`. The latter is a freeze
of the development virtualenv and carries pytest, ruff, httpx and pgserver — tools that have no place in a
container that runs customer media — and the first real build of this image failed on exactly that file.

It also failed for a second reason worth recording: the lock was frozen on Python 3.11 while the image said
`python:3.12-slim`, and `pocketsphinx==5.1.1` publishes cp311 wheels only. On 3.12 pip falls back to the source
distribution, which wants a compiler and cmake that a slim image does not have. The base image is now
`python:3.11-slim` to match the lock's provenance, and `worker/tests/test_container_lock.py` fails if the two
drift apart again.

**Synthesis extras are not in this image.** `worker/requirements-tts.txt` (~200 MB: kokoro-onnx, onnxruntime,
misaki) is an optional install for a deployment that renders speech; a transcribe/translate-only worker must not
carry it. As of this release that extras file is also **not installable as written** (`mojimoji==0.1.8` does not
exist on PyPI — the newest published version is 0.1.3b1), so it is not baked in. A deployment that synthesises
locally needs a worker image built from a corrected, lock-verified extras set; a deployment that uses a hosted
TTS provider does not. Recorded as `P-11` in `docs/PHASE_12_RELEASE_REPORT.md`.
