# Production-readiness follow-up — 2026-12-28

Baseline: main at `982472545cfc1d02146af6f3388a7429434564e6` (Phase 18, PR #18).
This is a targeted hardening change, not a commercial release approval.

## Fixed implementation gaps

- The studio's export tab now calls the project-scoped export API, presents stored verification
  state, and requests a short-lived private URL only for a recorded verified artifact. It offers
  actual video/audio preview when such an object is available; the original source is labelled
  separately. No file is presented if there is no recorded available render. The source is
  not silently presented as the dub.
- GET exports accepts either a project or a workspace selector (never both), checks membership,
  and excludes deleted/cross-workspace projects. Signed export URLs exclude unverified,
  deleted, and expired exports and are capped to remaining retention. The test harness
  exercises these constraints with PGlite and a test-only storage signer.
- STFT, inverse STFT and loudness block energy calculations batch working arrays without
  changing their numerical definitions. Noise reduction uses local eight-second estimates
  with overlapping crossfades on long signals, rather than an unbounded time-frequency matrix.
  Short signals use the original whole-clip operation. The ducking envelope includes partial
  frames, including recordings shorter than 10 ms. The production click check uses the
  actual delivery sample rate.
- Added a tablet Playwright project and an empty-export browser regression.
- No quality threshold, model dependency, paid provider, or live billing configuration changed.

## Measurement and evidence

On this host, a standalone Python process applied the same noise-reduction settings to a
deterministic two-minute mono 16 kHz noise signal (1,920,000 samples, amount 0.25). Peak RSS
reported by GNU time declined from 418,556 KiB to 89,520 KiB (78.6% lower).
Both returned the same sample count and a reported -0.38 dB energy change. This is an
isolated memory measurement, not an audio-quality certification or complete pipeline benchmark.
The long-recording noise estimate is intentionally local; it needs real-programme listening review.

Run focused checks:
```sh
npm test -- tests/render-export-api.test.ts tests/api-tenancy.test.ts
PYTHONPATH=worker python -m pytest worker/tests/test_production_audio_scaling.py worker/tests/test_audio_engine.py
npm run typecheck
npm run lint:gate
npm run build
```

## Release blockers that remain

1. The actual deployed worker entrypoint still dispatches full dubbing through the older
   `pipeline.py` implementation, not through the full checkpointed production orchestrator.
   That legacy runner writes local files and can complete a job without publishing verified
   exports. Wiring the production orchestrator, private source retrieval, checkpoint persistence,
   export upload and project completion together is a critical next engineering task.
2. Export signing now checks the stored status, not independent renderer provenance. The
   existing editor-facing registration route accepts verification evidence supplied by the
   caller. A worker-only, independently verified publication path is needed before treating
   stored metadata as trustworthy production proof. Real storage upload/download tests remain.
3. The original/dubbed timeline comparison, full browser journey, cross-language acceptance
   matrix and name/speaker/fast-slow/background quality failures are not resolved by this patch.
   Long media memory use in the whole pipeline remains unverified.
4. Deployment, provider models and licences, actual private cloud storage policy, restore and
   monitoring checks require infrastructure and real evidence. The Phase 18 matrix has only
   two executed cells, both failed; do not reinterpret these as a passing matrix.
5. Legal/consent review, licensed demo media and marketplace functionality remain outstanding.
   No credentials or live payment services were configured by this change.

The official ledger counts are unchanged pending fresh independent acceptance evidence.

## Private delivery integration follow-up

The previous blockers 1 and 2 now have implementation changes: the configured worker entrypoint
dispatches full dubbing through the production stage orchestrator; the browser sends source bytes
using a signed PUT and the new workspace job route requires a completed source upload and consent.
The worker downloads the scoped private object, checks byte count and an available declared digest,
probes the actual media and reserves measured minutes before calling the AI stages. It publishes
only allowed render artifacts after the independent verifier returns passing gates, reads back stored
bytes to verify their digest, and commits exports, subtitle cues, settlement and completion in one
database transaction. The API refuses caller-supplied verified status and signs only worker-linked
exports. Migration 0015 protects export rows and artifact storage from direct authenticated writes,
and prevents two active private dubbing jobs in the same project. Existing historical exports
without worker provenance are deliberately not eligible for verified signed delivery.

The signed PUT sends the whole file; interrupted byte-range resume is not implemented. The UI
chooses the first editable workspace; custom voice selection is not supported on this production
delivery route. Transcript/translation edit history and a complete redub workflow are not yet
connected to this job's outputs. A real hosted storage round-trip, concurrent workspace-wide quota
enforcement, stale-lease recovery across independent workers and paid billing acceptance still
need independent evidence. No live provider was enabled or charged. The migration must be applied
before deploying this code. The 25-case multilingual acceptance matrix has not been re-run.

Focused storage tests use local files (not cloud storage) and route tests use PGlite and test-only
storage signing. These are regression tests for the integration boundaries, not proof of real AI
translation quality, real cloud operations, or a commercial release.

Latest local checks (28 December 2026): 38 JavaScript test files / 454 tests passed using
`--maxWorkers=2 --testTimeout=30000 --hookTimeout=30000`; typecheck, lint gate, production build,
license inventory and 126 deployment configuration checks passed. The build warns about an 812 kB
minified entry chunk. The focused Python delivery, orchestrator and queue tests passed (43 tests
before the real-PostgreSQL case was added). The real-PostgreSQL transaction regression is included
but execution was blocked by this environment denying AF_UNIX socket creation; it is not counted
as passing. Earlier full worker tests had failures caused by missing local NMT/ASR libraries and
a mismatch between the FFmpeg normalization mode and an existing test expectation. No live billing
or hosted end-to-end provider acceptance was performed.
