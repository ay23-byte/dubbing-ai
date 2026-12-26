# IMPLEMENTATION LEDGER

Single source of truth for requirement status. Vocabulary (`AGENTS.md` §3):
`NOT_STARTED` · `IN_PROGRESS` · `IMPLEMENTED` · `VERIFIED` · `BLOCKED` · `FAILED`.
**`IMPLEMENTED` means code exists; `VERIFIED` means a test or executed check proves it.**

Last updated: 2026-12-26 (Phase 04: translation engine with six providers, quality report, attributed review, measured evaluation; 246 web/API tests + 315 worker tests green locally).

## Summary

| Domain | Total | VERIFIED | IMPLEMENTED | IN_PROGRESS | NOT_STARTED | BLOCKED | FAILED |
|---|---|---|---|---|---|---|---|
| FND (foundation) | 9 | 7 | 2 | 0 | 0 | 0 | 0 |
| SEC (security) | 12 | 11 | 0 | 0 | 1 | 0 | 0 |
| DAT (data) | 9 | 5 | 3 | 0 | 0 | 1 | 0 |
| DUB (pipeline) | 16 | 4 | 6 | 1 | 2 | 3 | 0 |
| ASR (speech recognition) | 12 | 9 | 2 | 0 | 0 | 1 | 0 |
| MT (translation) | 10 | 8 | 1 | 0 | 0 | 1 | 0 |
| CON (consent) | 5 | 0 | 0 | 0 | 5 | 0 | 0 |
| VOI (voices) | 3 | 0 | 0 | 0 | 3 | 0 | 0 |
| BIL (billing) | 8 | 1 | 1 | 0 | 5 | 1 | 0 |
| UI (product UX) | 10 | 4 | 0 | 0 | 6 | 0 | 0 |
| OPS (operations) | 7 | 1 | 2 | 0 | 4 | 0 | 0 |
| TST (testing) | 8 | 5 | 0 | 0 | 3 | 0 | 0 |
| DOC (documentation) | 10 | 0 | 10 | 0 | 0 | 0 | 0 |
| **Total** | 119 | 55 | 27 | 1 | 29 | 7 | 0 |

---

## FND — Foundation & engineering guardrails (Phase 01)

| ID | Requirement | Phase | Status | Evidence / note |
|---|---|---|---|---|
| FND-001 | CI runs typecheck, tests and production build on every push/PR and fails the PR on regression | P01 | `VERIFIED` | `.github/workflows/ci.yml`. Executed: push run [51955001883](https://github.com/ay23-byte/dubbing-ai/actions/runs/51955001883) and PR run [51955002415](https://github.com/ay23-byte/dubbing-ai/actions/runs/51955002415) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build). |
| FND-002 | Automated test harness exists, is deterministic, and runs in CI | P01 | `VERIFIED` | Vitest (`npm test`): 4 files, 24 tests, executed locally and in CI (runs above). |
| FND-003 | Dependencies pinned via committed lockfile; reproducible installs | P01 | `VERIFIED` | `package-lock.json` committed; `vercel.json` now installs with `npm ci --ignore-scripts`. Verified locally with a clean `rm -rf node_modules && npm ci --ignore-scripts && npm run build`. Regression guard: `tests/deploy-config.test.ts`. Executed in CI (install step uses `npm ci`): push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| FND-004 | Runtime config validated at boot (typed env schema, fail fast, no secrets in client bundle) | P02 | `VERIFIED` | `server/config.js` validates env at boot: required `ALLOWED_ORIGINS` (no `*`), secret-shaped `VITE_*`/`NEXT_PUBLIC_*` names rejected (D-20), spend cap defaults to 0. Invalid config → `500 CONFIG_INVALID` with the problems listed (`tests/config.test.ts`, 11 tests). Executed in CI: push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| FND-005 | Tracking documentation suite exists and is accurate | P01 | `IMPLEMENTED` | `AGENTS.md`, `docs/ARCHITECTURE.md`, `MASTER_ROADMAP.md`, `IMPLEMENTATION_LEDGER.md` (this), `ACCEPTANCE_MATRIX.md`, `SECURITY.md`, `DEPLOYMENT.md`, `AUDIT_PHASE_01.md`. |
| FND-006 | Lint is enforced and cannot regress | P01 | `VERIFIED` | `scripts/lint-gate.mjs`: budget lowered **8/1 → 0/0**; `npm run lint:gate` reports `clean: 0 errors, 0 warnings`. Ratchet still fails on any new finding. Executed in CI: push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| FND-008 | A dedicated media worker exists as its own deployable, with a validated config and its own tests | P01 | `VERIFIED` | `worker/` as its own deployable: config, logging, readiness, FFmpeg wrapper, Postgres queue, pipeline, adapters, health server, migration runner. 79 pytest tests + ruff clean locally and in CI; CI starts the process and asserts `/health` 200 with `/ready` 503 naming four checks. Provider adapters stay deliberately absent (rules R7/R8). CI runs [51958259260](https://github.com/ay23-byte/dubbing-ai/actions/runs/51958259260) (push) and [51958265312](https://github.com/ay23-byte/dubbing-ai/actions/runs/51958265312) (PR) at `08217ea` — all three jobs `success`: web/API gates, worker lint+tests+**startup probe**, container validation. |
| FND-009 | Dependency licence inventory is generated from the installed tree and gated in CI | P01 | `VERIFIED` | `scripts/license-inventory.mjs` → `docs/DEPENDENCY_LICENSES.md` (221 npm + 23 Python packages). `--check` fails on AGPL/GPL/SSPL/BUSL/CC-BY-NC/unlicensed or an unrecorded Python dependency; runs in CI and in `tests/deploy-config.test.ts`. CI runs [51958259260](https://github.com/ay23-byte/dubbing-ai/actions/runs/51958259260) (push) and [51958265312](https://github.com/ay23-byte/dubbing-ai/actions/runs/51958265312) (PR) at `08217ea` — all three jobs `success`: web/API gates, worker lint+tests+**startup probe**, container validation. |
| FND-007 | Local development datastore so the API runs and is testable without production credentials | P03 | `IMPLEMENTED` | `docker-compose.yml` provides Postgres 16, a one-shot `migrate` service, the API, the worker and the web dev server; `DATABASE_URL` is the only switch. Verified structurally by `scripts/validate-containers.mjs` (37 checks) — **not** executed here (no Docker daemon in this environment). |

## SEC — Security & authorization

| ID | Requirement | Phase | Status | Evidence / note |
|---|---|---|---|---|
| SEC-001 | No wildcard CORS; explicit origin allow-list; credentials handling defined | P02 | `VERIFIED` | `applyCors` reflects only configured origins and rejects requests from others; boot fails if `ALLOWED_ORIGINS` is missing or `*` (D-08). Tests: `tests/security/http-contract.test.ts`. Executed in CI: push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| SEC-002 | Every endpoint authenticates a verified session token; anonymous access denied | P02 | `VERIFIED` | `server/auth.js` verifies the Supabase access token; every private route answers `401 UNAUTHORIZED` anonymously. 5 protected routes × anonymous/valid/invalid-token cases in `tests/security/authz.test.ts` (38 tests). Executed in CI: push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| SEC-003 | Every record access is authorized against the caller's identity (no IDOR) | P02 | `VERIFIED` | Ownership predicates in `server/repository.js`; cross-tenant read/write/delete/subtitle cases all return `404`. `tests/security/authz.test.ts`, `tests/repository-ownership.test.ts`. Executed in CI: push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| SEC-004 | Service-role credentials confined to worker/webhook code paths, never on user-initiated queries | P02 | `VERIFIED` | Admin client is created lazily in `server/deps.js` only; no handler receives it and no per-request instantiation exists (D-08). Executed in CI: push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| SEC-005 | The application never handles raw card data; payments only via provider-hosted checkout | P02 | `VERIFIED` | No card fields anywhere (`SIM-006` rule is zero-tolerance). Checkout redirects to a provider-hosted session; `503`/`501` otherwise. `tests/security/authz.test.ts`. Executed in CI: push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| SEC-006 | All request bodies schema-validated (Zod) with size/shape/count caps | P02 | `VERIFIED` | Zod schemas + `assertOnlyKeys`; unknown/server-owned fields → `422 UNPROCESSABLE`; body capped at 256 KB (`server/http.js`). Executed in CI: push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| SEC-007 | Rate limiting and per-user quotas on every public endpoint | P09 | `VERIFIED` | `spec.rateLimit` on every tenancy route is enforced by `app.consume_rate_limit` (atomic fixed window in Postgres) and answers `429 RATE_LIMITED` with `X-RateLimit-Limit/Remaining/Reset`. Tests: `tests/api-tenancy.test.ts` §sessions (2 allowed → 3rd `429`), `tests/db/schema.test.ts` §rate-limit. Per-user concurrency caps remain Phase 09 (OPS-005). |
| SEC-008 | Private storage buckets, signed URLs, per-user path isolation, no client-chosen keys | P04 | `VERIFIED` | Private buckets `media` + `artefacts` (`public=false`) and object policies in `db/migrations/0006_storage_private.sql`: key `<workspace_id>/…` → membership/role via SECURITY DEFINER helpers, no `anon` grant or policy. Signed URLs are issued per request with a 30–900 s TTL (`server/storage.js`). Executed evidence: `tests/db/tenant-isolation.test.ts` (anon → `permission denied`, cross-tenant keys invisible, foreign prefix insert rejected), `tests/api-tenancy.test.ts` §private media (404 for a foreign asset, 422 for an over-long TTL), `tests/storage.test.ts`. Live Storage API not called (no project in this environment) — see `docs/PHASE_02_REPORT.md` §7. |
| SEC-009 | Secret hygiene: no `VITE_*`/`NEXT_PUBLIC_*` secrets, secret scanning in CI, least-privilege keys | P02 | `VERIFIED` | Config rejects secret-shaped client-prefixed vars at boot (D-20); `.env.example` documents the split. Executed in CI: push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| SEC-010 | Security headers (CSP, HSTS, X-Content-Type-Options, Referrer-Policy, frame-ancestors) | P09 | `VERIFIED` | `applyBaseHeaders` sets CSP (`default-src 'none'; frame-ancestors 'none'`), HSTS, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`, `Cross-Origin-Resource-Policy` on every API response. Tests: `tests/security/http-contract.test.ts` §security headers, plus the CORS allow-list case in `tests/api-tenancy.test.ts`. |
| SEC-011 | Remote-URL ingestion guarded against SSRF (scheme/host allow-list, no private ranges, size caps) | P04 | `NOT_STARTED` | Defect D-10 adjacent. |
| SEC-012 | Audit log of privileged actions (voice creation, credit grants, deletions) | P09 | `VERIFIED` | Append-only `audit_logs` (update/delete raise `42501`) written by `app.write_audit` from every operation function and handler (workspace created/renamed, member removed/role changed, invite created/revoked/accepted, project created/deleted, media registered, account deletion, denied invite acceptance). Read via `GET /api/workspace/audit-logs` for admin+. Executed: `tests/db/schema.test.ts` (immutability), `tests/db/tenant-isolation.test.ts` (log stays in its workspace), `tests/api-tenancy.test.ts` §role matrix (admin sees, viewer 403, foreign tenant 404). |

## DAT — Data, persistence & tenancy

| ID | Requirement | Phase | Status | Evidence / note |
|---|---|---|---|---|
| DAT-001 | Versioned schema migrations reproduce the database from zero | P03 | `VERIFIED` | Seven versioned migrations in `db/migrations/` applied by `scripts/db-migrate.mjs` (transaction per file, sha256 recorded in `schema_migrations`, drift = exit 2). Executed: `npm run db:migrate` on an empty engine → 7 applied, `schema_health {core_tables:22, rls_policies:48, rls_tables:25, private_buckets:2}`; asserted by `tests/db/schema.test.ts` and run as a CI step before the tests. The worker keeps its own checksum-guarded runner over the same directory (`worker/dubverse_worker/migrate.py`, 79 pytest). |
| DAT-002 | Row-level security policies per table with tests proving cross-tenant denial | P03 | `VERIFIED` | RLS enabled on all 21 tenant tables with 48 policies (`0001`, `0002`, `0004`, `0006`), SECURITY DEFINER helpers, `anon` denied. Executed as real roles: `tests/db/tenant-isolation.test.ts` (17 tests — cross-tenant selects return nothing even with explicit ids, viewer cannot insert, editor can, anon `permission denied`) and `tests/api-tenancy.test.ts` (27 tests through the API). No `disable row level security` anywhere in the repository. |
| DAT-003 | Credits are an append-only ledger; balance is derived, never set by a client | P03 | `VERIFIED` | `credit_ledger` is append-only by trigger (`42501` on update/delete) with `service_role`/`app_service` privileges revoked; balance is `app.workspace_credit_balance(uuid)` = `sum(delta_minutes)`; workspace creation writes an explicit `signup_grant`. Tests: `tests/db/schema.test.ts` §append-only (update and delete both refused, balance = 15). |
| DAT-004 | Job state machine enforced server-side; `job_events` append-only; clients read-only | P03 | `VERIFIED` | Queue schema split into `0003_dubbing_jobs.sql`: `dubbing_jobs` (status machine, lease, attempts, correlation id), `job_attempts` (one row per attempt), `job_events` (append-only timeline); RLS enabled with **no** policies so client roles cannot read or write the queue (`tests/db/tenant-isolation.test.ts` §engine tables). State transitions and the claim query were already covered by the worker suite (79 pytest); `worker/tests/test_migrate.py` updated for the new file layout. |
| DAT-005 | Subtitle records use integer milliseconds, are ordered, non-overlapping, validated on write | P03 | `VERIFIED` | `transcript_segments`, `translation_segments`, `audio_segments` and `subtitles` store integer milliseconds with named `…_timing` checks (`end_ms > start_ms`), ordering indexes and uniqueness per `(project, sequence[, language])`; `audio_segments.duration_ms` is a generated column. Test: `tests/db/schema.test.ts` §timing (backwards segment rejected by `transcript_segments_timing`). |
| DAT-006 | Retention, deletion and export (GDPR-style) for media and consent artefacts | P09 | `IMPLEMENTED` | Deletion workflow in `app.request_account_deletion`: profile → `deletion_requested` (sessions then fail with 403), foreign memberships revoked, owned workspaces soft-deleted, media flagged, audit row with counts; exposed as `DELETE /api/account` returning `retention_days: 30`. Executed: `tests/db/schema.test.ts` §account deletion, `tests/api-tenancy.test.ts` §account deletion. **Gap:** the retention/purge job that removes storage objects and hard-deletes rows is not written yet. |
| DAT-007 | Development/test datastore reproducible without production credentials | P03 | `IMPLEMENTED` | Same as FND-007: a throwaway local Postgres with the queue schema, no production credentials. Execution requires a Docker daemon (absent here). |
| DAT-008 | Media objects carry sha256, bytes, duration, codec and owner metadata | P04 | `IMPLEMENTED` | `media_assets` carries `sha256` (format-checked), `bytes`, `duration_seconds`, `codec`, `mime_type`, bucket/object key and `created_by`; `exports` carries `bytes` and `expires_at`. Constraints and key-namespacing tests exist (`tests/db/schema.test.ts`). **Gap:** nothing populates `sha256`/`codec` yet — that happens in the Phase 04/05 ingest pipeline. |
| DAT-009 | Remote media / provider credential coupling | — | `BLOCKED` | Depends on decision D-1. |

## DUB — Dubbing pipeline (the product)

| ID | Requirement | Phase | Status | Evidence / note |
|---|---|---|---|---|
| DUB-001 | Ingest validates container/codec/duration/resolution/bitrate via ffprobe; duration never trusted from the client | P03 | `VERIFIED` | `worker/dubverse_worker/media/` — magic-number signatures, ffprobe CLI backend (production) with PyAV/libav* fallback (this environment), duration/size/audio-stream policy. Tests: `worker/tests/test_media_ingest.py` (19). CLI backend not executable here (no ffmpeg binary); PyAV path executed on real files. |
| DUB-002 | Audio extracted to 16 kHz mono PCM (ASR) and 48 kHz stereo (mixing) | P03 | `IMPLEMENTED` | 16 kHz mono extraction verified end to end (`extract_audio`, loudnorm on the CLI path, measured RMS/peak gain on the PyAV path). 48 kHz stereo mixing for the dub is still outstanding (needs TTS/mux). |
| DUB-003 | Real ASR with word-level timestamps (Whisper large-v3-turbo via faster-whisper) | P03 | `IMPLEMENTED` | Real recognition runs: `pocketsphinx` (executed here, measured WER in `docs/PHASE_03_ASR_EVALUATION.md`), `faster_whisper` and `hosted_whisper` adapters implemented and fail closed. Whisper weights are unreachable in this sandbox (huggingface.co blocked) → the Whisper path is code-complete but unmeasured here. |
| DUB-004 | Sentence/clause segmentation aligned to word timestamps | P03 | `VERIFIED` | `worker/dubverse_worker/asr/segmenter.py` + tests: pause, punctuation, character and duration bounds; CJK segments join without spaces. |
| DUB-005 | Context-aware MT with glossary (MADLAD-400 3B; NLLB forbidden — CC-BY-NC) | P04 | `IMPLEMENTED` | `worker/dubverse_worker/mt/` — batching with neighbour context, glossary masking/enforcement, one retry pass, timeline invariants, six providers with MADLAD-400 as the local path; NLLB and XTTS are refused by name. 135 MT engine tests + 18 translation API tests. No vendor translation was executed here (no keys, no network) and no local checkpoint is present, so output quality on real pairs is unmeasured — `docs/PHASE_04_MT_EVALUATION.md` §3. |
| DUB-006 | TTS with target-speaker characteristics and length-aware fitting inside segment slots | P05 | `BLOCKED` | Chatterbox Multilingual V3 (MIT) candidate; needs consent for cloning (CON-*). |
| DUB-007 | Voice cloning from consent-verified reference audio only | P06 | `BLOCKED` | Depends on CON-001 and D-4. |
| DUB-008 | Background/music preserved under the dub (separation or licensed alternative) | P05 | `BLOCKED` | Demucs **weights are not MIT** → forbidden. Needs D-6. |
| DUB-009 | Loudness normalised to −16 LUFS (EBU R128) two-pass; true-peak limited | P03 | `IMPLEMENTED` | Source extraction applies `loudnorm` on the ffmpeg path and a measured RMS/peak gain on the PyAV path (levels asserted in tests). Two-pass EBU R128 on the *dub* still requires ffmpeg + TTS. |
| DUB-010 | Video muxed with dubbed audio (`-c:v copy`) + soft subtitles; output verified by ffprobe | P05 | `NOT_STARTED` | Defect D-03. |
| DUB-011 | SRT/WebVTT generated from real speech timings, never from an even split | P03 | `IMPLEMENTED` | Formatting was already tested; the timing source is now measured transcript timings (`transcript_segments.start_ms/end_ms`), not a split. Export path still reads translated cues, which need MT. |
| DUB-012 | Provider adapter interface with declared licence/consent/cost metadata; fail closed when unconfigured | P03 | `VERIFIED` | `asr/registry.py` + `asr/adapters` protocols; unknown provider, missing model, missing key and missing spend cap each raise `PROVIDER_NOT_CONFIGURED` before any audio is read (tests). |
| DUB-013 | Durable queue + worker with leases, retries, backoff and cancellation | P03 | `VERIFIED` | Queue now targets the shipped `dubbing_jobs` table (the previous `jobs` name was unreachable), claims with `FOR UPDATE SKIP LOCKED`, releases a job without consuming a retry when a deployment cannot run the stage. Tests: `worker/tests/test_queue.py`, `test_worker.py`. |
| DUB-014 | Idempotent stage execution (safe re-run, no duplicate artefacts/charges) | P05 | `NOT_STARTED` | |
| DUB-015 | Quality metrics are measured (ASR confidence, length deviation, LUFS, mux check), never invented | P03 | `IMPLEMENTED` | Real-time factor, WER/CER, word counts, silent ratio and timestamp invariants are measured by `asr/evaluate.py` and persisted per run. Length deviation and mux check still depend on TTS/mux. |
| DUB-016 | Model registry with verified licences, pinned revisions and hardware requirements | P05 | `IN_PROGRESS` | The **translation** half is now real: `mt/capabilities.py` records licence, prices with a `verified_on` date, request limits and hardware notes per model, and is exported to the API (`server/translation-capabilities.json`, drift-tested). TTS/separation/mux models are still only listed in `ARCHITECTURE.md` §2.3. |
| ASR-001 | Provider-independent ASR interface; the pipeline never sees a vendor wire format | P03 | `VERIFIED` | `asr/types.py` (`AsrWord`/`AsrSegment`/`AsrResult`), `asr/adapter.py`; three engines behind one contract. |
| ASR-002 | No ASR output without a configured, runnable engine (fail closed) | P03 | `VERIFIED` | `asr/registry.py`, `transcribe_job.py` release path, `worker/tests/test_transcribe_job.py`; API returns 503 `FEATURE_NOT_CONFIGURED` when nothing is configured. |
| ASR-003 | Automatic language detection and manual override | P03 | `IMPLEMENTED` | Detection comes from the engine (faster-whisper `info.language`, hosted `verbose_json`); override is a request field. Only the English engine is executable here, so Hindi/Japanese/Spanish detection is unmeasured (`docs/PHASE_03_ASR_EVALUATION.md`). |
| ASR-004 | Silence, noise and music handled without inventing speech | P03 | `VERIFIED` | Energy VAD with adaptive noise floor; a silent file yields zero segments and no model call; white noise yields zero segments (measured). |
| ASR-005 | Long audio chunked at silence with timestamp reconciliation | P03 | `VERIFIED` | `asr/chunking.py`; forced multi-chunk run on a real recording keeps timestamps monotonic and duplicates no seam words (tests + evaluation artifact). |
| ASR-006 | Word-level timestamps persisted with each segment | P03 | `VERIFIED` | `transcript_segments.words` jsonb; the writer refuses rows whose words are not a JSON array (constraint) and the store test asserts JSON, not `repr`. |
| ASR-007 | Speaker diarization with a licensed model, labels only | P03 | `IMPLEMENTED` | Clustered MFCC diarizer (no external weights) measured on a two-speaker construction: purity 0.667; pyannote adapter gated and fails closed. No identity inference anywhere. |
| ASR-008 | Transcript segments persisted with provenance, replacing the old transcript | P03 | `VERIFIED` | Migration 0008 (`transcription_runs`, provenance columns), `worker/dubverse_worker/transcripts.py` (transactional replace), API tests. |
| ASR-009 | Transcript editing and regeneration through the API | P03 | `VERIFIED` | `PATCH /api/workspace/transcript` marks `source = 'edited'` + audit row; `POST /api/workspace/transcript/regenerate` queues a job. 21 API tests. |
| ASR-010 | WER/CER measured on authorised recordings in English, Hindi, Hinglish, Japanese, Spanish | P03 | `BLOCKED` | English measured (3 scored items). Hindi/Hinglish/Japanese/Spanish **not executable here**: no multilingual weights reachable (huggingface.co blocked), PocketSphinx is en-US only, hosted Whisper needs a key + authorised spend cap. Harness rows exist and run unchanged once an engine is configured. |
| ASR-011 | Resumable uploads with progress | P03 | `VERIFIED` | `upload_sessions` state machine, signed upload target, monotonic progress, resume token, size-verified completion that registers the asset. API tests. |
| ASR-012 | No hardcoded transcript can be returned in production | P03 | `VERIFIED` | No table, handler or component can create transcript text; `tests/simulation-debt.test.ts` guard + transcript API tests; `subtitles` POST remains 405. |


## MT — Machine translation (Phase 04)

| ID | Requirement | Phase | Status | Evidence / note |
|---|---|---|---|---|
| MT-001 | Language, tone and formality coverage is a registry, not a hand-written list, and refuses unknown ids | P04 | `VERIFIED` | `mt/capabilities.py` (6 providers, 13 languages, 5 tones, `native_formality`, request limits, `verified_on` dates) exported by `mt/export_capabilities.py`; the API's `server/validation-translations.js` reads the export, and `worker/tests/test_mt_evaluate.py::test_the_exported_capability_file_matches_the_live_registry` fails if they drift. Unknown model ⇒ `MT_MODEL_UNKNOWN` with the valid ids. |
| MT-002 | Six provider adapters behind one transport, with forbidden providers refused by name | P04 | `IMPLEMENTED` | `mt/providers/` gemini, openai, deepl, google_cloud, madlad, script_variant + `base.py` (host allow-list, HTTPS only, `Retry-After`, capped retries). 29 tests over fake transports assert request shape, refusal handling and error mapping. **No vendor call was executed here** (no keys, provider hosts unreachable), so live behaviour is unverified. |
| MT-003 | Context-aware batching that preserves ids and timings | P04 | `VERIFIED` | `mt/pipeline.py` + `worker/tests/test_mt_pipeline.py` (25): batch limits, neighbours as context (capped), oversized segment sent alone, ids preserved across batches, a changed/reordered/reduced id set raises `MT_TIMELINE_CHANGED` rather than shipping a misaligned dub. |
| MT-004 | Length-aware fitting: a budget from measured duration, with explicit advice | P04 | `VERIFIED` | `mt/length.py` (`assess`, `tighten_instruction`); budget scales with duration and target-language expansion; warnings `length_over` / `length_short` and a prompt instruction naming the exact segments and characters. |
| MT-005 | Glossary/terminology enforcement with do-not-translate masking | P04 | `VERIFIED` | `mt/glossary.py`: validation (a term needs a target or exemption; a do-not-translate term may not have one), `⟦n⟧` masking keeps brands out of the provider prompt, and post-hoc verification yields `glossary_missing` as an **error**. |
| MT-006 | Quality flags computed from the output, with errors separated from warnings | P04 | `VERIFIED` | `mt/qa.py`: 10 error flags (including `untranslated`, `instruction_echo`, `number_missing`, `script_mismatch`) and 8 warnings; a run with any error is `failed`. Names that cannot be transliterated are flagged `name_unverified` rather than assumed kept. |
| MT-007 | A review edit is attributed, keeps the machine's flags, and cannot launder a flag it did not fix | P04 | `VERIFIED` | `mt/editor.py` re-runs QA (`apply_edit`); `PATCH /api/workspace/translations` writes `translation_edits` (previous text, actor, flags after) + audit `translation.edited`, marks the row `edited`. `tests/translations-api.test.ts` asserts attribution and history. |
| MT-008 | Selective regeneration never overwrites a human edit unless it is named | P04 | `VERIFIED` | `mt/editor.py:plan_regeneration` + `POST /api/workspace/translations/regenerate` (requires `segment_ids` or `only_flagged`); tests in `test_mt_engine.py` and `tests/translations-api.test.ts`. |
| MT-009 | Translation quality measured on a golden corpus for every promised pair | P04 | `BLOCKED` | Harness `mt/evaluate.py`, corpus `worker/tests/fixtures/mt/golden-corpus.json` (5 items, 14 segments, hand-authored references with provenance), artifact `docs/phase04/mt-evaluation.json`, controls that prove the metric tells good from wrong. 1 of 5 pairs executed (`hi-Latn → hi`, chrF 0.6770 / TER 0.3611 / entity recall 1.0000); the four vendor pairs are `not_executable` — no keys, no network — and carry **no score key at all**, each with the exact rerun command. |
| MT-010 | A translation cannot be written by the client, and no run happens without a configured provider | P04 | `VERIFIED` | `POST /api/workspace/translations/request` only enqueues (202); with `providers.mt` unset it returns 503 and queues nothing; a project without a transcript is 422 `NO_TRANSCRIPT`. `tests/translations-api.test.ts` (18) runs against the real migrations and store; `tests/simulation-debt.test.ts` guards the UI. |

## CON — Consent & provenance for voice cloning

| ID | Requirement | Phase | Status | Evidence / note |
|---|---|---|---|---|
| CON-001 | Cloning requires an explicit, recorded consent artefact (speaker identity, consent text version, timestamp, checksum) | P06 | `NOT_STARTED` | Defect D-15. |
| CON-002 | Consent is revocable; revocation disables synthesis and purges derived artefacts | P06 | `NOT_STARTED` | |
| CON-003 | Generated audio is watermarked (PerTh via Chatterbox) and marked in metadata | P06 | `NOT_STARTED` | |
| CON-004 | Users attest ownership/authorization of uploaded source video and voices | P06 | `NOT_STARTED` | |
| CON-005 | Consent UX and record-keeping reviewed against applicable law (EU AI Act Art. 50 transparency, BIPA-style statutes) | P06 | `NOT_STARTED` | Legal review required, not an engineering claim. |

## VOI — Voice library

| ID | Requirement | Phase | Status |
|---|---|---|---|
| VOI-001 | Voices declare kind (preset/cloned), licence, language, watermark flag and owner | P06 | `NOT_STARTED` |
| VOI-002 | Public marketplace voices are consent-verified with revenue-share provenance | P06 | `NOT_STARTED` |
| VOI-003 | Voice previews are served from real TTS, not `speechSynthesis` (which cannot represent the product voice) | P06 | `NOT_STARTED` |

## BIL — Billing, entitlements, quotas

| ID | Requirement | Phase | Status | Evidence / note |
|---|---|---|---|---|
| BIL-001 | Checkout via provider-hosted session (Stripe Checkout); no card data in this app | P07 | `NOT_STARTED` | Defect D-05. |
| BIL-002 | Webhook signature verified, replay-safe (`webhook_events` unique), idempotent | P07 | `IMPLEMENTED` | `processed_webhooks` primary key `(provider, event_id)` makes payment events idempotent, with `payload_hash`, `processed_at` and `error`; service-role only (no policies). **Gap:** the Stripe webhook handler that writes it arrives with Phase 07. |
| BIL-003 | Credits granted only by server-side verified payment events; clients cannot mutate balances | P07 | `VERIFIED` | Credits are granted only by server-side paths: `app.create_workspace` (signup grant) and, later, verified payment events; `credit_ledger` is append-only and no client role has insert/update/delete on it (RLS + grants). Balance is read-only in the UI (`src/contexts/SessionContext.tsx`) and derived in SQL. Tests: `tests/db/schema.test.ts`, `tests/db/tenant-isolation.test.ts` §billing. |
| BIL-004 | Quota enforced at job creation (reserve) and settled on completion (consume/refund) | P07 | `NOT_STARTED` | Defect D-22. |
| BIL-005 | Failed/cancelled jobs refund reserved minutes automatically | P07 | `NOT_STARTED` | |
| BIL-006 | Price catalog is server-side and versioned; UI never computes chargeable amounts | P07 | `NOT_STARTED` | |
| BIL-007 | Receipts/invoices, tax handling and subscription lifecycle states | P07 | `NOT_STARTED` | |
| BIL-008 | Payment provider account + price authorization | P07 | `BLOCKED` | Requires explicit owner authorization (rule R7). |

## UI — Truthful product UX (visual identity preserved)

| ID | Requirement | Phase | Status | Evidence / note |
|---|---|---|---|---|
| UI-001 | No client-generated progress or completion; all job state comes from the server | P02 | `VERIFIED` | Studio and ProjectDetail render server-owned `status`/`stage`/`progress` and poll only while a job is non-terminal; no client timer or mutation path. Executed in CI: push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| UI-002 | Stage timeline rendered from real `job_events` with timestamps and failure reasons | P08 | `NOT_STARTED` | |
| UI-003 | Every displayed metric traces to a measurement or is removed | P02 | `VERIFIED` | Fabricated accuracy/sync/naturalness metrics deleted; capability state comes from `GET /api/system/status`. Executed in CI: push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| UI-004 | Real, licensed sample media ships with the app | P04 | `NOT_STARTED` | Defect D-11. |
| UI-005 | Complete error taxonomy surfaced (quota, provider down, invalid media, consent missing) | P08 | `NOT_STARTED` | |
| UI-006 | Dead controls removed (stability/emotion/clarity sliders) | P02 | `VERIFIED` | Stability/emotion/clarity sliders removed; voice changes write a real column. Executed in CI: push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| UI-007 | Auth flows (sign-in, session expiry, sign-out) integrated | P08 | `NOT_STARTED` | |
| UI-008 | Marketing claims are substantiated; no accuracy/royalty claims without evidence | P02 | `VERIFIED` | Landing/Voices/Footer copy rewritten: no dub/creator/review counts, no royalty promise, no sample-video demo; licence and consent limits stated. Executed in CI: push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| UI-009 | Accessibility: keyboard navigation, focus states, contrast, ARIA on custom players | P08 | `NOT_STARTED` | |
| UI-010 | Exports (video, audio, SRT, VTT) only offered when real artefacts exist | P08 | `NOT_STARTED` | Defect D-03. |

## OPS — Operations

| ID | Requirement | Phase | Status |
|---|---|---|---|
| OPS-001 | Deployment topology documented and automated (web, API, worker, storage, DB) | P09 | `IMPLEMENTED` | Topology, ports, start commands and failure modes in `docs/DEPLOYMENT.md` §2.1–2.3; images (`Dockerfile`, `Dockerfile.api`, `web.Dockerfile`, `worker/Dockerfile`) and the compose stack are validated in CI. Image builds are unverified (no daemon). 
| OPS-002 | Structured logs with correlation ids, traces across API→queue→worker | P09 | `IMPLEMENTED` | `server/log.js` and `worker/dubverse_worker/log.py` emit one JSON record per line with `requestId`/`correlationId`/`jobId` and redact secret-shaped fields. The API passes `correlationId` into the queued job (`X-Job-Id` returned); the worker logs it on claim/complete/fail. Tests: `tests/foundation.test.ts` (15), `worker/tests/test_log.py`, `worker/tests/test_worker.py`. End-to-end through a live queue is still unverified (no database here). 
| OPS-003 | Health/readiness endpoints for API and worker | P09 | `VERIFIED` | API `GET /api/health` (liveness, dependency-free) + `GET /api/ready` (blocking: database, queue, auth; informational: pipeline, billing); worker `/health`, `/ready`, `/version`. Executed locally (API 200/503, worker 200/503) and in CI, where the worker is started and both endpoints asserted. CI runs [51958259260](https://github.com/ay23-byte/dubbing-ai/actions/runs/51958259260) (push) and [51958265312](https://github.com/ay23-byte/dubbing-ai/actions/runs/51958265312) (PR) at `08217ea` — all three jobs `success`: web/API gates, worker lint+tests+**startup probe**, container validation. 
| OPS-004 | Backups + restore rehearsal (DB and media) | P09 | `NOT_STARTED` |
| OPS-005 | Hard cost caps per month and per user, with kill-switch | P09 | `NOT_STARTED` |
| OPS-006 | Incident runbooks (provider outage, queue backlog, bad model rollout) | P09 | `NOT_STARTED` |
| OPS-007 | Staging environment with synthetic media for release verification | P09 | `NOT_STARTED` |

## TST — Test strategy

| ID | Requirement | Phase | Status | Evidence |
|---|---|---|---|---|
| TST-001 | Unit tests for pure logic (serialisation, timing math, validation schemas) | P01 | `VERIFIED` | `tests/subtitles.test.ts` (12 tests), `tests/language-metadata.test.ts` (4 tests) — pass locally and in CI. Found and pinned two real defects (D-23, D-24). |
| TST-002 | API contract tests including authz matrix (401/403/404) | P02 | `VERIFIED` | Contract + authz matrix: `tests/security/http-contract.test.ts` (13), `tests/security/authz.test.ts` (38), and the Phase 02 suite `tests/api-tenancy.test.ts` (27: 401/403/404/409/422/429 across workspaces, members, invites, projects, media, audit, account). |
| TST-003 | End-to-end pipeline test using **test-only** fake adapters on a real fixture video | P05 | `NOT_STARTED` | Fake adapters must live in `tests/fakes/` (rule R2). |
| TST-004 | Golden media fixtures (committed, byte-stable, licensed) with checksum manifest | P04 | `NOT_STARTED` | |
| TST-005 | Load/performance test at target concurrency | P10 | `NOT_STARTED` | |
| TST-006 | Security tests (authz, IDOR, SSRF, upload abuse, webhook replay) | P02 | `VERIFIED` | Security tests: `tests/security/authz.test.ts` (IDOR on projects/subtitles/wallet), `tests/security/tokens.test.ts` (15 — expiry, forgery, alg confusion, audience/issuer, service-role token), `tests/db/tenant-isolation.test.ts` (17 — RLS as real roles, storage prefixes, anon denial), `tests/storage.test.ts` (5 — namespacing, TTL clamp, provider refusal). SSRF and webhook replay remain open with SEC-011/BIL-002. |
| TST-007 | Guard test proving production paths cannot contain simulated output | P02 | `VERIFIED` | Zero-tolerance guard: `tests/simulation-debt.test.ts` scans `src/`, `api/`, `server/` for 8 rules and fails on the first occurrence. Baseline fixture deleted (was 41 occurrences / 12 rules/files at the end of P01). Executed in CI: push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) and PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — both `success`, all 9 steps executed (install, typecheck, lint ratchet, tests, simulation guard, build, plus post steps). |
| TST-008 | CI workflow definitions are valid and actually execute the gates | P01 | `VERIFIED` | `tests/ci-workflow.test.ts` — regression for D-23 (a workflow that parsed as invalid YAML produced a zero-job run, i.e. no CI at all). |

## DOC — Documentation

| ID | Requirement | Phase | Status |
|---|---|---|---|
| DOC-001 | `AGENTS.md` contributor contract | P01 | `IMPLEMENTED` |
| DOC-002 | `README.md` describes the real product, setup and env vars (replaces Vite template) | P01 | `IMPLEMENTED` |
| DOC-003 | `docs/ARCHITECTURE.md` as-built + target + model registry | P01 | `IMPLEMENTED` |
| DOC-004 | `docs/MASTER_ROADMAP.md` phased plan with exit criteria | P01 | `IMPLEMENTED` |
| DOC-005 | `docs/IMPLEMENTATION_LEDGER.md` requirement registry | P01 | `IMPLEMENTED` |
| DOC-006 | `docs/ACCEPTANCE_MATRIX.md` requirement → verification method | P01 | `IMPLEMENTED` |
| DOC-007 | `docs/SECURITY.md` threat model, findings, policies | P01 | `IMPLEMENTED` |
| DOC-008 | `docs/DEPLOYMENT.md` environments, topology, budget caps, release checklist | P01 | `IMPLEMENTED` |
| DOC-009 | `docs/API_CONTRACT.md` — versioned API contract, error taxonomy and the worker's operational surface | P01 | `IMPLEMENTED` |
| DOC-010 | `docs/DEPENDENCY_LICENSES.md` — generated dependency licence inventory, linked from the model registry | P01 | `IMPLEMENTED` |
