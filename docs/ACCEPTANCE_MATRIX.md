# ACCEPTANCE MATRIX

For every requirement: the **pass condition** (objective, checkable) and the **verification method**.
A requirement is `VERIFIED` only when its method has been executed and the evidence is recorded here
or in the linked artefact. Statuses mirror `docs/IMPLEMENTATION_LEDGER.md`.

Evidence column shorthand: `UNIT` = `npm test` · `API` = API integration suite · `E2E` = pipeline
end-to-end on a real fixture · `MANUAL` = executed manual check with screenshot/log · `CI` = GitHub
Actions run URL · `CODE` = static inspection of the merged diff.

---

## Foundation

| ID | Pass condition | Method | Evidence | Status |
|---|---|---|---|---|
| FND-001 | A pull request with a broken typecheck/test/build cannot merge | CI blocking jobs | `.github/workflows/ci.yml` — runs [51960164208](https://github.com/ay23-byte/dubbing-ai/actions/runs/51960164208) | VERIFIED |
| FND-002 | `npm test` runs ≥ 1 test, deterministic, exits 0 offline | UNIT | local run, Phase 01 | VERIFIED |
| FND-003 | Install from lockfile produces identical tree; deploy uses `npm ci` | CI + CODE | lockfile + `npm ci` in CI and `vercel.json` | VERIFIED |
| FND-004 | Missing/mis-prefixed secret aborts boot with a clear message | UNIT | `tests/config.test.ts` (11) | VERIFIED |
| FND-005 | All seven tracking docs exist and cross-reference consistently | CODE | this suite | IMPLEMENTED |
| FND-006 | ESLint error count cannot exceed the committed baseline; baseline must reach 0 | CI (ratchet script) | `scripts/lint-gate.mjs` → 0/0 | VERIFIED |
| FND-007 | API starts and tests run locally with no production credentials | API | API starts with `npm run dev:api`; `/api/health` 200, `/api/ready` 503 naming missing config | VERIFIED |

## Security

| ID | Pass condition | Method | Status |
|---|---|---|---|
| SEC-001 | No handler emits `Access-Control-Allow-Origin: *`; unknown origin rejected | API + CODE | VERIFIED |
| SEC-002 | 100 % of non-public routes return 401 without a valid token | API matrix | VERIFIED |
| SEC-003 | Non-owner access to every resource returns 403/404 and mutates nothing | API matrix | VERIFIED |
| SEC-004 | User paths never use the service role; privileged paths are enumerated and covered by tests | CODE + API | VERIFIED |
| SEC-005 | No card PAN/CVC field exists in any client or server file | CODE (grep) + review | VERIFIED |
| SEC-006 | Invalid/oversized/extra-field payloads rejected with 400 before any DB/provider call | API fuzz | VERIFIED |
| SEC-007 | Each public endpoint enforces a documented rate limit; exceeded → 429 | API | VERIFIED |
| SEC-008 | Object reads require a signature that expires; cross-user object read denied | API | VERIFIED |
| SEC-009 | Bundle scan proves no service key/secret is present; secret scan clean in CI | CI + CODE | VERIFIED |
| SEC-010 | Response headers include CSP, HSTS, nosniff, Referrer-Policy, frame-ancestors | API | VERIFIED |
| SEC-011 | SSRF payload set rejected; only allow-listed hosts fetched | API | NOT_STARTED |
| SEC-012 | Every credit grant/voice creation/deletion writes an audit row with actor | API | VERIFIED |

## Data

| ID | Pass condition | Method | Status |
|---|---|---|---|
| DAT-001 | From empty database, `migrate` yields a schema byte-identical to the checked-in snapshot | CI | VERIFIED |
| DAT-002 | Cross-tenant SELECT/UPDATE/DELETE denied by RLS for every table | API (raw client) | VERIFIED |
| DAT-003 | `credit_ledger` append-only (no UPDATE/DELETE grants); balance = SUM; double-spend impossible | API + SQL | VERIFIED |
| DAT-004 | Illegal state transitions rejected (DB constraint/trigger); client cannot advance a job | API | VERIFIED |
| DAT-005 | Subtitle write validation rejects overlap, negative duration, out-of-range sequence | UNIT + API | VERIFIED |
| DAT-006 | Deletion request purges DB rows + objects + derived artefacts within stated SLA | E2E manual | IMPLEMENTED |
| DAT-007 | Fresh clone → `npm run dev:api` → tests pass with local datastore | API | VERIFIED |
| DAT-008 | Every media row has sha256, bytes, duration, codec, owner; mismatch rejected | API | IMPLEMENTED |

## Dubbing pipeline (product core)

| ID | Pass condition | Method | Status |
|---|---|---|---|
| DUB-001 | Duration/codec come from ffprobe; a lying client cannot change duration; caps enforced | API + E2E | NOT_STARTED |
| DUB-002 | Extracted audio meets documented format (16 kHz mono for ASR, 48 kHz stereo for mix) | E2E (ffprobe) | BLOCKED |
| DUB-003 | Transcript text matches the fixture's real speech (WER below agreed threshold on the fixture) | E2E + MANUAL ASR check | BLOCKED |
| DUB-004 | Segment boundaries align to word timestamps; no segment crosses a sentence arbitrarily | E2E | BLOCKED |
| DUB-005 | Translation is in the target language and preserves numbers/entities (checked on fixture) | E2E + MANUAL | BLOCKED |
| DUB-006 | Every synthesised segment fits its slot within ±12 % after fitting; no overlap | E2E (audio analysis) | BLOCKED |
| DUB-007 | Cloning only with a consent record; output resembles the consented speaker (similarity floor) | E2E + MANUAL | BLOCKED |
| DUB-008 | Background music is audible under the dub (music preserved, original speech removed) | E2E + MANUAL listening | BLOCKED |
| DUB-009 | Output loudness −16 LUFS ±1, true peak ≤ −1 dBTP (measured) | E2E (`ffmpeg loudnorm` analyse) | NOT_STARTED |
| DUB-010 | Output MP4 has dubbed audio + soft subs; duration delta < 250 ms; video stream copied bit-exact | E2E (ffprobe+hash) | NOT_STARTED |
| DUB-011 | SRT/VTT timings match measured speech; no overlap; parseable by standard players | UNIT + E2E | NOT_STARTED |
| DUB-012 | Unconfigured provider → job fails with `PROVIDER_NOT_CONFIGURED`; no fallback output | UNIT + API | IMPLEMENTED |
| DUB-013 | Worker crash mid-job → job retried and completes once; no duplicate artefacts | E2E chaos | BLOCKED |
| DUB-014 | Re-running a stage is idempotent (same output hash, single charge) | E2E | NOT_STARTED |
| DUB-015 | Displayed metrics equal stored measurements (asserted field-by-field) | API + UNIT | NOT_STARTED |
| DUB-016 | Registry entry for every model used in production, with licence + pin + hardware | CODE | IN_PROGRESS |

## Consent / voices / billing

| ID | Pass condition | Method | Status |
|---|---|---|---|
| CON-001 | Clone without consent row → 403, no artefact created | API | NOT_STARTED |
| CON-002 | Revoke → voice unusable in synthesis within one request; derived artefacts purged | API + E2E | NOT_STARTED |
| CON-003 | Every generated audio file is watermarked and metadata-marked synthetic | E2E | NOT_STARTED |
| CON-004 | Upload blocked until ownership attestation recorded with timestamp | API | NOT_STARTED |
| CON-005 | Documented consent text + retention reviewed and versioned | MANUAL (legal) | NOT_STARTED |
| VOI-001 | Voice records expose kind/licence/watermark/owner; synthesis refuses unknown licence | API | NOT_STARTED |
| VOI-002 | Public voices have consent + revenue-share provenance | MANUAL + API | NOT_STARTED |
| VOI-003 | Preview audio is real TTS output for that voice | E2E | NOT_STARTED |
| BIL-001 | No card fields anywhere; checkout happens on provider-hosted page | CODE + API | NOT_STARTED |
| BIL-002 | Replayed/tampered webhook → no double credit, 400 on bad signature | API | IMPLEMENTED |
| BIL-003 | Client-side balance mutation impossible; balance derived from ledger | API | VERIFIED |
| BIL-004 | Insufficient balance → job rejected before any provider call; reserve/settle recorded | API | NOT_STARTED |
| BIL-005 | Failed job returns reserved minutes automatically | API | NOT_STARTED |
| BIL-006 | Server returns authoritative prices; tampered client price ignored | API | NOT_STARTED |
| BIL-007 | Receipt/invoice link present on each purchase | MANUAL | NOT_STARTED |
| BIL-008 | Written authorization + cap recorded before enabling live keys | MANUAL (owner) | BLOCKED |

## UI / OPS / TST

| ID | Pass condition | Method | Status |
|---|---|---|---|
| UI-001 | No client code can change job status/progress; server-driven only | CODE + API | NOT_STARTED |
| UI-002 | Timeline shows real stage timestamps and failure reason | E2E manual | NOT_STARTED |
| UI-003 | Every on-screen number maps to a stored measurement (audit table) | CODE + review | NOT_STARTED |
| UI-004 | Sample media files exist and play in landing + create flow | MANUAL + CODE | NOT_STARTED |
| UI-005 | Each error class has a distinct, actionable message | MANUAL | NOT_STARTED |
| UI-006 | Dead controls removed | CODE | NOT_STARTED |
| UI-007 | Sign-in/session-expiry/sign-out flows work | E2E manual | IMPLEMENTED |
| UI-008 | No unsubstantiated accuracy/royalty claims remain | CODE (copy review) | NOT_STARTED |
| UI-009 | Keyboard-only walkthrough of studio + player succeeds; contrast AA | MANUAL | NOT_STARTED |
| UI-010 | Export buttons appear only with real artefacts; downloads contain dubbed media | E2E manual | NOT_STARTED |
| OPS-001 | Deploy topology automated and documented | MANUAL | NOT_STARTED |
| OPS-002 | One request traceable API→queue→worker by correlation id | MANUAL | NOT_STARTED |
| OPS-003 | Health endpoints report dependency status | API | NOT_STARTED |
| OPS-004 | Restore from backup rehearsed with RTO/RPO recorded | MANUAL | NOT_STARTED |
| OPS-005 | Spend cap blocks work at threshold; kill-switch stops queue | API + MANUAL | NOT_STARTED |
| OPS-006 | Runbooks exist for the three named incidents | CODE | NOT_STARTED |
| OPS-007 | Staging deployment executes the release checklist end-to-end | MANUAL | NOT_STARTED |
| TST-001 | Pure-logic suites pass | UNIT | VERIFIED (Phase 01) |
| TST-002 | API authz matrix passes | API | VERIFIED |
| TST-003 | E2E with test-only fakes produces a real muxed file | E2E | NOT_STARTED |
| TST-004 | Fixtures committed with checksum manifest and licence note | CODE | NOT_STARTED |
| TST-005 | Load test at target concurrency meets SLOs | MANUAL | NOT_STARTED |
| TST-006 | Security suites pass | API | VERIFIED |
| TST-007 | Guard test fails if canned data/fakes reappear in production paths | UNIT | VERIFIED |

## Phase 02 — authentication, workspaces, tenancy

| ID | Pass condition | Method | Evidence | Status |
|---|---|---|---|---|
| AUTH-01 | Two independent users can register, sign in and create projects | API (real SQL) | `tests/api-tenancy.test.ts` §registration/workspace/projects | VERIFIED |
| AUTH-02 | Expired, forged, wrong-audience or service-role tokens are rejected | UNIT + API | `tests/security/tokens.test.ts`, `tests/api-tenancy.test.ts` §sessions | VERIFIED |
| AUTH-03 | Registration, password sign-in, magic link, reset, password update and sign-out exist in the client | CODE + typecheck | `src/lib/auth.ts`, `src/components/SignInPanel.tsx` | IMPLEMENTED (no live provider here) |
| WS-01 | User A cannot read or write B's projects, media, subtitles, exports or audit log | API + RLS | `tests/api-tenancy.test.ts`, `tests/db/tenant-isolation.test.ts` | VERIFIED |
| WS-02 | Roles are enforced: viewer read-only, editor writes, admin administers, owner only may delete | API + RLS | same suites (§role matrix, §workspace administration) | VERIFIED |
| WS-03 | Invitations are hashed, single-use, expiring and address-matched | API + SQL | `tests/db/schema.test.ts`, `tests/api-tenancy.test.ts` §invitations | VERIFIED |
| WS-04 | Removing or re-roleing the owner is impossible; ownership transfer is explicit | SQL | `workspace_members_single_owner`, `app.change_member_role` | VERIFIED |
| DATA-01 | All 22 specified entities exist with constraints, FKs, indexes | SQL | `tests/db/schema.test.ts`, `docs/DATA_MODEL.md` | VERIFIED |
| DATA-02 | Fresh installation from zero succeeds and is CI-blocking | CI | `npm run db:migrate`, run [51960164208](https://github.com/ay23-byte/dubbing-ai/actions/runs/51960164208) | VERIFIED |
| DATA-03 | Deletion request removes access immediately and records what was flagged | API + SQL | `tests/api-tenancy.test.ts` §account deletion | VERIFIED |
| DATA-04 | Retention purge removes objects and hard-deletes rows after the window | E2E manual | — | NOT_STARTED |

## Phase 03 — media ingestion and speech recognition

| ID | Pass condition | Method | Evidence | Status |
|---|---|---|---|---|
| ING-01 | A file's container is derived from its bytes; a lying extension/MIME is rejected | UNIT | `worker/tests/test_media_ingest.py` (renamed ZIP, MIME mismatch, unknown brand, truncated WAVE) | VERIFIED |
| ING-02 | Duration, size and audio-stream presence are enforced before decoding | UNIT | `test_media_ingest.py` §limits (`MEDIA_TOO_LONG`, `MEDIA_TOO_LARGE`, `MEDIA_NO_AUDIO_STREAM`) | VERIFIED |
| ING-03 | The 60-minute ceiling cannot be configured away | UNIT | `MediaLimits` raises for 61 minutes; `from_config` clamps | VERIFIED |
| ING-04 | Extraction yields 16 kHz mono with measured levels | UNIT + E2E | `test_media_ingest.py` §extraction (`rms_dbfs`, `peak_dbfs`, silent ratio) | VERIFIED |
| ING-05 | Decoded length is cross-checked against the container's claim | UNIT | `ingest_media` duration tolerance (`MEDIA_DURATION_MISMATCH`) | VERIFIED |
| ING-06 | Media tooling runs sandboxed with bounded resources | CODE | `media/sandbox.py` (argv list, scrubbed env, rlimits, timeout) | IMPLEMENTED |
| ASR-01 | Recognition runs on an authorised recording and produces real text | E2E | `test_asr_engine.py`, evaluation artifact (WER 0.21–0.50) | VERIFIED |
| ASR-02 | Timestamps are monotonic and inside the source duration | E2E | `verify_timings` asserted for every evaluation item | VERIFIED |
| ASR-03 | Silence yields no segments and no model call | UNIT | `test_asr_engine.py`, `test_transcribe_job.py`, evaluation item `silence-3s` | VERIFIED |
| ASR-04 | Long audio is chunked at silence and seams are de-duplicated | UNIT + E2E | `test_asr_engine.py` §chunking; item `en-chunked-austen` | VERIFIED |
| ASR-05 | An engine that cannot decode a language refuses instead of guessing | UNIT | item `gate-hindi-request` → `ASR_LANGUAGE_UNSUPPORTED` | VERIFIED |
| ASR-06 | Unconfigured engines fail closed and leave the job queued | UNIT | `test_transcribe_job.py` release path; API 503 | VERIFIED |
| ASR-07 | Segments persist with provider, model, language, confidence and words | API + SQL | `tests/transcripts-uploads.test.ts`, `test_transcribe_job.py` | VERIFIED |
| ASR-08 | Human corrections are marked and audited, never merged silently | API | `PATCH /api/workspace/transcript`, `transcript_edits` | VERIFIED |
| ASR-09 | Uploads resume from the last accepted byte | API | `upload_sessions` monotonic progress + resume token tests | VERIFIED |
| ASR-10 | Hindi, Hinglish, Japanese and Spanish measured | E2E | English only; others blocked (no multilingual weights reachable) | BLOCKED |
| ASR-11 | Diarization separates two speakers without inferring identity | E2E | item `en-two-speakers`: 2 speakers, purity 0.667 | IMPLEMENTED |
| ASR-12 | No hardcoded transcript reachable in production | CODE + API | no creation path; `tests/simulation-debt.test.ts`; subtitles POST 405 | VERIFIED |

## Phase 12 — deployment and release readiness

Verification methods: **CODE** (the mechanism exists and is exercised by a unit/integration test),
**PLAN** (a structural assertion over deployment artefacts), **DRILL** (an end-to-end rehearsal of a recovery
procedure), **DOC** (a document a buyer or operator can follow), **OBS** (a metric or endpoint asserted by a
test). A `VERIFIED` row names the artefact; "it deploys" is never asserted without one.

| ID | Requirement | Method | Evidence | Status |
|---|---|---|---|---|
| INF-01 | No FFmpeg or model job runs inside a request handler | CODE | render path only reachable from the worker loop; `tests/qa/route-contracts.test.ts`; `docs/ARCHITECTURE.md` | VERIFIED |
| INF-02 | Production topology defined (API, workers, web, migrations) | PLAN | `deploy/production/docker-compose.production.yml`, `deploy/k8s/*`; `validate-deploy.mjs` | VERIFIED |
| INF-03 | Queue durable across a worker death | CODE | `worker/tests/test_queue.py` (lease expiry, reaper, redrive) | VERIFIED |
| INF-04 | Backups exist and a restore is rehearsed | DRILL | `tests/backup-restore.test.ts` (5 cases incl. tamper refusal) | VERIFIED |
| INF-05 | HTTPS is enforced with modern TLS and HSTS | PLAN | `deploy/nginx-tls.conf`, Ingress annotations; `validate-deploy.mjs` | VERIFIED |
| INF-06 | Deployment is automated, gated and reversible | PLAN | `.github/workflows/deploy.yml` (gate/build/migrate/deploy/smoke, rollback) | VERIFIED (structure) / BLOCKED (execution: no cluster) |
| INF-07 | Health and readiness are distinct and probed | CODE | `tests/api-server.test.ts`, worker `/ready` tests, compose/k8s probes | VERIFIED |
| INF-08 | Container images build | — | no Docker daemon in this environment | BLOCKED |
| INF-09 | A live deployment serves traffic | — | no cloud account, domain or cluster | BLOCKED |
| OBS-01 | Queue depth, latency, failures, workers, spend, storage exported | OBS | `worker/tests/test_observability.py` (9), `tests/admin-health.test.ts` (10) | VERIFIED |
| OBS-02 | A scrape that cannot read the database reports 503, not zero | OBS | `test_observability.py::test_metrics_route_reports_503_when_the_provider_cannot_read` | VERIFIED |
| OBS-03 | Dashboards and alerts agree on thresholds | OBS | `tests/frontend/ops-health.test.ts` + `validate-deploy.mjs` threshold assertions | VERIFIED |
| OBS-04 | Alerts reach a human | — | no Alertmanager receiver configured | BLOCKED |
| COM-01 | Product copy matches measured capability | CODE | `tests/qa/marketing-claims.test.ts` (8 cases) | VERIFIED |
| COM-02 | Languages described by verification status, not catalogue size | DOC | `docs/SUPPORTED_LANGUAGES.md` | VERIFIED |
| COM-03 | Price shown equals price enforced | CODE | `tests/billing-*.test.ts` (catalogue-driven UI) | VERIFIED |
| COM-04 | Unit economics verified against an invoice | — | no hosted provider account or invoice | BLOCKED |
| COM-05 | Full-account data export | `GET /api/account/export` returns the caller's whole account as one document, membership-scoped, capped with a manifest, audited and rate limited; Settings → Account → Download my data | `tests/account-export.test.ts` (11), `tests/frontend/account-export.test.ts` (6) | PASS |
| REL-01 | Every requirement has a status and an artefact | DOC | `docs/PHASE_12_RELEASE_REPORT.md` §2–§4 | VERIFIED |
| REL-02 | Release gate is enforceable in CI | CODE | `scripts/release-gate.mjs` (42 mandatory gates), run in `deploy.yml` and locally | VERIFIED |

## Phase 13 — AI engines, dependencies and runtime

The Phase 13 rule: a pass condition must be satisfied by a **run**, not by a build. Where a condition could not be
executed in every environment available here, the row says which environment it was executed in.

| ID | Pass condition | Method | Evidence | Status |
|---|---|---|---|---|
| ENG-001 | No dependency pin points at a version that does not exist | UNIT + API | `test_phase13_locks.py` cross-checks every pin against the PyPI index; `mojimoji` is `0.0.13` | VERIFIED |
| ENG-002 | The three production closures install together and `pip check` reports no broken requirement | CI | `phase13-inference.yml` job *Dependency locks resolve and import* | VERIFIED |
| ENG-003 | Every engine the image claims is importable from the pinned set | CI | same job: `kokoro_onnx`, `misaki.ja`, `phonemizer`, `faster_whisper`, `ctranslate2`, `av`, `onnxruntime`, `espeakng_loader` | VERIFIED |
| ENG-004 | Model files match recorded digests before use | UNIT + CLI | `models verify`; `test_phase13_locks.py` (tamper case: a modified checkpoint fails, cache TTL not stat key) | VERIFIED |
| ENG-005 | The voice model can be rebuilt from pinned artefacts, byte-identically | CLI | `tts.fetch_models --download` → `fbae9257…8a1478` (92,361,116 B), `4160ebbf…70d5` (28,213,318 B); two writes of the same tensors are byte-identical | VERIFIED |
| ENG-006 | Every advertised synthesis language produces audio, faster than the 1.6 RTF threshold | E2E | evidence run: 8/8 languages, RTF 0.823 – 1.007, peaks ≤ full scale, `docs/PHASE_13_REPORT.md` §3.2 | VERIFIED |
| ENG-007 | No delivered take clips | E2E | `tts_no_clipping` gate; hi/it limited by −0.56/−0.46 dB and reported | VERIFIED |
| ENG-008 | A real H.264/AAC MP4 passes the renderer's seven gates | E2E + CI | local: 498,317 B `73e8d3c9…`; container: run 52137836943, `render ok=True gates=True seconds=0.54`, MP4 uploaded as an artefact | VERIFIED |
| ENG-009 | ffmpeg **and ffprobe** are present in the image and versioned | CI | `binaries.txt` artefact from the CPU job; local run documents the PyAV fallback instead of hiding it | VERIFIED |
| ENG-010 | Recognition runs in the image and its language is auto-detected | CI (E2E) | run [52137836943](https://github.com/ay23-byte/dubbing-ai/actions/runs/52137836943): `en-US→en` WER 0.0588, `ja→ja` 0.0625, `hi→hi` 1.0000, `es→es` 0.0833, `fr→fr` 0.2500; not executable in this sandbox (no hub egress) | VERIFIED (CI) |
| ENG-011 | `/ready` reports model integrity and accelerator status | API + UNIT | `tests/test_runtime.py`, `test_phase13_capabilities.py`, container job asserts `ffmpeg/asr/models/accelerator` | VERIFIED |
| ENG-012 | GPU inference is never claimed without a device and a run | CODE + CI | `gpu_inference: "unverified"` in the matrix, `GPU_INFERENCE_VERIFIED=0`, GPU job records `cuda_devices_visible: 0` | VERIFIED (as an unverified claim) |
| ENG-013 | No mock, scripted or placeholder provider is reachable in production | UNIT | `test_phase13_no_mocks.py` (AST + behavioural) | VERIFIED |
| ENG-014 | FFmpeg's distribution obligation is documented and a compliant option exists | DOC | `docs/PHASE_13_REPORT.md` §8; `DEPENDENCY_LICENSES.md` marks ffmpeg `requires_review` | VERIFIED |
| ENG-015 | Resource behaviour is measured, not estimated | MANUAL | RSS 8.2 → 259.7 → 351.7 MB; warm-up 1.35 – 1.46 s; render 0.32 s, §9 | VERIFIED |
| ENG-016 | Existing API, frontend and schema keep working | UNIT + API | 422 Vitest, 701 worker tests, 13 migrations, `validate-deploy` 126/0, `validate-containers` 40 | VERIFIED |
| ENG-017 | Every fixed defect has a regression test | UNIT | six `test_phase13_*.py` modules (195 tests, 3 skipped by design — the engine-import guards) + `test_container_lock.py` (19) | VERIFIED |
| ENG-018 | The licence inventory covers every lock and every model | CI | `node scripts/license-inventory.mjs --check` — 242 npm + 67 Python packages + 8 models | VERIFIED |
| ENG-019 | Whisper checkpoint digests are pinned, or the manifest says `unpinned` | CLI | `--emit-pins` resolves revisions in the evidence job; the manifest is applied with `--apply-pins` and says `unpinned` until then | PARTIAL |
| ENG-020 | Release gate passes for the candidate | CI | `node scripts/release-gate.mjs` | VERIFIED |

## Phase 14 — real cross-language dubbing

The Phase 14 rule: a same-language synthesis test is not cross-language dubbing. Every row below is satisfied by a
run in which a recogniser, a translation engine and a voice engine all executed, or it says which environment ran it.

| ID | Pass condition | Method | Evidence | Status |
|---|---|---|---|---|
| MTX-01 | A translation engine executes locally with no vendor key and no network | UNIT + E2E | `mt/providers/local_nmt.py`; `test_phase14_nmt.py`; six directions converted and verified in `phase14-crosslingual.yml` | VERIFIED |
| MTX-02 | Weights are pinned, verified and mounted, never fetched at request time | CLI + CI | `mt/fetch_nmt.py` (`--convert`, `--check --require`), `PROVENANCE.json` per direction, `evidence/mt-check.txt` produced inside the image, tamper test in `test_phase14_nmt.py` | VERIFIED |
| MTX-03 | The serving image contains no torch | UNIT | `test_phase14_locks.py`: serving lock is ctranslate2 + sentencepiece; the conversion closure never enters the Dockerfile | VERIFIED |
| MTX-04 | Unsupported pairs, missing checkpoints, missing tokenizers and empty outputs are refused by code | UNIT | `MT_UNSUPPORTED_PAIR`, `MT_MODEL_MISSING`, `MT_TOKENIZER_MISSING`, `MT_MODEL_UNLOADABLE`, `MT_EMPTY_OUTPUT`, `MT_UNSUPPORTED_TONE`; `hi→es` is refused, not pivoted | VERIFIED |
| MTX-05 | Real transcription in every direction | E2E (CI) | per-direction WER/CER against the known script in `docs/evidence/phase14/<pair>.json` | VERIFIED (CI) |
| MTX-06 | Source language detected with an explicit confidence | UNIT | `mt/language_id.detect` returns code, confidence, method and evidence; decisive script mismatch; scored in `test_phase14_codeswitch.py` | VERIFIED |
| MTX-07 | Code-switched speech handled, with measured accuracy | UNIT | `mt/codeswitch.py`; labelled-sample recall 0.67 / precision 1.00, misses named in the report | PARTIAL (lexical detection cannot see English content words inside romanised Hindi) |
| MTX-08 | Context of neighbouring dialogue available to providers that take it | CODE | `plan_batches` context window; `TranslationAdapter.translate(..., context_segments=n)`; `nmt` declares 0 and refuses the override rather than ignoring it | IMPLEMENTED |
| MTX-09 | Names, numbers, dates and terminology preserved and measured | E2E | `metrics.translation.entities` and `metrics.preservation` per direction; dataset lines all carry an entity | VERIFIED |
| MTX-10 | Glossary applied and verified | E2E | `mt.glossary` mask/verify; `metrics.glossary.missing/unexpected` per direction | PARTIAL (verified and reported for `nmt`, which cannot copy a placeholder; enforced only for providers with an instruction channel) |
| MTX-11 | Translation fits the speaking interval, or says it does not | CODE + E2E | `mt.length` budget and tighten pass; `metrics.timeline` reports overruns and regenerate decisions | VERIFIED |
| MTX-12 | Styles are honoured or refused, never approximated | UNIT | capability `tones`; `nmt` refuses `formal` with `MT_UNSUPPORTED_TONE` | PARTIAL (no style-capable provider was exercised; no key, spend cap 1 USD) |
| MTX-13 | Punctuation and sentence segmentation restored correctly per language | UNIT | `asr/punctuate.py`; 21 tests including the no-word-changed split test | VERIFIED |
| MTX-14 | Speaker identity survives ASR → MT → TTS | E2E + UNIT | `audio/speakers.py` (2-means pitch, refuses to split one voice), per-speaker voices in `production.synthesize`, `metrics.speakers` per direction | VERIFIED (two speakers) |
| MTX-15 | The original timeline is preserved | E2E | `metrics.timeline` (placements, drift, regenerate) per direction | VERIFIED |
| MTX-16 | Translation quality is measured, not asserted | E2E | chrF, TER, BLEU, entity recall, output-language identification, glossary verification, engine flags | VERIFIED |
| MTX-17 | A human can edit a segment and the edit reaches the deliverables | UNIT + API | `mt.editor` + translation store + `POST /api/translations/:id/segments/:index`; synthesis/alignment/subtitles read the stored segments | VERIFIED |
| MTX-18 | Provider failures are recoverable without fabricating output | CODE + UNIT | `FallbackChain`, `RetryPolicy`, recorded `Attempt`s, one tighten pass, provider code on final failure | VERIFIED |
| MTX-19 | Seven directions actually run end to end | E2E (CI) | `phase14-crosslingual.yml` — en→hi, hi→en, en→hi-Latn, en→es, es→en, en→ja, ja→en, each uploading JSON + MP4 + two subtitle tracks | VERIFIED (CI) |
| MTX-20 | Only original / licensed media is used | DOC + E2E | `docs/phase14/dataset.json` — five sources rendered by this repository in Phase 05 (Kokoro-82M Apache-2.0), digests quoted | VERIFIED |
| MTX-21 | Independent bilingual review is reported honestly | DOC | `provenance.bilingual_review: NOT_PERFORMED` with the reason, in the dataset and every evidence file | VERIFIED (as an absent claim) |
| MTX-22 | No scripted transcript, no hand-written translate stage, no simulated translation | UNIT | `test_phase14_crosslingual.py`: source assert + provider-less run is `BLOCKED` with empty metrics | VERIFIED |
| MTX-23 | The full production path is what ran | E2E | `qa.crosslingual.run_pair` calls the `production.*` stages in order; no parallel implementation | VERIFIED |
| MTX-24 | Existing suites and the release gate still pass | CI | 820 worker tests, ruff, 422 Vitest, gate 42/42, deploy plan 126/0 | VERIFIED |

## Release gate

A release is acceptable only when **every** row above is `VERIFIED`, or when an explicitly approved
residual-risk entry names the exception, its owner, and its expiry. Launch-readiness claim requires:

1. Zero open S1/S2 defects.
2. TST-001…TST-006 and all DUB-* in `VERIFIED`.
3. `docs/SECURITY.md` §8 matrix executed.
4. One full production-like E2E dub, reviewed by a human, with measured quality metrics attached.


### Model integration follow-up acceptance

- Corrupted model files must block readiness and job claims.
- Configured provider names alone must not imply full pipeline availability.
- Required second-pass recognition must refuse missing or unpinned local weights and the primary checkpoint.
- Missing speech or a hard lexical failure must prevent export when the gate is enabled.
- Live acceptance must render and independently inspect multilingual outputs with actual weights; unit tests
  cannot satisfy that requirement.

Model provisioning and mixing follow-up: independently provision the two Whisper checkpoints and
OPUS-MT pairs; run the offline check; prove the configured separator contributes the actual bed; refuse
speech that cannot fit the aligned slot without violating the bounded stretch policy.
