# ARCHITECTURE

Status: **Phase 02 (containment)** — this document describes (A) what exists today, verified by
inspection and tests, and (B) the target architecture that Phases 03–10 implement. Anything in (B)
is a plan, not a claim of existing functionality. Section 1.1 describes the *pre-Phase-02* behaviour
and is retained as the audit record; see `docs/AUDIT_PHASE_02.md` for what replaced it.

---

## 1. As-built system (Phase 02 — current)

```
Browser (React 19 SPA, Vite 7, Tailwind 4)
   │  src/lib/auth.ts   — Supabase passwordless session, access token in memory
   │  src/lib/api.ts    — fetch('/api/...') + Authorization: Bearer <token>; typed errors
   ▼
Vercel serverless entrypoints (api/**/*.js — 3 lines each: wire a handler to the kernel)
   ▼
server/kernel.js  — config → CORS → method → auth → body → handler → one error envelope
   ├── server/config.js      fail-closed env validation (CONFIG_INVALID)
   ├── server/auth.js        token → identity (no identity from query/body)
   ├── server/validation.js  Zod schemas + server-owned field rejection
   ├── server/repository.js  ownership predicates on every query
   └── server/deps.js        the only place the service-role client is created
   ▼
Supabase Postgres (RLS to be added in Phase 03) · Storage (Phase 04)
```

### 1.0 As-built before Phase 02 (audit record, commit `01a92d1`)

```
Browser → fetch('/api/...') with no credentials, no auth header
   ▼
Vercel serverless functions (api/*.js, plain Node ESM)
   │  each handler imports api/db-client.js which instantiates the Supabase client
   │  with SUPABASE_SERVICE_ROLE_KEY (bypasses RLS by design)
   ▼
Supabase Postgres + Storage bucket "videos" (public URL)
```

### 1.1 Data flow of a "dub" **before** Phase 02 (audit record)

1. `CreateDubModal` collects a title, target language and source (sample / URL / 11 MB base64 upload).
2. It writes a `projects` row and N `subtitles` rows whose text comes from
   **`src/lib/dubEngine.ts` — a hardcoded 10-sentence transcript with hand-written translations
   for 12 languages** (`TRANSLATIONS`). Timings are fabricated by dividing the video duration into
   N equal slots (`buildSubtitles`). The source video's real audio is never read.
3. `Studio.simulate()` (src/pages/Studio.tsx:50–67) increments `progress` by `6 + random(9)` every
   900 ms, derives a stage label from the number, and on `progress >= 100` writes
   `status = 'completed'` to the database.
4. `ProjectDetail` then displays "Dub complete", a pipeline checklist, and three hardcoded quality
   scores (`98.2%`, `99.1%`, `4.8/5`).
5. `VideoPlayer` plays **`project.video_url` — the original, undubbed source video** with overlaid
   subtitle text. No dubbed audio is ever produced; `dubbed_video_url` does not exist in the schema.
6. `CheckoutModal` takes raw card number/expiry/CVC into React state, waits 1.4 s, POSTs a
   `purchases` row with `status:'completed'` from the browser, then PUTs a wallet credit increment.

**Conclusion (Phase 01): no part of the dubbing pipeline exists.** The product's central promise was
simulated. Phase 02 deleted every mechanism above; the pipeline is still not implemented, but nothing
fakes it any more, and the UI now reports `503 FEATURE_NOT_CONFIGURED` instead of progress.
This is recorded as defects D-01 … D-12 in `docs/AUDIT_PHASE_01.md` and as requirements `DUB-*`,
`UI-*`, `BIL-*` in the ledger.

### 1.2 Why the Phase 01 backend could not be extended in place

| Constraint | Phase-01 evidence | Consequence (all addressed in P02 except the last three) |
|---|---|---|
| No authentication or tenancy | zero occurrences of `Authorization`/session verification under `api/`; identity is `?email=` / `body.user_email` | every record was world-readable and world-writable (IDOR) |
| Service-role key on every request path | `api/db-client.js:4-8` | one handler bug = full database compromise. Now confined to `server/deps.js` |
| Wildcard CORS | `Access-Control-Allow-Origin: *` in all 12 handlers | any website could drive the API. Now an explicit allow-list, enforced at boot |
| Serverless-only compute | `vercel.json`, `api/*.js` | no ffmpeg, no GPU, 4.5 MB body cap, no long-running jobs |
| No queue/worker | none in repo | a real 10-minute transcription cannot run on this path |
| No schema in repo | no migrations/SQL anywhere | the database cannot be created or versioned |

### 1.3 Foundation as built (Phases 01–02)

| Layer | Component | Where | Verified by |
|---|---|---|---|
| Frontend | React 19 SPA, same visual identity | `src/` | `npm run build`, typecheck |
| API | HTTP kernel + 13 routes, one error envelope, response contracts | `server/`, `api/` | 120 Vitest tests incl. `tests/foundation.test.ts` |
| API transport (local) | plain-Node adapter for the same handlers, `/api/v1` normalisation | `scripts/dev-api.mjs` | started and probed (`/api/health` 200, `/api/ready` 503 with checks) |
| Logging | one JSON record per line, request/job correlation, secret redaction | `server/log.js`, `worker/dubverse_worker/log.py` | `tests/foundation.test.ts`, `worker/tests/test_log.py` |
| Contracts | request schemas (Zod) + response schemas validated in the kernel | `server/validation.js`, `server/contracts.js` | `CONTRACT_VIOLATION` test |
| Database | versioned migrations + checksum drift detection | `db/migrations/`, `worker/dubverse_worker/migrate.py` | `worker/tests/test_migrate.py` |
| Queue | `jobs` + `job_events`, atomic claim (`FOR UPDATE SKIP LOCKED`), lease, retry bound | `db/migrations/0001_jobs_queue.sql`, `worker/dubverse_worker/queue.py` | SQL invariants asserted in `worker/tests/test_queue.py` |
| Worker | config validation, readiness, FFmpeg wrapper, adapter boundary, job loop | `worker/dubverse_worker/` | 79 pytest tests; process started and probed |
| Containers | API, worker, web images + compose stack (CPU default, GPU profile) | `Dockerfile*`, `web.Dockerfile`, `worker/Dockerfile`, `docker-compose.yml` | `scripts/validate-containers.mjs` (37 structural checks) |
| Licences | dependency inventory generated from the installed tree + Python lock | `scripts/license-inventory.mjs`, `docs/DEPENDENCY_LICENSES.md` | CI `--check`, `tests/deploy-config.test.ts` |

### 1.4 Why the AI providers are absent on purpose

`worker/dubverse_worker/adapters.py` defines the ASR/MT/TTS/separation protocols and resolves every
stage to a `MissingAdapter`. That is not unfinished glue: enabling a metered provider requires
(a) written budget authorization with a hard cap (rule R7) and (b) a licence check per model
(rule R8). The worker therefore reports `not_ready` and claims no jobs, and the API refuses job
creation with `503 PIPELINE_NOT_CONFIGURED`. Nothing pretends to dub.

## 2. Target architecture

```
┌────────────────────────────  Client (React SPA, unchanged identity)  ───────────────────────────┐
│  Auth session (JWT)  ──►  API client attaches Authorization header                             │
│  Truthful job states  ◄──  GET /api/projects/:id (status, stages, artefacts)                     │
└──────────────────────────────────────────────┬──────────────────────────────────────────────────┘
                                               │ HTTPS
┌──────────────────────────────────────────────▼──────────────────────────────────────────────────┐
│  API layer (Node runtime, authenticated, rate-limited, Zod-validated)                            │
│   • POST /api/uploads/intent      → presigned PUT (no base64 in JSON)                            │
│   • POST /api/projects            → creates job in status=queued, reserves credits              │
│   • GET  /api/projects/:id        → own projects only (RLS-backed)                              │
│   • POST /api/billing/checkout    → Stripe Checkout Session                                     │
│   • POST /api/billing/webhook     → signature-verified, idempotent ledger writes                │
│   • POST /api/voices/:id/consent  → consent artefact + checksum                                 │
└───────────────┬─────────────────────────────────────────────┬───────────────────────────────────┘
                │ SQL (least privilege, RLS)                  │ enqueue
┌───────────────▼────────────────┐              ┌─────────────▼───────────────────────────────────┐
│ Postgres (Supabase)            │              │ Dubbing worker (long-running container)         │
│ users, wallets, credit_ledger  │              │  ffmpeg/ffprobe + provider adapters             │
│ projects, job_events,          │◄─────────────┤  stages, each writes job_events rows            │
│ subtitles, voices, consents,   │  job state   │  retries with idempotency keys                  │
│ purchases, webhook_events      │              │  GPU optional (managed API path)                │
└───────────────┬────────────────┘              └─────────────┬───────────────────────────────────┘
                │                                             │
        Storage (private buckets, signed URLs) ◄──────────────┘ artefacts:
        source video · dubbed audio · muxed video · SRT/VTT · stems
```

### 2.1 Job state machine (single source of truth)

```
queued → ingesting → transcribing → translating → synthesizing → aligning → mixing → muxing → completed
                                                                                          ↘ failed
any non-terminal state → cancelled
```
* Transitions are written **only** by the worker (`job_events` append-only; `projects.status`
  is a materialized view of the latest event). The browser can never advance a job. — satisfies `UI-001`, `DAT-004`.
* `progress` is derived from weighted stage completion, not random numbers.
* Every stage records `started_at`, `finished_at`, provider id, model id + revision, cost estimate.

### 2.2 Provider adapter contract (`DUB-012`)

```ts
interface AsrProvider   { transcribe(input: AudioRef, opts: AsrOpts): Promise<Transcript> }      // word timestamps required
interface TranslateProvider { translate(segs: Segment[], target: Bcp47, ctx: Glossary): Promise<Translation[]> }
interface TtsProvider   { synthesize(text: string, voice: VoiceRef, opts: TtsOpts): Promise<AudioRef> }
interface SeparationProvider { separate(input: AudioRef): Promise<{ background: AudioRef; speech?: AudioRef }> }
interface MuxProvider   { mux(video: MediaRef, audio: AudioRef, subs: Subtitle[], out: MediaRef): Promise<MediaRef> }
```
Resolution rules (fail-closed, `R3`): adapters are chosen from server env; if none is configured for a
required stage the job fails with `PROVIDER_NOT_CONFIGURED` and the UI shows an accurate error.
Adapters must declare `{ id, licence, requiresConsent, costPerMinute }`.

### 2.3 Model registry — licences verified 2026-12-26 (rule R8)

| Stage | Candidate | Licence (weights) | Commercial use | Decision |
|---|---|---|---|---|
| ASR | OpenAI Whisper large-v3-turbo (via faster-whisper / CTranslate2) | MIT (weights + code; large-v3 Apache-2.0) | ✅ | **approved** — primary self-hosted ASR, word timestamps via WhisperX-style alignment |
| MT | google/madlad400-3b-mt (CTranslate2 int8) | Apache-2.0 | ✅ (card says "not assessed for production" → needs eval) | **approved candidate** |
| MT | facebook/nllb-200-* | CC-BY-NC-4.0 | ❌ | **forbidden** |
| MT | Commercial API (e.g. DeepL/Azure/Gemini) | vendor terms | ✅ with authorization | optional adapter, **needs budget approval** |
| TTS + cloning | Resemble **Chatterbox Multilingual V3 / Turbo / Nano** | MIT (code + weights), PerTh watermark built in | ✅ | **approved candidate**; note project was retired upstream Aug 2026 → pin revision, keep abstraction |
| TTS + cloning | Coqui **XTTS-v2** | Coqui Public Model License (non-commercial, covers outputs) | ❌ | **forbidden** |
| TTS + cloning | F5-TTS, Fish/OpenAudio S1-mini | CC-BY-NC(-SA) | ❌ | forbidden |
| TTS preset | Kokoro-82M | Apache-2.0 | ✅ | optional preset voice pack |
| Separation | Meta **Demucs / HTDemucs weights** | code MIT, **weights not MIT** ("scientific purposes only") | ❌ | **forbidden** |
| Separation | SCNet small (author states MIT weights) | MIT (claim to re-verify at pin time) | ⚠️ verify + MUSDB18 training-data terms | candidate, needs legal sign-off |
| Separation | Managed API (e.g. LALAL/audio-separator SaaS) | vendor terms | ✅ with authorization | optional, needs budget approval |
| Media | ffmpeg | LGPL build (or GPL build if distributed as separate binary) | ✅ if LGPL build | use LGPL build, ship as separate process |
| Watermark | Perth (via Chatterbox) | MIT | ✅ | keep enabled |

Hardware: self-hosted ASR large-v3-turbo needs ~6–10 GB VRAM (or CPU with large slowdown); Chatterbox
Multilingual V3 ~8 GB VRAM (Nano runs on CPU). This repo's CI has no GPU — see §5.

**As shipped (Phase 13).** The table above is the decision record; the operational truth is
`worker/dubverse_worker/model_manifest.json`, which carries the inspected revision, size, SHA-256, licence and
language list of every weight that ships, and `docs/DEPENDENCY_LICENSES.md`, which renders it together with all
four Python locks. Two entries differ from the "approved" list and are named there rather than glossed over:
Debian's **ffmpeg is the GPL build** (obligation and the LGPL alternative: `docs/PHASE_13_REPORT.md` §8), and the
**Kokoro voice bank** is Apache-2.0 including the voices, verified byte-for-byte from the pinned npm artefacts.

## 3. Data model (target, `DAT-001`)

```sql
users(id uuid pk, email citext unique, created_at)
wallets(user_id fk pk, plan_id, updated_at)                       -- balance = fold(credit_ledger)
credit_ledger(id, user_id, delta_minutes int, reason enum, ref_type, ref_id, idempotency_key unique, created_at)
projects(id, user_id, title, source_language, target_language, source_media_id,
         status enum, stage, progress_pct, reserved_minutes, consumed_minutes,
         dubbed_video_url, dubbed_audio_url, error_code, created_at, updated_at)
job_events(id, project_id, from_status, to_status, stage, detail jsonb, created_at)  -- append-only
media(id, user_id, project_id, kind enum, storage_path, bytes, duration_s, sha256, codec, created_at)
subtitles(id, project_id, sequence, start_ms int, end_ms int, source_text, translated_text, edited_by_user bool)
voices(id, owner_user_id nullable, name, language_code, kind enum{preset,cloned},
       licence, sample_path, consent_id nullable, watermark bool, is_public bool)
voice_consents(id, voice_id, speaker_name, speaker_email, consent_text_version, signed_at,
               evidence_path, sha256, revoked_at nullable)
purchases(id, user_id, stripe_session_id unique, stripe_payment_intent, amount_cents, currency,
          kind, item_ref, minutes_granted, status, created_at)
webhook_events(id, provider, external_id unique, payload_sha256, processed_at)   -- replay protection
```
RLS: every table is `user_id = auth.uid()` for the `authenticated` role; the API additionally
re-checks ownership (`SEC-003`, defense in depth). Service-role access is confined to the worker
and webhook handlers.

## 4. Timing / quality strategy (`DUB-005`, `DUB-006`, `DUB-015`)

1. **Segment** the transcript at sentence/clause boundaries with word-level timestamps.
2. **Translate** with whole-video context and a glossary; return per-segment text plus a length hint.
3. **Length-aware synthesis**: measure the synthesised duration per segment; if it exceeds the slot by
   >12 %, retry once with a compression instruction (Chatterbox has no speed control → apply
   ffmpeg `atempo` within [0.85, 1.15] and re-measure); distribute residual drift across neighbours
   rather than letting it accumulate.
4. **Align**: derive subtitle timings from the synthesised audio's real word/sentence boundaries, not
   from an even split.
5. **Mix**: `background + dubbed_speech × gain`, loudness-normalise to −16 LUFS (EBU R128) using
   `ffmpeg loudnorm`, two-pass.
6. **Mux**: `-c:v copy` (no re-encode) + AAC audio + soft subtitle track; verify output with ffprobe
   (duration delta < 250 ms, audio stream present, moov atom valid).
7. **Quality metrics** shown in UI must be *measured*: ASR confidence, per-segment length deviation,
   LUFS, mux verification result. No invented percentages (`UI-003`).

## 5. Execution environments & known capability limits

| Environment | ffmpeg | GPU | Model weights | What can be verified there |
|---|---|---|---|---|
| Local audit sandbox | obtainable via npm `ffmpeg-static` (no ffprobe; PyAV fallback) | none (2 vCPU) | Kokoro only — egress restricted to npm/pypi/github, **no Hugging Face** | unit, API, media ops, **real Kokoro synthesis (8 languages)** and a **real H.264/AAC render**; no recognition |
| GitHub Actions runner | image ffmpeg + ffprobe | none | Kokoro **and** faster-whisper (hub reachable) | everything the audit sandbox can do, **plus recognition**, **inside the built image** (`phase13-inference.yml`) |
| Worker host with a GPU (TBD) | image ffmpeg + ffprobe | 1× 12–24 GB GPU recommended | baked or mounted, digest-verified | the same evidence command, and the only place GPU inference can be promoted from `unverified` |
| Managed-API mode (TBD) | ffmpeg only | none | vendor | real end-to-end via commercial APIs (needs budget approval) |

**Honest consequence (updated by Phase 13).** Inference now runs in two of those environments: Kokoro synthesis
and the FFmpeg renderer execute in the audit sandbox, and the evidence workflow executes synthesis, recognition
and rendering *inside the CPU image*. What remains unexecuted is **GPU inference** — no environment in this
repository has a device — so `DUB-003/005/006` keep a GPU caveat, `gpu_inference` reads `unverified` in the
capability matrix, and rule R10 still forbids promoting that claim on the strength of a successful build
(`docs/PHASE_13_REPORT.md` §7). Model facts — digests, revisions, licences, language counts — are not prose in
this document any more: they live in `worker/dubverse_worker/model_manifest.json` and are checked by
`python -m dubverse_worker.models verify`.

## 6. Open decisions (blocking Phases 05–07)

1. **Compute topology**: self-hosted GPU worker vs managed APIs vs hybrid. Drives cost, latency,
   and whether voice cloning is possible at all.
2. **Budget authorization** for any paid provider (rule R7), with a hard monthly cap.
3. **Auth + persistence provider**: keep Supabase (fastest, already wired) with RLS, or move to a
   Postgres + own-auth stack.
4. **Voice-cloning product scope**: ship "clone from source video", "upload a consent-verified voice",
   or preset voices only for v1 (licence + consent burden differs sharply).


### Production verification checkpoint

The existing local model registry also drives the second-pass Faster-Whisper verification adapter.
The production Compose template requires a separate pinned checkpoint using QA_ASR_MODEL_PATH.
The fetcher records its immutable revision and file digests; the readiness probe refuses invalid
or missing pins. No new model family or dependency was added. See [provider configuration](PROVIDERS.md).
