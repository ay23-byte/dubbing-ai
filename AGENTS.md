# AGENTS.md — Working rules for this repository

This file is the contract for any human or AI agent contributing to **Dubbing AI (DubVerse)**.
Read it before touching code. It is normative: a change that violates these rules is rejected
regardless of whether it makes tests pass.

---

## 1. Mission

Turn this repository into a **commercially deployable AI video dubbing SaaS**: uploads are really
transcribed, really translated, really re-voiced, really re-mixed with the original background
audio, and really muxed back into a downloadable video — with correct authorization, billing and
consent controls.

## 2. Non-negotiable rules

| # | Rule | Rationale |
|---|------|-----------|
| R1 | **No simulated production output.** Fake progress bars, hardcoded "translations", fabricated quality scores, client-side job simulation and fake payment success are defects, not features. | A dubbing product whose output is not actually dubbed is worthless and legally exposed. |
| R2 | **Mock providers are test-only.** Any stub/fake provider must live under `tests/`, be named `*fake*`/`*stub*`, and be impossible to select in a production build (see `TST-007`). | Rule R1 must be enforceable, not aspirational. |
| R3 | **Fail closed.** If a required provider, credential or entitlement is missing, the operation must return a typed error and a truthful UI state — never a success state, never a silent fallback to canned data. | Truthful failure > convincing lie. |
| R4 | **No secrets in the client bundle, logs or repo.** Service-role keys, provider keys and webhook secrets are server-only. `VITE_*`/`NEXT_PUBLIC_*` variables are public by definition. | Bundle is world-readable. |
| R5 | **Every request is authorized server-side.** Identity comes from a verified credential, never from `?email=`, a request body field, or a client header. | Prevents IDOR and wallet minting. |
| R6 | **Consent before cloning.** Personalized voice cloning requires an explicit, recorded, revocable consent artifact from the speaker. | Biometric/voiceprint law (EU AI Act, BIPA-style statutes, platform policy). |
| R7 | **No paid service is enabled without written authorization and a hard budget cap** (see `docs/DEPLOYMENT.md` §5). | Cost safety. |
| R8 | **Licence check before integration.** Every model, dataset and binary must be verified for commercial use. Record it in the model registry (`docs/ARCHITECTURE.md` §7). Non-commercial weights (e.g. CC-BY-NC) are forbidden in the production path. | Commercial deployability. |
| R9 | **Pinned dependencies, deterministic fixtures.** No floating tags for runtime deps added by agents; fixtures are committed and byte-stable. | Reproducible tests. |
| R10 | **Never report an unexecuted check as passing.** Status `VERIFIED` requires evidence (CI run URL, command output, artefact path). | Trust. |
| R11 | **Do not weaken gates.** Fix the cause of a failure; do not lower thresholds, skip tests, or loosen types to get green. | Quality. |
| R12 | **No unrelated refactors.** One phase = one focused change set. Preserve the visual identity and the existing page structure unless the phase says otherwise. | Reviewability. |

## 3. Status vocabulary (used in `docs/IMPLEMENTATION_LEDGER.md`)

`NOT_STARTED` → `IN_PROGRESS` → `IMPLEMENTED` → `VERIFIED`, plus `BLOCKED` (needs a decision or
external access) and `FAILED` (attempted, does not work). **`IMPLEMENTED` ≠ `VERIFIED`.**

## 4. Commands

```bash
npm ci                 # install (CI uses this; lockfile is committed)
npm run dev            # Vite dev server (bind 0.0.0.0, proxies /api to the dev API)
npm run dev:api        # local API server for the same handlers the platform runs
npm run typecheck      # tsc -b + the test project
npm run lint           # ESLint (must be clean; see FND-006)
npm test               # Vitest: unit, API contract, security, guard tests
npm run licenses:check # dependency licence inventory (fails on denied licences)
npm run containers:check # docker-compose + Dockerfile validation
npm run build          # production bundle
npm run verify         # typecheck + lint + tests + licences + build (the CI gate)

# Python worker (separate process, see worker/)
python -m venv worker/.venv && worker/.venv/bin/pip install -r worker/requirements-dev.txt
worker/.venv/bin/python -m pytest worker/tests -q
worker/.venv/bin/python -m ruff check worker
worker/.venv/bin/python -m dubverse_worker            # starts /health + /ready + the job loop
worker/.venv/bin/python -m dubverse_worker --migrate  # applies db/migrations

# Containerised local stack
docker compose up -d postgres    # database only
docker compose up                # postgres + migrations + api + worker + web
docker compose --profile gpu up   # adds the GPU worker (needs the nvidia runtime)
```

## 5. Repository map

```
api/                 Vercel-style entrypoints: 3 lines each, no logic
server/              API core: config, kernel, auth, repository, validation, contracts, logging, handlers
src/                 React SPA (Vite, Tailwind v4, framer-motion)
worker/              Python media worker: durable queue consumer, FFmpeg pipeline, provider adapters
db/migrations/       Versioned SQL migrations (queue + audit trail today; app schema in P03)
deploy/              Reverse-proxy config for the containerised frontend
scripts/             dev API server, licence inventory, container validation, lint ratchet
docs/                Architecture, roadmap, ledger, acceptance matrix, security, deployment, API contract
tests/               Vitest suites; test-only fakes live in tests/fakes/ (never imported by src/ or api/)
worker/tests/        pytest suites; test-only fakes live in worker/tests/fakes.py
```

**Separation of concerns (do not collapse these):** the SPA never talks to the database, the API never
runs media processing, and the worker never serves user traffic. Work crosses the boundary only
through the `jobs` table, which the worker is the sole consumer of.

## 6. Definition of done for a phase

1. Every requirement in the phase has a status and, if `IMPLEMENTED`, a test or evidence trail.
2. `npm run verify` is green locally **and** in CI.
3. Documentation updated (`ARCHITECTURE`, `LEDGER`, `ACCEPTANCE_MATRIX`, and `SECURITY` if the
   threat model changed).
4. Regression test exists for every defect fixed in that phase.
5. No `TODO` left behind that hides an unfinished acceptance criterion — use the ledger instead.

## 7. What agents must ask before doing

* Enabling any metered/paid provider (needs budget authorization, R7).
* Choosing the compute topology for the media pipeline (GPU vs managed API).
* Changing the persistence provider (Supabase → Postgres/other) or the auth provider.
* Anything that would alter the product's public pricing or marketing claims.
