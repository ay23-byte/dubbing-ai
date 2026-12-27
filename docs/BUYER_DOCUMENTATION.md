# Buyer documentation

Technical due diligence for someone considering acquiring, investing in, or adopting this system. Written to
be read in an afternoon by an engineer who will then ask hard questions — so the answers to the hard questions
are here, including the unflattering ones.

Everything below is checkable against the repository at the commit named in the release report. Where a claim
is not verified, it says **unverified** and says what would verify it.

## 1. What the product is

A dubbing pipeline: English video in, video out with a translated synthetic voice track and subtitles. The
interesting engineering is not the model inference (that is off-the-shelf) — it is the durable job system,
the tenancy and entitlement layer, the render gates, and the fact that the product refuses to fake output when
a capability is missing.

**Maturity:** a release candidate (`v0.12.0-rc.2`). English is the verified language; four other languages
render but their transcription quality has not been measured; one (Japanese) fails the latency threshold.

## 2. Scale of the codebase

| Area | Size | Notes |
|---|---|---|
| Frontend | ~9 000 lines TypeScript/React (Vite) | 5 pages, 30+ components, no UI framework dependency |
| API | ~11 000 lines JavaScript (Node 22, no framework) | 51 route modules, Zod contracts, one route kernel |
| Worker | ~19 000 lines Python 3.12 | ASR, MT, TTS, render, orchestration, QA harness |
| Migrations | 13 SQL files | RLS on every tenant table, checksummed |
| Tests | 420 Vitest (35 files) + 505 pytest + 14 Playwright specs | see §6 |

No web framework on the API side is a deliberate choice: the auth, tenancy and response-contract rules are
implemented once in `server/kernel.js` and cannot be bypassed by adding a handler.

## 3. Architecture in one page

```
SPA (React) ──HTTPS──▶ API (Node, stateless) ──enqueue──▶ Postgres (jobs, leases, dead letters)
                                                              │
                              workers (Python, CPU/GPU) ◀──claim┘
                                        │
                                        ├──▶ private object storage (media, renders)
                                        └──▶ providers (local models, or hosted, if configured)
```

Three properties a buyer should verify rather than take on trust:

1. **No long job in a request handler.** The API validates and enqueues; the queue is a table with leases,
   heartbeats, backoff and a dead-letter shelf (migration `0012`). A killed worker loses nothing.
2. **Failing closed is structural.** A worker whose readiness check fails claims nothing; a job whose stage has
   no provider is refused at the API; a render that fails a gate is a failure, not a warning. There is no code
   path that emits silence, a placeholder voice or a passthrough.
3. **Tenant isolation is enforced twice.** Row-level security in Postgres *and* explicit membership checks in
   the handlers. A bug in one is not a data leak on its own; `tests/api-tenancy.test.ts` and the QA tenancy
   suite exercise both.

Details: `docs/ARCHITECTURE.md`.

## 4. Measured quality (not marketing numbers)

From `docs/PHASE_11_QA_REPORT.md`, three consecutive runs on identical fixtures at commit `b59e360`:

| Condition | Verdict | WER | CER | TTS lexical CER | RTF |
|---|---|---|---|---|---|
| English clean, 30 s | **PASS** | 0.315 | 0.180 | 0.019 | 1.06–1.10 |
| English noisy, 30 s | **PASS** | 0.382 | 0.243 | 0.019 | 1.03–1.13 |
| English multi-speaker | **FAIL** | 0.538 | 0.410 | 0.047 | 1.01–1.06 |
| English educational | **FAIL** | 0.676 | 0.631 | 0.035 | 1.29–1.32 |
| English 300 s | **PASS** | 0.219 | 0.107 | 0.024 | 1.29 |
| Japanese 30 s | **FAIL** | — | — | — | 1.85–1.89 |

Audio quality is uniform and correct across every executed case: −14.0 LUFS integrated, −1.00 dBTP true peak,
zero clipped samples, duration delta 0.000 s, 0.0 ms alignment and drift, 7/7 render gates passing.

**Repeatability:** the three runs produced identical verdicts and identical metric digests; the pipeline is
deterministic for a fixed model set and seed. That is what makes the numbers above auditable.

## 5. Security posture

| Control | Status |
|---|---|
| Authentication | Supabase JWT verified server-side (issuer, audience, expiry, signature) |
| Authorisation | workspace roles + entitlements, checked in handlers; RLS as a second layer |
| Tenant isolation | tested cross-tenant (API and SQL level) |
| Secrets | server-only env; a test fails if a `VITE_`-prefixed server secret appears in the bundle |
| Storage | private bucket, workspace-prefixed keys, short-lived signed URLs |
| Transport | TLS 1.2+, HSTS, CSP, frame denial, rate limiting at the edge |
| Webhooks | HMAC-SHA256 with replay protection and a timestamp window |
| Dependencies | `npm audit` 0, `pip-audit` 0, licence inventory clean (242 npm + 32 python at last count) |
| Voice misuse | consent record with scope, expiry and revocation; impersonation refused; no self-service cloning |
| Audit | privileged actions logged with actor, target and request id |

Open items, stated plainly: no penetration test has been performed; no external security review; no SOC 2 or
ISO 27001 certification; the privacy policy and terms are drafts pending counsel. See `docs/SECURITY.md` for the
full posture and what a buyer should re-test.

## 6. Test estate

| Layer | Count | What it proves | Blind spot |
|---|---|---|---|
| Vitest (unit + integration) | 420 in 35 files | kernel, handlers, SQL store, migrations (PGlite = real Postgres), billing, storage, deployment plan, marketing truth | no browser |
| pytest | 505 passed, 1 skipped | FFmpeg, PocketSphinx, Kokoro ONNX, queue semantics, render gates, metrics | no hosted provider |
| Playwright | 14 specs | real handlers through a browser | one recorded flake (fixed wait) |
| Acceptance harness | 30 case-executions, 14 cells | the whole pipeline on real media | translation quality blocked (no provider) |
| Restore drill | 5 cases | backup → restore → verify, tamper refusal | not the provider's PITR |

Not covered anywhere: load testing at scale, chaos engineering, a real GPU run, a real Supabase project.

## 7. Cost structure

Local engines: **$0.0025 per dubbed minute** at the assumed infrastructure prices, of which $0.0019 is compute
(RTF 1.29 at $0.09/hour). List prices: Creator $19/300 min, Professional $49/1 200 min, Business $149/4 000 min.
Gross margin at the measured compute cost is ~93–96% before payment fees and support.

**What is assumption, not measurement:** the infrastructure prices, hosted-provider rates, egress volume and
payment fees. `docs/PRICING_MODEL.md` §5 lists each one and what would close it. A buyer should replace them with
their own invoices before believing a margin.

## 8. What is genuinely unfinished

| Item | Impact | Honest status |
|---|---|---|
| Multi-speaker quality | dubs with several speakers can mis-attribute numbers/names | measured FAIL, diagnosis in the QA report |
| Educational/dense narration | WER 0.676 over the 0.60 threshold | measured FAIL |
| Japanese | slower than real time, prosody weak | measured FAIL, not offered as release quality |
| Non-English source | rejected | product limitation, not a bug |
| Full-account data export | implemented: `GET /api/account/export` (+ Settings button), capped and truncation-reporting, audited, rate limited | 11 API tests + 6 browser tests |
| Live deployment | none | prepared and validated, never executed |
| Container builds | unverified | no Docker daemon in the build environment |
| Human listening review | one reviewer, four artefacts | not a substitute for a panel |
| Legal documents | drafts | need counsel |
| Browser flake | one spec, fixed 60 s wait | documented, low severity |

## 9. Why this is worth buying (and what to re-verify)

The defensible part is not the models; it is the **operational discipline encoded in the system**: a queue that
survives a killed worker, readiness that refuses to produce fake output, render gates that block delivery,
tests that run against real Postgres (PGlite) and real FFmpeg, and documentation that states its own limits.
That is expensive to retrofit and easy to verify — which is why this document cites files and commands rather
than adjectives.

A buyer should independently:

1. run `npm run verify`, the worker suite, and `node scripts/release-gate.mjs`;
2. read `docs/PHASE_11_QA_REPORT.md` §6 and re-run the acceptance harness on their own media;
3. stand the deployment up per `docs/DEPLOYMENT.md` and confirm the smoke test fails when the worker is stopped;
4. commission a penetration test and a legal review of the drafts;
5. replace the cost assumptions with real invoices.
