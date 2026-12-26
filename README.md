# Dubbing AI (DubVerse)

AI video dubbing platform: upload a video, get it spoken in another language while preserving the
speaker's voice, the timing of the original delivery, and the background audio, with synchronised
subtitles.

> **Status: prototype under reconstruction.** The frontend (5 pages, custom video player, studio,
> pricing) is real and is being preserved. The dubbing pipeline is **not yet real**: the current
> code path uses a canned transcript with hand-written translations, a browser timer that fakes
> progress, and a demo checkout that fakes payment. These are tracked as defects D-01…D-22 in
> [`docs/AUDIT_PHASE_01.md`](docs/AUDIT_PHASE_01.md) and are being removed in Phase 02. Nothing in
> this repository should be treated as production-ready until
> [`docs/ACCEPTANCE_MATRIX.md`](docs/ACCEPTANCE_MATRIX.md) is fully `VERIFIED`.

## Quick start

```bash
npm ci                 # lockfile-exact install (Node >= 22)
cp .env.example .env.local   # optional today; required once auth/API work lands
npm run dev            # http://localhost:5173
npm run verify         # typecheck + lint ratchet + tests + production build
```

The SPA renders without a backend (pages degrade to empty/error states); the `/api/*` handlers
require Supabase credentials and are unauthenticated today — see `docs/SECURITY.md`.

## Stack

| Layer | Choice |
|---|---|
| Frontend | React 19 · TypeScript · Vite 7 · Tailwind CSS 4 · framer-motion · lucide-react · react-router 7 |
| API (current) | Vercel-style Node serverless handlers in `api/` |
| Persistence (current) | Supabase Postgres + Storage |
| Pipelines (target) | Separate long-running worker with ffmpeg and ASR/MT/TTS provider adapters |
| Tests | Vitest |
| CI | GitHub Actions (`typecheck`, lint ratchet, tests, build) |

## Repository layout

```
api/            serverless HTTP handlers
src/            React app (pages/, components/, contexts/, lib/)
tests/          Vitest suites; test-only fakes live in tests/fakes/ (none yet)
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

## Quality gates

`npm run verify` is the single gate, and CI runs the same steps:

* `npm run typecheck` — app and test TypeScript projects.
* `npm run lint:gate` — ESLint enforced through a committed debt budget
  (`docs/lint-baseline.json`); the budget may only shrink and must reach zero in Phase 08.
* `npm test` — Vitest. Includes a guard that fails when **new** simulated output is added to
  production code (`tests/simulation-debt.test.ts`).
* `npm run build` — production bundle.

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
