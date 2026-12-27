# MASTER ROADMAP

Ten phases. Each phase has **entry criteria**, a **scope**, and **exit criteria** that must be met
and evidenced before the next phase starts. Requirement IDs refer to `docs/IMPLEMENTATION_LEDGER.md`.
Status of the roadmap itself: **P01–P03 done**, P04–P10 partially delivered (media ingest, validation,
speech recognition, the translation stage, the voice engine, the audio timing/separation/mastering engine, the
video rendering/export engine, the durable orchestrator, the browser-tested studio and sandbox billing with
server-side entitlements have shipped; remote-URL ingestion, length-aware lip-sync, the HTTP surface for
mastering, the product image's FFmpeg, the `render` pipeline job, the dubbed-media preview in the UI, live
payments and tax/refund automation have not). Per-requirement status is in
`docs/IMPLEMENTATION_LEDGER.md`; the Phase 03 evidence is `docs/PHASE_03_REPORT.md`, the Phase 04 evidence is
`docs/PHASE_04_MT_EVALUATION.md` the Phase 05 (voice) evidence is `docs/PHASE_05_VOICE_EVALUATION.md`, the Phase 06 (audio) evidence is
`docs/PHASE_06_AUDIO_REPORT.md` with its artefacts in `docs/phase06/`, and the Phase 07 (render) evidence is
`docs/PHASE_07_RENDER_REPORT.md` with its artefacts in `docs/phase07/`.

Legend: ✅ done · 🟡 in progress · ⬜ not started · ⛔ blocked on a decision or external access

---

## P01 · Audit, baseline & engineering guardrails — ✅

* **Why first:** every later phase needs a trustworthy gate and an accurate map of what is fake.
* **Scope:** full source audit; defect register with evidence; requirement registry; CI that runs
  typecheck + tests + build; lint ratchet (debt budget, no new violations); docs suite.
* **Exit criteria:** `npm run verify` green in CI; defect register published; all seven tracking docs
  exist with requirement IDs; no production code changed for behaviour (this phase is non-destructive).
* **Outcome reference:** `docs/AUDIT_PHASE_01.md`.

## P02 · Containment: remove deception and close the open door — ✅

* **Entry:** P01 exit met.
* **Scope (all S1/S2 defects that are provider-independent):**
  * Delete fake checkout; **no card data may ever be collected by this app** (`SEC-005`). Checkout
    becomes a server-created Stripe session, disabled and clearly labelled while unconfigured.
  * Delete client-side credit mutation; wallet is read-only to clients (`BIL-003`, `SEC-002`).
  * Authenticate every handler; derive identity from a verified Supabase JWT; enforce ownership
    (`SEC-002`, `SEC-003`). All endpoints fail closed (401/403) with no session.
  * Remove `Access-Control-Allow-Origin: *`; allow only configured origins (`SEC-001`).
  * Delete the browser progress simulator and all `status='completed'` writes from the client;
    jobs are read-only for clients and render "not yet processed" truthfully (`UI-001`, `DAT-004`).
  * Remove fabricated quality scores and dead sliders (`UI-003`, `UI-006`).
  * Correct substantiated-claim violations in marketing copy (`UI-008`).
  * Delete canned transcripts/translations from all production paths (`DUB-003`, `DUB-005`).
* **Exit criteria:** `grep`-verifiable absence of `simulate`, `demo@`, `4242`, canned `TRANSLATIONS`
  in `src/` and `api/`; new unit/API tests prove 401/403 on every route and prove a client cannot
  change credits; security tests in `tests/security/` pass.
* **Risk if skipped:** shipping a "dubbing" product that emits nothing while charging for it.

## P03 · Data layer, identity & tenancy — ✅

* **Entry:** P02 done; decision **D-3** (Supabase + RLS vs. own Postgres/auth) taken.
* **Scope:** versioned migrations for the schema in `ARCHITECTURE.md` §3; RLS policies per table;
  append-only `credit_ledger`; `job_events`; ownership tests; local dev datastore so the API runs and
  is testable without production credentials (`DAT-007`); seed data separated from fixtures.
* **Exit criteria:** `supabase db reset` (or equivalent) reproduces the schema from zero on CI;
  RLS tests prove cross-tenant reads/writes fail; ledger balance is derived, never stored.

## P04 · Media ingest & validation — 🟡

* **Entry:** P03 done.
* **Scope:** presigned direct-to-storage uploads (no base64 in JSON), private buckets + signed
  read URLs, ffprobe validation (container/codec/duration/resolution/bitrate), size & duration caps,
  per-user quotas, remote-URL ingestion with SSRF allow-list and size caps, committed sample media
  (`UI-004`, `DUB-001`, `SEC-006`, `SEC-008`, `SEC-011`).
* **Exit criteria:** integration test uploads a real fixture video, gets a private object, and the
  API rejects oversized/wrong-MIME/SSRF inputs; duration comes from ffprobe, never from the client.
* **Delivered:** resumable upload sessions with a signed direct-to-storage target and monotonic
  progress; signature/codec/duration/size validation on the worker (never from the client);
  sandboxed decode to 16 kHz mono; private buckets with ownership-checked reads.
* **Not delivered:** per-user quotas, remote-URL ingestion (SSRF allow-list), and a
  committed fixture *video* (only audio fixtures exist, because no encoder is available here).

## P05 · Dubbing pipeline core — 🟡 ⛔ (decision D-1/D-2)

* **Entry:** P04 done **and** compute topology + provider budget authorized (rules R7/R8).
* **Scope:** worker runtime with ffmpeg; queue with leases, retries, idempotency; ASR with word
  timestamps; context-aware MT with glossary; length-aware TTS; background preservation; loudness
  normalisation; video mux (`-c:v copy`); subtitle generation from real timings; measured metrics;
  adapter fail-closed behaviour; artefacts persisted with checksums.
* **Exit criteria:** one real fixture video produces a real dubbed MP4 in the target language,
  verified by ffprobe + human spot check, with `job_events` showing every stage; a 5-minute video
  completes inside the SLO; cost per minute measured and recorded.
* **Delivered (ASR + MT halves):** VAD, chunked recognition with timestamp reconciliation, sentence
  segmentation, clustering diarization, transcript persistence/editing/regeneration, three ASR
  adapters and a measured evaluation harness (English executes; Hindi/Hinglish/Japanese/Spanish are
  blocked on multilingual weights — `docs/PHASE_03_ASR_EVALUATION.md`). Translation: six providers
  behind one fail-closed transport, context batching, glossary with do-not-translate masking, length
  budgets, a quality report with error/warning flags, attributed review edits, selective
  regeneration, and a corpus harness with controls (`docs/PHASE_04_MT_EVALUATION.md`; 1 of 5 pairs
  executed because no provider key or network exists here).
* **Delivered (voice half):** one provider interface over seven engines with a verified licence/capability
  registry, 45 licensed Kokoro stock voices, deterministic per-speaker voice assignment, text normalisation
  (numbers, money, units, dates, abbreviations) with a workspace pronunciation dictionary, prosody markup
  (pause/rate/emphasis) mapped to what the model can actually express, segment-by-segment synthesis with a
  content-addressed cache, bounded provider fallback, slot fitting that re-renders faster instead of
  time-stretching, independent QA (acoustics, ASR lexical, calibrated speaker consistency), bounded
  regeneration of defective segments, consent-scoped cloning that is refused while no consented provider
  exists, and a timeline renderer. **Real audio in five languages** with measured QA — see
  `docs/PHASE_05_VOICE_EVALUATION.md` and `docs/phase05/quality.json`. Hosted vendors, Piper and Chatterbox
  are recorded `not_executable` with the command that would run them, never scored.
* **Delivered (audio half of P06):** an in-repo separation mask (centre × harmonic × burstiness) with a
  licence-verified provider registry that refuses Demucs' research-only weights, artifact detection
  (leakage, spectral holes, pumping), a timing planner (fit ladder with a translation character budget, bounded
  WSOLA stretch, silence insertion, crosstalk preservation, overlap prevention, 60 s drift anchors), ducking,
  conservative noise reduction, BS.1770-4 loudness and 4x true-peak measurement, a lookahead limiter, four
  mastering profiles, and WAV/FLAC/M4A exports. Measured: 20 s and 240 s fixtures pass all six gates
  (−14.03 / −23.00 LUFS, −1.00 dBTP, 0 clipped samples, 0 ms drift, 9 preserved crosstalks) and a hostile case
  fails the drift gate at 270 ms — see `docs/PHASE_06_AUDIO_REPORT.md`.
* **Delivered (video half of P06, reported as "Phase 07 — video rendering and export"):** a render engine that
  stream-copies the picture when nothing changes and encodes only when it must (scale, frame rate, burned-in
  captions, incompatible codec), covering 16:9, 9:16 and 1:1 at 720p/1080p/4K; SRT, VTT, ASS and TXT sidecars
  (bilingual, RTL-isolated, Devanagari and Japanese aware) plus burned-in captions with selectable font, colour
  and position; multi-track MP4 with ISO 639-2/B language tags; WAV and MP3 exports; batch over languages;
  cancellation and retry; and eight verification gates whose results gate project completion in the API
  (`0011_render_exports.sql`, `POST /api/workspace/exports`, `POST /api/workspace/project-complete`). Measured
  on nine real renders: 7/8 gates pass per case, `subtitle_validity`/`streams_present`/`burned_in_visible` each
  caught a real defect before passing — see `docs/PHASE_07_RENDER_REPORT.md`.
* **Delivered (P08, reported as "Phase 08 — durable pipeline orchestration"):** the twelve-stage pipeline
  (`upload → validate → extract → asr → diarize → translate → synthesize → align → mix → render → verify →
  export`) on a PostgreSQL queue with leases, heartbeats, per-stage checkpoints, exponential backoff,
  cancellation, pause/resume, dead letters, idempotent job creation and charging, CPU/GPU pools with capability
  matching, provider rate limits, measured CPU/RSS/IO per stage, temp-file and artefact lifecycle sweeps — and
  8/8 reliability scenarios on a real server (crash at exit 77 resumed with six stages skipped). See
  `docs/PHASE_08_PIPELINE_REPORT.md`.
* **Delivered (Phase 09 — professional studio):** timeline segment editing with autosave, undo/redo through
  the same endpoints and server-side version history (`translation_edits`), original/dubbed audio as
  separate labelled tracks, Web-Audio-decoded waveforms, upload validation before any byte moves, measured
  completion estimates that return `null` without samples, and a settings surface (account, team and
  permissions, usage, billing, activity, help) on live endpoints — with nine Playwright tests green in CI
  against the real API handlers. See `docs/PHASE_09_STUDIO_REPORT.md`.
* **Delivered (Phase 10 — billing, entitlements and usage metering, sandbox only):** a provider-hosted checkout
  with no card data in the app, HMAC-verified webhooks with replay detection (`payment_events`), four
  configurable plans and two credit packs read from the database, monthly allowances, atomic reservations at
  job creation, settlement on measured minutes, release on failure, duplicate-deduction guards in SQL,
  subscription upgrade/downgrade/cancel, invoice history, provider cost tracking, reconciliation and admin
  reports — with live payments doubly gated (`BILLING_MODE=live` **and** `BILLING_LIVE_OWNER_APPROVED=true`).
  See `docs/PHASE_10_BILLING_REPORT.md` and the generated `docs/phase10/EVIDENCE.md`.
* **Not delivered:** live payment activation (needs an authorized provider account), tax computation and
  refund-driven clawback, FFmpeg (and ffprobe) in the product image rather than the dev virtualenv, HTTP endpoints for
  the new job actions, an SSE stream, a `render` pipeline job in the API, multi-host autoscaling,
  length-aware lip-sync (audited and refused, never simulated), background preservation at
  broadcast quality, an HTTP surface for mastering, the dubbed-media preview in the UI, and therefore an
  end-to-end dubbed artefact through the product — exit criteria above are still unmet.

## P06 · Voices, consent & provenance — ⬜

* **Scope:** consent capture with evidence artefact + checksum + versioned consent text, revocation
  that disables the voice and purges artefacts, watermarked output (PerTh), voice library split
  preset vs cloned, licence metadata per voice (`CON-001`…`CON-005`, `VOI-001`…`VOI-003`).
* **Exit criteria:** cloning is impossible without a consent record (API test); revoking consent
  removes the voice from synthesis and from the library.

## P07 · Billing, entitlements & quotas — 🟡 sandbox delivered (live activation ⛔, needs an authorized provider account)

* **Scope:** Stripe Checkout + signature-verified, idempotent webhook; server-side price catalog;
  credit reservation at job start and settlement on completion (refund on failure); invoice/receipt
  links; dunning-safe states (`BIL-001`…`BIL-008`).
* **Exit criteria:** end-to-end test in Stripe test mode: session → webhook → ledger credit →
  dub → consumption; replaying the same webhook twice credits once; failed jobs refund.
* **Delivered in sandbox (Phase 10):** session → signed webhook → ledger grant → reservation at job creation →
  settlement/release, with replay and forged-signature tests, all against a local sandbox provider
  (`docs/PHASE_10_BILLING_REPORT.md`). Remaining for live: a provider account verified by its owner, live price
  ids, a live webhook secret, and the tax/refund decisions in §5 of that report.

## P08 · Frontend integration & truthful UX — ⬜

* **Scope:** replace simulated states with server-driven ones; stage timeline from `job_events`;
  real artefact downloads only when they exist; error taxonomy surfaced; remove remaining dead
  controls; keep the existing visual identity; fix the React data-loading patterns flagged by the
  lint ratchet (target: lint errors = 0).
* **Exit criteria:** a real job progresses through real stages in the UI; every number on screen
  traces to a database field or a measurement; lint baseline reduced to zero.

## P09 · Operational readiness — ⬜

* **Scope:** structured logs + traces + correlation ids, metrics and dashboards, alerting, rate
  limiting, backups/PITR, retention & deletion jobs, health endpoints, runbooks, cost caps and
  kill-switch (`OPS-001`…`OPS-007`, `SEC-007`, `SEC-010`, `SEC-012`).
* **Exit criteria:** a synthetic failure in each stage raises an alert; restore from backup
  rehearsed; per-month spend cap enforced in code.

## P10 · QA, security review & release verification — ⬜

* **Scope:** e2e suite on real media, load test at target concurrency, security review (authz
  matrix, injection, SSRF, storage ACL), accessibility pass, acceptance matrix fully `VERIFIED`,
  release checklist in `DEPLOYMENT.md`.
* **Exit criteria:** every mandatory requirement in the acceptance matrix is `VERIFIED` with
  evidence; no S1/S2 defect open; documented residual risks signed off.

---

## Cross-cutting decision gates

| ID | Decision | Blocks | Owner |
|---|---|---|---|
| D-1 | Compute topology for ASR/MT/TTS (self-hosted GPU worker / managed APIs / hybrid) | P05, P06 | product + infra |
| D-2 | Budget authorization + hard monthly cap for any metered provider | P05, P07 | owner |
| D-3 | Persistence & auth provider (Supabase + RLS, or own Postgres + auth) | P03 | engineering |
| D-4 | Voice-cloning scope for v1 (source-video clone / uploaded consented voice / presets only) | P05, P06 | product + legal |
| D-5 | Hosting for the worker (Cloud Run + GPU, Fly.io GPU, Runpod, on-prem) | P05, P09 | infra |
| D-6 | Separation model for background preservation (SCNet pending licence re-verification, or managed API) | P05 | legal + engineering |
