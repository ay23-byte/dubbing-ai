# Dubbing AI (DubVerse)

AI video dubbing platform: upload a video, get it spoken in another language while preserving the
speaker's voice, the timing of the original delivery, and the background audio, with synchronised
subtitles.

> **Status: containment complete (Phase 02), pipeline not yet implemented.** The invented
> behaviour is gone: no canned transcript, no browser progress timer, no client-side credit
> mutation, no demo checkout, no fabricated quality metrics. Every `/api/*` route now authenticates
> a Supabase session token and scopes every read and write to that identity; unconfigured
> integrations answer `503`/`501` instead of pretending to succeed. The dubbing worker itself
> (ASR → MT → TTS → separation → mux) is Phase 05 work, so a job can be created but never advances
> here. Nothing in this repository is production-ready until
> [`docs/ACCEPTANCE_MATRIX.md`](docs/ACCEPTANCE_MATRIX.md) is fully `VERIFIED`.

## Quick start

```bash
npm ci                       # lockfile-exact install (Node >= 22)
cp .env.example .env.local   # required for sign-in and for any /api/* route to serve
npm run dev                  # SPA on http://localhost:5173 (proxies /api)
npm run dev:api              # API on http://localhost:8787 (/api/health, /api/ready)
npm run verify               # typecheck + lint ratchet + tests + licences + build

# Python media worker (separate process)
python -m venv worker/.venv
worker/.venv/bin/pip install -r worker/requirements-dev.txt
worker/.venv/bin/python -m dubverse_worker --migrate   # create the queue schema
worker/.venv/bin/python -m dubverse_worker             # /health, /ready + job loop
worker/.venv/bin/python -m pytest worker/tests -q

# Everything in containers
docker compose up -d postgres   # database only
docker compose up               # postgres + migrations + api + worker + web
docker compose --profile gpu up  # adds the optional GPU worker
```

The SPA renders without a backend (pages degrade to honest empty/error states). The `/api/*`
handlers require `SUPABASE_URL` + `SUPABASE_SERVICE_ROLE_KEY` + `ALLOWED_ORIGINS` and reject every
anonymous request with `401`; the app itself needs `VITE_SUPABASE_URL` + `VITE_SUPABASE_ANON_KEY`
for sign-in. Startup fails closed with `CONFIG_INVALID` rather than serving with a wildcard origin
— see `docs/SECURITY.md`.

## Stack

| Layer | Choice |
|---|---|
| Frontend | React 19 · TypeScript · Vite 7 · Tailwind CSS 4 · framer-motion · lucide-react · react-router 7 |
| API (current) | Vercel-style Node serverless entrypoints in `api/` over a testable core in `server/` |
| Persistence (current) | Supabase Postgres + Storage |
| Pipelines (target) | Separate long-running worker with ffmpeg and ASR/MT/TTS provider adapters |
| Tests | Vitest |
| CI | GitHub Actions (`typecheck`, lint ratchet, tests, build) |

## Repository layout

```
api/            thin serverless entrypoints (three lines each)
server/         config, HTTP kernel, auth, repository, validation, contracts, logging, handlers
worker/         Python media worker: queue consumer, FFmpeg pipeline, provider adapters, pytest
db/migrations/  versioned SQL (queue + audit trail; app schema lands in P03)
deploy/         nginx config for the containerised frontend
src/            React app (pages/, components/, contexts/, lib/)
tests/          Vitest suites; test-only fakes live in tests/fakes/ (never imported by src/ or api/)
worker/tests/   pytest suites; test-only fakes live in worker/tests/fakes.py
scripts/        tooling (lint ratchet)
docs/           architecture, roadmap, ledger, acceptance matrix, security, deployment, audit
```

## Documentation (read in this order)

1. [`AGENTS.md`](AGENTS.md) — contribution rules, quality gates, definition of done.
2. [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — as-built vs target architecture, data model,
   job state machine, **model licence registry**.
3. [`docs/MASTER_ROADMAP.md`](docs/MASTER_ROADMAP.md) — 10 phases with entry/exit criteria.
4. [`docs/IMPLEMENTATION_LEDGER.md`](docs/IMPLEMENTATION_LEDGER.md) — every requirement with status.
5. [`docs/ACCEPTANCE_MATRIX.md`](docs/ACCEPTANCE_MATRIX.md) — how each requirement is verified.
6. [`docs/SECURITY.md`](docs/SECURITY.md) — threat model, secret policy, consent policy.
7. [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) — environments, topology, cost caps, release checklist.
8. [`docs/AUDIT_PHASE_01.md`](docs/AUDIT_PHASE_01.md) — Phase 01 findings and defect register.
9. [`docs/AUDIT_PHASE_02.md`](docs/AUDIT_PHASE_02.md) — containment: what was removed and why.
10. [`docs/API_CONTRACT.md`](docs/API_CONTRACT.md) — versioned API contract, error taxonomy, worker surface.
11. [`docs/DEPENDENCY_LICENSES.md`](docs/DEPENDENCY_LICENSES.md) — generated dependency licence inventory.

## Quality gates

`npm run verify` is the single gate, and CI runs the same steps:

* `npm run typecheck` — app and test TypeScript projects.
* `npm run lint:gate` — ESLint enforced through a committed debt budget
  (`docs/lint-baseline.json`); the budget may only shrink and must reach zero in Phase 08.
* `npm test` — Vitest. `tests/simulation-debt.test.ts` fails on **any** simulated output in
  `src/`, `api/` or `server/`; `tests/security/` proves every route is authenticated and
  ownership-scoped.
* `npm run licenses:check` — dependency licence inventory (`docs/DEPENDENCY_LICENSES.md`) is current
  and contains no denied licence.
* `npm run build` — production bundle.
* CI also lints and tests the Python worker (`ruff`, `pytest`), **starts** it and asserts `/health`
  is 200 while `/ready` is 503 with named checks, and validates the container configuration.

## Licensing & model policy (summary)

Verified 2026-12-26; full table with sources in `docs/ARCHITECTURE.md` §2.3.

* **Approved:** Whisper (MIT/Apache-2.0) for ASR, MADLAD-400 (Apache-2.0) for MT, Chatterbox
  (MIT, watermarked) for TTS/cloning, Kokoro (Apache-2.0) for preset voices, ffmpeg **LGPL** build.
* **Forbidden in the production path:** NLLB-200 (CC-BY-NC-4.0), XTTS-v2 (CPoL non-commercial),
  F5-TTS / OpenAudio S1-mini (CC-BY-NC), **Demucs weights** (not MIT — "scientific purposes only").
* No metered provider is enabled without written budget authorization (`AGENTS.md` R7).

## Security

Do not report secrets in issues. The current `api/` layer has no authentication (defect D-07) and
must not be deployed with real user data. See `docs/SECURITY.md` for the threat model and the
policies that gate launch.
