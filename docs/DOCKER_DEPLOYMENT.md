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

### The image now contains the engines (Phase 13)

`worker/requirements-tts.txt` (~200 MB: kokoro-onnx, onnxruntime, misaki …) is the *synthesis* closure and
`worker/requirements-asr.txt` (~150 MB: faster-whisper, CTranslate2, av …) is the *recognition* closure. Both ship
as locks — `requirements.tts.lock.txt` (21 pins) and `requirements.asr.lock.txt` (24 pins) — and the image installs
them on top of the runtime lock. A transcribe/translate-only worker can drop the synthesis closure with
`--build-arg INSTALL_TTS=0`; `INSTALL_ASR=0` does the same for recognition.

The extras file that Phase 12 recorded as broken (`mojimoji==0.1.8`, which does not exist on PyPI — and neither
does `0.1.3b1`, the version the Dockerfile claimed was newest) is repaired: the pin is `mojimoji==0.0.13`, the
newest published release, and `misaki` is installed **without** the `[en]` extra, which would otherwise pull
spaCy → torch → CUDA (~2.5 GB) into a process that never imports them. `worker/tests/test_phase13_locks.py` fails
if either imaginary version ever comes back.

```bash
# CPU image with the Kokoro weights baked in (digest-verified at build time)
docker build -f worker/Dockerfile --target cpu --build-arg FETCH_MODELS=1 -t dubverse-worker:0.13.0 .

# the same image without weights: they are mounted at MODEL_DIR, or fetched by `tts.fetch_models`
docker build -f worker/Dockerfile --target cpu -t dubverse-worker:0.13.0-nomodels .

# bitexact provenance, printable and verifiable
docker run --rm dubverse-worker:0.13.0 python -m dubverse_worker.models verify
docker run --rm dubverse-worker:0.13.0 python -m dubverse_worker.capabilities --json
```

`FETCH_MODELS=1` runs `tts.fetch_models --download` and then `models verify` against
`model_manifest.json`; a rebuild that produced different bytes fails the **build**, not a customer's job.
`--emit-pins` prints the exact `faster-whisper` revision and per-file digests so a `WHISPER_REVISION` bump can be
pinned in the manifest instead of "whatever the hub serves today".

### Warm-up and readiness

The image states where its engines' weights live in the stage's `ENV` — `TTS_KOKORO_MODEL`,
`TTS_KOKORO_VOICES`, `FASTER_WHISPER_MODEL_PATH`, `FASTER_WHISPER_MODEL` — so the server, the capability CLI and
anything else started with `docker run --entrypoint …` all see the same wiring. (They did not: the stage set
`WHISPER_MODEL_DIR`, which no Python module reads, and the capability matrix inside an image containing a Whisper
checkpoint reported "ASR unavailable". `docs/PHASE_13_REPORT.md` §2.5a.)

The entrypoint (`worker/docker-entrypoint.sh`) then *repairs* that wiring: an operator's existing path wins, a file
actually present at the mount point (`TTS_MODEL_DIR`, `WHISPER_MODEL_DIR`) is adopted, and a default that points at
something this image does not contain is unset — "configured" has to mean "openable". It never downloads anything
at start-up and never invents a model.

The worker process warms each *configured* engine at boot (`warmup.py`, bounded by `WORKER_WARMUP=1`), so the first
job does not pay the 1.3 – 1.5 s session load. `/ready` includes two checks beyond the Phase 12 seven:

| Check | Blocking? | What it proves |
|---|---|---|
| `models` | only on corruption | every configured model's size and SHA-256 match `model_manifest.json` |
| `accelerator` | no | which device CTranslate2 sees, and whether GPU inference has actually been verified |

```bash
docker exec worker-cpu wget -qO- localhost:8081/ready | jq '.checks[] | {name, ok, detail}'
# "accelerator": "cpu · gpu_inference=unverified"   <- correct on a CPU host
```

### The GPU image is built and unverified — on purpose

`--target gpu` adds `requirements.cuda.lock.txt` (cuBLAS 12.9.3.13, cuDNN 9.29.0.40), `LD_LIBRARY_PATH` and
`FASTER_WHISPER_DEVICE=cuda/float16`. **No transcription has been executed on a GPU in this repository**, because
no GPU exists in the build or CI environment. Promoting it is a procedure, not a flag:

```bash
# on a host with a device
docker build -f worker/Dockerfile --target gpu -t dubverse-worker:0.13.0-gpu .
docker run --rm --gpus all -e ASR_PROVIDER=faster-whisper -e ASR_MODEL=small \
  dubverse-worker:0.13.0-gpu python -m dubverse_worker.evidence --out /tmp/gpu-evidence
# only if that passes, and only on that host, set GPU_INFERENCE_VERIFIED=1
```

Until then the capability matrix reports `gpu_inference: "unverified"`, `docker-compose.yml` leaves
`GPU_INFERENCE_VERIFIED=0`, and the GPU CI job records `cuda_devices_visible: 0` as an artefact rather than a
claim.

### FFmpeg and the licence question

The image installs Debian's `ffmpeg` **and** `ffprobe`; Debian builds them with `libx264`/`libx265`, which are
GPL. `docs/PHASE_13_REPORT.md` §8 states the obligation (ship the corresponding source, or a written offer, and
keep the notices) and the licence-compliant alternative (an LGPL build with `--disable-gpl --disable-libx264
--disable-libx265`, shipped as its own layer and selected with `FFMPEG_BIN`/`FFPROBE_BIN`, which
`render/bin.py` already honours). `docs/DEPENDENCY_LICENSES.md` marks ffmpeg `requires_review` and lists the
models' licences alongside the packages'.

### Proving it, rather than assuming it

`.github/workflows/phase13-inference.yml` is the evidence job: it installs the three closures in a clean
interpreter, builds the CPU image with the weights, and then **inside the container** runs the capability matrix,
`models verify`, and `python -m dubverse_worker.evidence` — synthesis in eight languages, recognition with
language auto-detection, and a real H.264/AAC render that must pass the renderer's seven gates. Its artefacts
(evidence JSON, WAVs, MP4, subtitles, `binaries.txt`, `container.log`) are attached to the run.
