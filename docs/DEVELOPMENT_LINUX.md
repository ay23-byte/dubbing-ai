# Development on Linux

Tested on Ubuntu 22.04/24.04 and Debian 12. The commands are the reference ones the CI job uses
(`.github/workflows/ci.yml`).

## 1. System packages

```bash
sudo apt-get update
sudo apt-get install -y git curl build-essential ffmpeg espeak-ng libsndfile1
curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash -
sudo apt-get install -y nodejs
sudo apt-get install -y python3 python3-venv python3-dev

node --version    # v22.x
ffmpeg -version   # 6.x or 7.x
```

`libsndfile1` is needed by the audio helpers; `espeak-ng` by Kokoro phonemisation. Without FFmpeg the worker
falls back to PyAV and logs `ffmpeg binary absent; using PyAV (libav*)`.

## 2. Repository

```bash
git clone https://github.com/ay23-byte/dubbing-ai.git
cd dubbing-ai
npm ci --ignore-scripts
python3 -m venv worker/.venv
worker/.venv/bin/pip install -r worker/requirements-dev.txt
```

## 3. Everyday loop

```bash
npm run dev                     # SPA on :5173
npm run dev:api                 # API on :8787 (second terminal)
cd worker && .venv/bin/python -m pytest -q
npm test                        # 480+ vitest cases
npm run typecheck
npm run lint:gate
```

`npm run verify` runs all of the above plus the licence inventory, the deployment-plan validation and a
production build; run it before you open a pull request.

## 4. Running the worker against a local queue

```bash
export DATABASE_URL=postgresql://dubverse:dubverse@localhost:5432/dubverse
docker compose up -d postgres
npm run db:migrate:postgres
cd worker && .venv/bin/python -m dubverse_worker          # /health /ready /metrics on 8081
```

The worker refuses to claim jobs while any required readiness check fails. To see *why*, run:

```bash
curl -s localhost:8081/ready | jq .
curl -s localhost:8081/metrics | head -30
```

## 5. Model files

```bash
mkdir -p ~/models && export DUBVERSE_MODEL_DIR=~/models
# Kokoro (TTS), NLLB (MT) and faster-whisper (ASR) layouts are printed by:
python3 scripts/fetch-models.mjs --help
```

A model file that is present but the wrong size fails the readiness check with the expected byte count in
the detail — a truncated download is a common cause.

## 6. Browser tests

```bash
npx playwright install --with-deps chromium
npm run test:e2e                 # 14 specs against the real API handlers
```

The browser suite runs against `scripts/e2e-server.mjs`, not a mock: it seeds a real PGlite database and
serves the real route modules, so a passing spec means the handler works end to end. If Chromium is
unavailable (a sandbox without browsers), the specs still *collect* — `npm run test:e2e -- --list` is the
offline check.

## 7. Sandboxed environments

Some sandboxes have no Docker daemon and no GPU. What still works, and is what CI relies on:

```bash
npm run verify
node scripts/serve-api.mjs --check
node scripts/validate-deploy.mjs
node scripts/release-gate.mjs
ASR_PROVIDER= TTS_PROVIDER= worker/.venv/bin/python -m pytest -q   # unset to skip model-dependent tests
```

`npm run containers:check` validates the Dockerfiles and compose file without building anything.
