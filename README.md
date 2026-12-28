# Dubbing AI (DubVerse)

AI video dubbing platform: upload a video, get it spoken in another language while preserving the
speaker's voice, the timing of the original delivery, and the background audio, with synchronised
subtitles.

> **Status: release candidate `v0.18.0-rc.1` — audited, not commercially ready.** Eighteen phases are complete and
> the final audit (`docs/PHASE_18_FINAL_AUDIT.md`) is in. The pipeline is real end to end: uploads validated by their
> bytes, a durable queue with leases and dead letters, PocketSphinx/faster-whisper recognition, local NLLB
> translation, Kokoro synthesis, FFmpeg rendering with seven verification gates, a browser-tested studio, and
> server-side entitlements over a sandbox billing provider.
>
> **What is verified, with numbers.** English (US) dubbing passes every pre-registered threshold on the two cells
> that ran (WER 0.315, TTS lexical CER 0.019, RTF 1.06–1.32, all render gates). Noisy audio passes (WER 0.382).
> Multi-speaker (WER 0.538, number recall 0.50) and dense educational narration (WER 0.676) **fail their
> thresholds** and are documented rather than hidden. Japanese renders at RTF 1.85–1.89 and is **not** release
> quality. Kokoro synthesis was executed in eight languages (RTF 0.823–1.007). The production renderer produced a
> real H.264/AAC file that passed all seven of its gates. The operational layer was exercised on PostgreSQL 16:
> backup/restore 6/6 drills, three consecutive runs; a load test of 41 988 requests at p95 60 ms with a zero error
> rate; nine alert rules with 9/9 webhook deliveries. **328 requirements are tracked; 253 carry executed evidence,
> 46 are implemented, 13 are blocked, 4 have failed.**
>
> **What is not done — the four things that stop a commercial release.** These are named here, in the changelog and
> in the audit, and none of them is a documentation gap:
> 1. **The 25-cell acceptance matrix has not been executed.** Two cells ran and both failed their registered gates
>    (name recall 0.750 and 0.727 against a 1.0 gate). 23 cells are blocked: no translation provider is installed in
>    the shipped image, and two need a longer compute window than the audit host allows. So there is **no recorded
>    evidence of genuinely cross-language dubbing quality** — the recorded evidence is `en-US` → `en-US`.
> 2. **Nothing is deployed.** No cloud account, domain, Supabase project, pager or GPU host is attached. The
>    topology is *prepared and validated* (126 structural checks, a tested API entrypoint, verified backup/restore,
>    a fail-closed deploy pipeline) but has never run against a hosted environment. GPU inference is unverified.
> 3. **The legal layer is a draft.** The privacy policy and terms carry a draft banner, the consent record stores
>    the signed artefact but not a consent-text version or checksum, and no lawyer has reviewed the EU AI Act
>    Art. 50 / BIPA-style position.
> 4. **No sample media ships.** A demonstration needs the operator's own authorised media; `public/` holds icons
>    only.
>
> Read [`docs/SUPPORTED_LANGUAGES.md`](docs/SUPPORTED_LANGUAGES.md) for the honest language matrix,
> [`docs/PHASE_18_FINAL_AUDIT.md`](docs/PHASE_18_FINAL_AUDIT.md) for the readiness verdict and
> [`docs/BUYER_DOCUMENTATION.md`](docs/BUYER_DOCUMENTATION.md) for the handover package.

## Quick start

```bash
npm ci                       # lockfile-exact install (Node >= 22)
cp .env.example .env.local   # required for sign-in and for any /api/* route to serve
npm run dev                  # SPA on http://localhost:5173 (proxies /api)
npm run dev:api              # API on http://localhost:8787 (/api/health, /api/ready)
npm run verify               # typecheck + lint ratchet + tests + licences + deploy plan + build
node scripts/release-gate.mjs       # release readiness: documents, evidence, versions, thresholds
node scripts/phase10-evidence.mjs   # regenerate docs/phase10 (migrations, catalogue, test counts)

# Python media worker (separate process)
python -m venv worker/.venv
worker/.venv/bin/pip install -r worker/requirements-dev.txt
worker/.venv/bin/python -m dubverse_worker --migrate   # create the queue schema
worker/.venv/bin/python -m dubverse_worker             # /health, /ready + job loop
worker/.venv/bin/python -m pytest worker/tests -q

# Transcribe a file end to end (offline; the PocketSphinx model ships in the wheel)
export ASR_PROVIDER=pocketsphinx
worker/.venv/bin/python -m dubverse_worker.asr.evaluate --provider pocketsphinx \
  --json docs/phase03/asr-evaluation.json --markdown docs/PHASE_03_ASR_EVALUATION.md

# Translation: the offline provider needs no key; the hosted ones need PROVIDER_API_KEY_MT and a spend cap
export MT_PROVIDER=script_variant        # hi ⇄ hi-Latn only, in-repo tables, free
# export MT_PROVIDER=gemini PROVIDER_API_KEY_MT=... MONTHLY_SPEND_CAP_USD=...
worker/.venv/bin/python -m dubverse_worker.mt.evaluate \
  --output docs/phase04/mt-evaluation.json --markdown /tmp/mt-table.md
worker/.venv/bin/python -m dubverse_worker.mt.export_capabilities   # rewrites server/translation-capabilities.json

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
| API | Node 22, no framework: `api/**` entrypoints over a route kernel in `server/` (also runs under plain Node via `scripts/serve-api.mjs`) |
| Persistence | Supabase Postgres (or any managed Postgres) + private object storage; 13 checksummed migrations with RLS |
| Pipeline | Long-running Python worker: ingest, ASR, translation, TTS, render, seven gates — claimed from a durable Postgres queue, never run in a request |
| Observability | Prometheus `/metrics` on the worker, `/api/admin/health` + a console, 9 alert rules, structured JSON logs |
| Tests | Vitest (420), pytest (511), Playwright (14 specs), an acceptance harness with pre-registered thresholds |
| CI/CD | GitHub Actions: CI (typecheck, lint ratchet, tests, worker suite, browser suite, docker validation) and a gated deploy pipeline (`gate → build → migrate → deploy → smoke`) |

## Repository layout

```
api/            thin serverless entrypoints (three lines each)
server/         config, HTTP kernel, auth, repository, validation, contracts, logging, handlers
worker/         Python media worker: queue consumer, FFmpeg pipeline, provider adapters, pytest
db/migrations/  versioned SQL: queue, tenancy/RLS (0001–0007), transcripts + uploads (0008)
deploy/         nginx configs (plain + TLS), production compose, Kubernetes manifests, alert rules, Prometheus
src/            React app (pages/, components/, contexts/, lib/)
tests/          Vitest suites; test-only fakes live in tests/fakes/ (never imported by src/ or api/)
worker/tests/   pytest suites; test-only fakes live in worker/tests/fakes.py
scripts/        tooling (lint ratchet)
docs/           architecture, roadmap, ledger, acceptance matrix, security, deployment, audit
```

## Documentation (read in this order)

The release verdict is [`docs/PHASE_18_FINAL_AUDIT.md`](docs/PHASE_18_FINAL_AUDIT.md); the handover package
(architecture, inventory, setup, deployment, schema, API, licences, security, evidence, limitations, cost
assumptions, ownership) is [`docs/BUYER_DOCUMENTATION.md`](docs/BUYER_DOCUMENTATION.md).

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
10. [`docs/PHASE_03_REPORT.md`](docs/PHASE_03_REPORT.md) — media ingest + ASR as built, with the
    measured numbers and the limits of what this environment could execute.
11. [`docs/PHASE_03_ASR_EVALUATION.md`](docs/PHASE_03_ASR_EVALUATION.md) — generated WER/CER/RTF and
    timestamp checks per recording.
12. [`docs/PHASE_04_MT_EVALUATION.md`](docs/PHASE_04_MT_EVALUATION.md) — translation corpus results and
    which pairs could not be executed.
13. [`docs/PHASE_05_VOICE_EVALUATION.md`](docs/PHASE_05_VOICE_EVALUATION.md) — voice engine: 15 rendered
    clips in five languages, QA measurements, and what no recogniser could verify.
14. [`docs/phase05/models.md`](docs/phase05/models.md) — TTS model/licence registry, digests and how the
    weights were obtained.
15. [`docs/PHASE_06_AUDIO_REPORT.md`](docs/PHASE_06_AUDIO_REPORT.md) — separation, timing and mastering as
    measured, with the gates each case passed or failed.
16. [`docs/PHASE_09_STUDIO_REPORT.md`](docs/PHASE_09_STUDIO_REPORT.md) — the studio as measured: timeline
    editing with server-side version history, original/dubbed comparison, decoded waveforms, measured
    completion estimates, and nine browser tests run in CI against the real API handlers.
17. [`docs/PHASE_08_PIPELINE_REPORT.md`](docs/PHASE_08_PIPELINE_REPORT.md) — durable orchestration as measured:
    twelve stages, checkpoints, leases, backoff, cancel/pause, dead letters, and 8/8 reliability scenarios
    against real PostgreSQL, including a worker crash and a corrupted render that must be refused.
18. [`docs/PHASE_07_RENDER_REPORT.md`](docs/PHASE_07_RENDER_REPORT.md) — rendering and export as measured:
    copy-versus-encode decisions, subtitle formats, verification gates, and what is not shipped.
19. [`docs/API_CONTRACT.md`](docs/API_CONTRACT.md) — versioned API contract, error taxonomy, worker surface.
20. [`docs/DEPENDENCY_LICENSES.md`](docs/DEPENDENCY_LICENSES.md) — generated dependency licence inventory.
21. [`docs/PHASE_10_BILLING_REPORT.md`](docs/PHASE_10_BILLING_REPORT.md) — billing as measured: signature-verified
    webhooks (forged/stale/tampered all rejected), plan entitlements enforced at job creation, atomic credit
    reservations, idempotent settlement and reconciliation, with the generated evidence in
    [`docs/phase10/EVIDENCE.md`](docs/phase10/EVIDENCE.md). Sandbox only; tax/refund/compliance gaps are listed.
22. [`docs/PHASE_11_QA_REPORT.md`](docs/PHASE_11_QA_REPORT.md) — independent QA pass: thresholds registered
    before any run, three consecutive acceptance runs on unchanged fixtures, the full 5-language ×
    5-duration matrix with every cell either measured or `BLOCKED` and why, eight product defects found and
    fixed (including Hinglish being undubbable and a delivered master at −17 LUFS), the security audit's
    four advisories closed, and what a reviewer can verify without re-running anything
    ([`docs/phase11/EVIDENCE.md`](docs/phase11/EVIDENCE.md)).

### Operator, buyer and legal documents (Phase 12)

23. [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) — topology, images, environment contract, backups, rollout and
    rollback, and **exactly what has and has not been verified**.
24. [`docs/INSTALLATION.md`](docs/INSTALLATION.md) · [`docs/DEVELOPMENT_LINUX.md`](docs/DEVELOPMENT_LINUX.md) ·
    [`docs/DEVELOPMENT_WINDOWS.md`](docs/DEVELOPMENT_WINDOWS.md) · [`docs/DOCKER_DEPLOYMENT.md`](docs/DOCKER_DEPLOYMENT.md)
    · [`docs/SUPABASE_SETUP.md`](docs/SUPABASE_SETUP.md) · [`docs/PROVIDERS.md`](docs/PROVIDERS.md) — getting it
    running, on your machine and on yours.
25. [`docs/OPERATIONS.md`](docs/OPERATIONS.md) — the runbook: every alert, what it means, what to do, and the
    restore procedure.
26. [`docs/API.md`](docs/API.md) — how to call the API; [`docs/API_CONTRACT.md`](docs/API_CONTRACT.md) is the
    reference (now including the admin health surface).
27. [`docs/SUPPORTED_LANGUAGES.md`](docs/SUPPORTED_LANGUAGES.md) — the honest matrix: catalogue vs configured vs
    verified vs release quality, with the measured numbers.
28. [`docs/USER_GUIDE.md`](docs/USER_GUIDE.md) · [`docs/TROUBLESHOOTING.md`](docs/TROUBLESHOOTING.md) ·
    [`docs/SUPPORT_AND_FEEDBACK.md`](docs/SUPPORT_AND_FEEDBACK.md) — for the person using it.
29. [`docs/DATA_RETENTION.md`](docs/DATA_RETENTION.md) · [`docs/PRIVACY_POLICY.md`](docs/PRIVACY_POLICY.md)
    (draft) · [`docs/TERMS_OF_SERVICE.md`](docs/TERMS_OF_SERVICE.md) (draft) ·
    [`docs/VOICE_CONSENT_AND_AUP.md`](docs/VOICE_CONSENT_AND_AUP.md) — data, consent and acceptable use.
30. [`docs/PRICING_MODEL.md`](docs/PRICING_MODEL.md) — measured costs, assumed prices, and which is which.
31. [`docs/BUYER_DOCUMENTATION.md`](docs/BUYER_DOCUMENTATION.md) — technical due diligence for an acquirer.
32. [`docs/PHASE_12_RELEASE_REPORT.md`](docs/PHASE_12_RELEASE_REPORT.md) — the final audit: implemented,
    verified, failed, blocked, CI results, acceptance results, security findings, deployment status, cost and
    performance, remaining limitations.
33. [`CHANGELOG.md`](CHANGELOG.md) — versions, including what each one does not contain.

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
* `npm run deploy:check` — 126 structural assertions over the compose file, Kubernetes manifests, alert rules,
  scrape configuration, TLS configuration, production Dockerfile and deploy workflow.
* `node scripts/release-gate.mjs` — documentation present and filled, one version string across three files,
  Phase 11 evidence intact, thresholds unloosened, no tracked secrets, limitations section on the landing page.
  Current run: **42/42 mandatory gates pass**, with six environmental items listed as unverifiable (image builds,
  a live deployment, real Supabase JWTs, TLS issuance, a real pager, GPU execution).
* `npm run audit:phase18` — the repository audit: duplicate requirement ids, statuses outside the ledger's
  vocabulary, a summary table that disagrees with its own rows, TODO markers in product code, simulated behaviour
  defined outside `tests/`, unused declared dependencies, broken relative links, version drift, advertised features
  with no implementation or no evidence, and credential-shaped strings. Current run: **0 problems**.
* `npm run sbom` — CycloneDX 1.5 bill of materials from `package-lock.json` and the worker lockfiles
  (`docs/phase18/SBOM.cdx.json`, 396 components); `npm run sbom -- --check` fails if it is stale.
* `npm run build` — production bundle.
* `tests/qa/marketing-claims.test.ts` — the product page cannot re-acquire a claim the product cannot meet.
* CI also lints and tests the Python worker (`ruff`, `pytest`), **starts** it and asserts `/health`
  is 200 while `/ready` is 503 with named checks, and validates the container configuration.
* `.github/workflows/phase13-inference.yml` — the evidence job: installs the three pinned closures, builds the
  CPU image with digest-verified weights, and **inside that image** synthesises eight languages, transcribes
  them, renders a real MP4 through the production wrapper, and reads `/health`/`/ready`. GPU image builds are
  recorded as `gpu_inference: unverified`.

## Licensing & model policy (summary)

Verified 2026-12-26; full table with sources in `docs/ARCHITECTURE.md` §2.3.

* **In use now:** Kokoro-82M (Apache-2.0, q8 ONNX, 8 languages) for speech with its voice bank, espeak-ng
  (GPL-3.0) used only to phonemise, faster-whisper (MIT, 100 languages) with CTranslate2 for recognition off
  the pinned hub revision, PocketSphinx (BSD-2, en-US) where a fully offline engine is required, and ffmpeg +
  ffprobe for rendering. Every one of those digests is recorded in
  `worker/dubverse_worker/model_manifest.json` and verified before use; the licence table, including the
  models, is generated into [`docs/DEPENDENCY_LICENSES.md`](docs/DEPENDENCY_LICENSES.md).
* **Approved:** Whisper (MIT/Apache-2.0) for ASR, MADLAD-400 (Apache-2.0) for MT, Chatterbox
  (MIT, watermarked) for TTS/cloning, Kokoro (Apache-2.0) for preset voices, and an **LGPL** ffmpeg build —
  which is the licence-compliant alternative to the GPL build the image currently installs from Debian
  (`docs/PHASE_13_REPORT.md` §8 states the obligation and the packaging option).
* **Forbidden in the production path:** NLLB-200 (CC-BY-NC-4.0), XTTS-v2 (CPoL non-commercial),
  F5-TTS / OpenAudio S1-mini (CC-BY-NC), **Demucs weights** (not MIT — "scientific purposes only").
* No metered provider is enabled without written budget authorization (`AGENTS.md` R7).

## Security

Do not report secrets in issues. Every `/api/*` route authenticates a Supabase session token and
scopes every read and write to that identity (defect D-07 closed in Phase 02); uploaded media is
private and served only through ownership-checked paths, and media decoding runs in a sandboxed
subprocess with no shell and no provider keys in its environment. See `docs/SECURITY.md` for the
threat model and the policies that gate launch.
