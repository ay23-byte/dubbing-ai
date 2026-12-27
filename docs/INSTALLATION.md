# Installation

Two install paths: a local development install (you want to change the code) and a container install (you
want to run it). Both are self-contained; neither needs a cloud account to start.

## Prerequisites

| Tool | Version | Needed for |
|---|---|---|
| Node.js | 22.x | web, API, scripts |
| Python | 3.12+ | worker (dubbing pipeline) |
| FFmpeg | 6.x or 7.x | probing, extraction, mixing (PyAV is used when the binary is absent) |
| Postgres | 15+ **or** none | the API needs a database; PGlite (WASM) is used for tests and can seed a demo |
| Docker + Compose | optional | the container path |
| eSpeak NG | optional | Kokoro text-to-speech phonemisation |

GPU is optional. The CPU path is the reference path; the GPU profile only adds capacity for local models.

## 1. Get the code

```bash
git clone https://github.com/ay23-byte/dubbing-ai.git
cd dubbing-ai
```

## 2. Web and API

```bash
npm ci --ignore-scripts        # exact lockfile, no lifecycle scripts
cp .env.example .env.local     # every integration is optional; fill in what you have
npm run dev                    # http://localhost:5173
```

In a second terminal:

```bash
npm run dev:api                # http://localhost:8787/api/health
```

Vite proxies `/api` to 8787 (`vite.config.ts`), so the SPA and the API share an origin in development too.

`npm run dev` without `DATABASE_URL` is a valid state: the SPA loads, the landing page renders, and any
tenancy route answers 503 `FEATURE_NOT_CONFIGURED`. That is the designed behaviour — a missing capability
is reported, never simulated.

## 3. Worker

```bash
cd worker
python3 -m venv .venv
. .venv/bin/activate           # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
python -m pytest -q            # 495 tests, 1 skipped (skips need a model file)
```

The worker needs a queue to consume. Without `DATABASE_URL` it exits with a configuration error rather than
idling silently.

## 4. Database

Either point at a Postgres you already have:

```bash
export DATABASE_URL=postgresql://user:pass@localhost:5432/dubverse
npm run db:migrate:postgres
```

…or let the test harness create one in-process (PGlite, the real migrations):

```bash
npm run db:check               # applies every migration to a throwaway database
```

Supabase setup (auth, storage, RLS): `docs/SUPABASE_SETUP.md`.

## 5. Models (for dubbing)

The worker dubs with local engines when their model files are present:

```bash
python scripts/fetch-models.mjs --help     # prints the expected layout and sizes
export DUBVERSE_MODEL_DIR=/path/to/models
export ASR_PROVIDER=faster_whisper
export MT_PROVIDER=local_nllb
export TTS_PROVIDER=kokoro
```

Without models the worker reports `not_ready` and claims nothing. See `docs/PROVIDERS.md` for hosted
alternatives and their cost.

## 6. Verify the install

```bash
npm run verify                 # typecheck, lint, tests, licences, deployment plan, build
node scripts/serve-api.mjs --check
cd worker && python -m pytest -q
```

## 7. Run it in containers

```bash
docker compose up -d postgres migrate api worker      # development stack
docker compose --profile gpu up                        # adds the GPU worker
```

Production topology: `docs/DEPLOYMENT.md`. Docker specifics: `docs/DOCKER_DEPLOYMENT.md`.

## Troubleshooting

`docs/TROUBLESHOOTING.md` covers the failures that actually happen: port in use, PGlite migration drift, a
worker that stays `not_ready`, CORS, and the browser test suite.
