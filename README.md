# Dubbing AI (DubVerse)

AI video dubbing platform: upload a video, get it spoken in another language while preserving the
speaker's voice, the timing of the original delivery, and the background audio, with synchronised
subtitles.

> **Status: real speech recognition (Phase 03), a real translation stage (Phase 04), a real voice engine
> (Phase 05), a real audio timing/separation/mastering engine (Phase 06), a real video rendering/export
> engine (Phase 07), a durable twelve-stage orchestrator (Phase 08), a browser-tested studio (Phase 09) and
> sandbox billing with server-side entitlements (Phase 10); the product image has no FFmpeg, the
> job actions are not exposed over HTTP yet, the player still shows the original video, and no live
> payment can be taken — checkout runs against a local sandbox provider until the account owner approves
> live activation.** Uploads are resumable, a
> source file is validated by its bytes (not its name) and decoded in a sandboxed subprocess, and the
> transcript the UI shows is recognition output persisted with word timings, per-segment confidence,
> provider/model provenance and speaker labels — or nothing at all. Translation is a worker job with six
> providers, a glossary, a length budget and a quality report; a translated line carries the flags that
> asked for a human, and a review edit is attributed and kept in history. Synthesis renders those lines
> with licensed Kokoro voices — one voice per speaker, normalised numbers and names, segment-level
> caching, and independent QA that re-recognises English, measures clipping and silence, checks speaker
> consistency and re-renders defective segments a bounded number of times, then reports what is still
> wrong instead of shipping it. Fifteen real WAVs across English, Hindi, Hinglish, Japanese and Spanish
> are committed under `docs/phase05/`. Silence produces an empty transcript rather than fabricated text,
> an unconfigured engine releases the job instead of guessing, an English-only engine refuses Hindi
> rather than transliterating it, and with `TTS_PROVIDER` unset a synthesis request answers `503` and
> queues nothing. **Rendering works as an engine, not yet as a product path**: nine real renders (16:9, 9:16,
> 1:1, 720p→4K, soft and burned-in captions, multi-track) pass seven or eight verification gates each, but
> nothing queues a render and FFmpeg lives only in the worker's dev virtualenv. Accuracy is measured, not claimed: see
> [`docs/PHASE_03_ASR_EVALUATION.md`](docs/PHASE_03_ASR_EVALUATION.md) (WER 0.21–0.50 on English;
> Hindi/Hinglish/Japanese/Spanish recorded as *not executable*),
> [`docs/PHASE_04_MT_EVALUATION.md`](docs/PHASE_04_MT_EVALUATION.md) (one executed transliteration pair;
> the four vendor pairs recorded as *not executable* with no score at all) and
> [`docs/PHASE_05_VOICE_EVALUATION.md`](docs/PHASE_05_VOICE_EVALUATION.md) (five languages rendered;
> English intelligibility measured with a documented ASR noise floor; the other four report
> `asr_unavailable` rather than a score) and
> [`docs/PHASE_06_AUDIO_REPORT.md`](docs/PHASE_06_AUDIO_REPORT.md) (20 s and 240 s cases passing all six
> gates, a hostile case that fails the drift gate on purpose, and explicit separation limitations),
> [`docs/PHASE_07_RENDER_REPORT.md`](docs/PHASE_07_RENDER_REPORT.md) (nine rendered exports with their gate
> results, three gates that caught real defects, and lip-sync refused rather than simulated). Nothing in
> this repository is production-ready until
> [`docs/ACCEPTANCE_MATRIX.md`](docs/ACCEPTANCE_MATRIX.md) is fully `VERIFIED`.

## Quick start

```bash
npm ci                       # lockfile-exact install (Node >= 22)
cp .env.example .env.local   # required for sign-in and for any /api/* route to serve
npm run dev                  # SPA on http://localhost:5173 (proxies /api)
npm run dev:api              # API on http://localhost:8787 (/api/health, /api/ready)
npm run verify               # typecheck + lint ratchet + tests + licences + build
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
| API (current) | Vercel-style Node serverless entrypoints in `api/` over a testable core in `server/` |
| Persistence (current) | Supabase Postgres + Storage |
| Pipelines (current) | Separate long-running Python worker: sandboxed media ingest, VAD + chunked ASR (PocketSphinx / faster-whisper / hosted Whisper), clustering diarization. MT/TTS adapters are Phase 05 |
| Tests | Vitest |
| CI | GitHub Actions (`typecheck`, lint ratchet, tests, build) |

## Repository layout

```
api/            thin serverless entrypoints (three lines each)
server/         config, HTTP kernel, auth, repository, validation, contracts, logging, handlers
worker/         Python media worker: queue consumer, FFmpeg pipeline, provider adapters, pytest
db/migrations/  versioned SQL: queue, tenancy/RLS (0001–0007), transcripts + uploads (0008)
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

* **In use now:** PocketSphinx (BSD-2, en-US model bundled) as the offline ASR engine, with
  faster-whisper (MIT) and hosted Whisper available through configuration; **Kokoro-82M** (Apache-2.0,
  q8 ONNX) for speech, with espeak-ng (GPL-3.0) used only to phonemise. Model digests, licences and the
  route each weight was obtained by are in [`docs/phase05/models.md`](docs/phase05/models.md).
* **Approved:** Whisper (MIT/Apache-2.0) for ASR, MADLAD-400 (Apache-2.0) for MT, Chatterbox
  (MIT, watermarked) for TTS/cloning, Kokoro (Apache-2.0) for preset voices, ffmpeg **LGPL** build.
* **Forbidden in the production path:** NLLB-200 (CC-BY-NC-4.0), XTTS-v2 (CPoL non-commercial),
  F5-TTS / OpenAudio S1-mini (CC-BY-NC), **Demucs weights** (not MIT — "scientific purposes only").
* No metered provider is enabled without written budget authorization (`AGENTS.md` R7).

## Security

Do not report secrets in issues. Every `/api/*` route authenticates a Supabase session token and
scopes every read and write to that identity (defect D-07 closed in Phase 02); uploaded media is
private and served only through ownership-checked paths, and media decoding runs in a sandboxed
subprocess with no shell and no provider keys in its environment. See `docs/SECURITY.md` for the
threat model and the policies that gate launch.
