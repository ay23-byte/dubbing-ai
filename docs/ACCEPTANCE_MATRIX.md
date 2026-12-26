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
| FND-001 | A pull request with a broken typecheck/test/build cannot merge | CI blocking jobs | `.github/workflows/ci.yml` + run URL | IMPLEMENTED |
| FND-002 | `npm test` runs ≥ 1 test, deterministic, exits 0 offline | UNIT | local run, Phase 01 | VERIFIED |
| FND-003 | Install from lockfile produces identical tree; deploy uses `npm ci` | CI + CODE | lockfile committed; `vercel.json` fix pending | IN_PROGRESS |
| FND-004 | Missing/mis-prefixed secret aborts boot with a clear message | UNIT | — | NOT_STARTED |
| FND-005 | All seven tracking docs exist and cross-reference consistently | CODE | this suite | IMPLEMENTED |
| FND-006 | ESLint error count cannot exceed the committed baseline; baseline must reach 0 | CI (ratchet script) | `scripts/lint-gate.mjs`, `docs/lint-baseline.json` | IN_PROGRESS |
| FND-007 | API starts and tests run locally with no production credentials | API | — | NOT_STARTED |

## Security

| ID | Pass condition | Method | Status |
|---|---|---|---|
| SEC-001 | No handler emits `Access-Control-Allow-Origin: *`; unknown origin rejected | API + CODE | NOT_STARTED |
| SEC-002 | 100 % of non-public routes return 401 without a valid token | API matrix | NOT_STARTED |
| SEC-003 | Non-owner access to every resource returns 403/404 and mutates nothing | API matrix | NOT_STARTED |
| SEC-004 | User paths never use the service role; privileged paths are enumerated and covered by tests | CODE + API | NOT_STARTED |
| SEC-005 | No card PAN/CVC field exists in any client or server file | CODE (grep) + review | NOT_STARTED |
| SEC-006 | Invalid/oversized/extra-field payloads rejected with 400 before any DB/provider call | API fuzz | NOT_STARTED |
| SEC-007 | Each public endpoint enforces a documented rate limit; exceeded → 429 | API | NOT_STARTED |
| SEC-008 | Object reads require a signature that expires; cross-user object read denied | API | NOT_STARTED |
| SEC-009 | Bundle scan proves no service key/secret is present; secret scan clean in CI | CI + CODE | NOT_STARTED |
| SEC-010 | Response headers include CSP, HSTS, nosniff, Referrer-Policy, frame-ancestors | API | NOT_STARTED |
| SEC-011 | SSRF payload set rejected; only allow-listed hosts fetched | API | NOT_STARTED |
| SEC-012 | Every credit grant/voice creation/deletion writes an audit row with actor | API | NOT_STARTED |

## Data

| ID | Pass condition | Method | Status |
|---|---|---|---|
| DAT-001 | From empty database, `migrate` yields a schema byte-identical to the checked-in snapshot | CI | NOT_STARTED |
| DAT-002 | Cross-tenant SELECT/UPDATE/DELETE denied by RLS for every table | API (raw client) | NOT_STARTED |
| DAT-003 | `credit_ledger` append-only (no UPDATE/DELETE grants); balance = SUM; double-spend impossible | API + SQL | NOT_STARTED |
| DAT-004 | Illegal state transitions rejected (DB constraint/trigger); client cannot advance a job | API | NOT_STARTED |
| DAT-005 | Subtitle write validation rejects overlap, negative duration, out-of-range sequence | UNIT + API | NOT_STARTED |
| DAT-006 | Deletion request purges DB rows + objects + derived artefacts within stated SLA | E2E manual | NOT_STARTED |
| DAT-007 | Fresh clone → `npm run dev:api` → tests pass with local datastore | API | NOT_STARTED |
| DAT-008 | Every media row has sha256, bytes, duration, codec, owner; mismatch rejected | API | NOT_STARTED |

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
| DUB-012 | Unconfigured provider → job fails with `PROVIDER_NOT_CONFIGURED`; no fallback output | UNIT + API | NOT_STARTED |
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
| BIL-002 | Replayed/tampered webhook → no double credit, 400 on bad signature | API | NOT_STARTED |
| BIL-003 | Client-side balance mutation impossible; balance derived from ledger | API | NOT_STARTED |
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
| UI-007 | Sign-in/session-expiry/sign-out flows work | E2E manual | NOT_STARTED |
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
| TST-002 | API authz matrix passes | API | NOT_STARTED |
| TST-003 | E2E with test-only fakes produces a real muxed file | E2E | NOT_STARTED |
| TST-004 | Fixtures committed with checksum manifest and licence note | CODE | NOT_STARTED |
| TST-005 | Load test at target concurrency meets SLOs | MANUAL | NOT_STARTED |
| TST-006 | Security suites pass | API | NOT_STARTED |
| TST-007 | Guard test fails if canned data/fakes reappear in production paths | UNIT | IMPLEMENTED (enabled in P02) |

## Release gate

A release is acceptable only when **every** row above is `VERIFIED`, or when an explicitly approved
residual-risk entry names the exception, its owner, and its expiry. Launch-readiness claim requires:

1. Zero open S1/S2 defects.
2. TST-001…TST-006 and all DUB-* in `VERIFIED`.
3. `docs/SECURITY.md` §8 matrix executed.
4. One full production-like E2E dub, reviewed by a human, with measured quality metrics attached.
