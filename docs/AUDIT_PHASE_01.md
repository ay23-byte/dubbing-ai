# PHASE 01 — Repository Audit, Baseline & Defect Register

Audit date: 2026-12-26 · Branch `arena/501947aa-dubbing-ai` · Base commit `01a92d1` ("first commit")
Auditor: engineering agent · Method: full source read (43 tracked files), toolchain execution, targeted greps.

---

## 1. Baseline verification (executed, not assumed)

| Check | Command | Result | Evidence |
|---|---|---|---|
| Dependency install | `npm install` | ✅ pass — 210 packages, no install errors | 26 s |
| TypeScript project build + bundle | `npm run build` (`tsc -b && vite build`) | ✅ pass — 2169 modules, 4.13 s | warning: one 509.95 kB chunk (>500 kB) |
| Lint | `npx eslint .` | ❌ **fail — 10 errors, 1 warning** | see §1.1 |
| Tests | `npm test` | ❌ **no such script; zero test files in repo** (baseline) → ✅ after this phase: 24 tests, 4 files, green locally and in CI | `find . -name "*.test.*"` → 0 at baseline |
| CI | `.github/workflows` | ❌ **absent** | n/a |
| Secrets in VCS | grep for `sk_live`, `sk_test`, `service_role`, JWT prefixes | ✅ none committed; no `.env` file in repo | n/a |
| DB schema in VCS | search for `.sql` / migrations | ❌ **none** — production schema is undefined and unreproducible | n/a |
| Sample media | `ls public/` | ❌ only `favicon.svg`, `vite.svg`; `/videos/sample-*.mp4` referenced but absent | `src/lib/dubEngine.ts:262-264`, `src/pages/Landing.tsx:81` |

### 1.1 Lint failures (blocking the gate)

All 10 errors are `react-hooks/set-state-in-effect` (6 files) plus 2 in `vite.config.ts`
(`@typescript-eslint/ban-ts-comment`, `no-empty`), and 1 `react-refresh/only-export-components`
in `src/contexts/WalletContext.tsx`. Tracked as `FND-006`.

## 2. Headline finding

**The dubbing pipeline does not exist.** The application is a well-built marketing/UX shell around
three fakes: (1) a canned transcript + hand-written translations in place of ASR/MT, (2) a browser
timer in place of a media pipeline, and (3) a form in place of payments. The "dubbed" video served to
users is the *original, unmodified* file. This violates mission rules R1–R3 and must be corrected
before any further feature work, because every downstream requirement (billing, quotas, exports,
quality metrics) currently depends on data that is fabricated.

## 3. Defect register

Severity: **S1** = blocks launch / legal exposure · **S2** = serious security or correctness · **S3** = quality/UX.

| ID | Sev | Defect | Evidence | Impact | Requirement |
|---|---|---|---|---|---|
| D-01 | S1 | Canned 10-sentence English transcript and hand-written translations for 12 languages are presented as the output of ASR + MT for *any* uploaded video | `src/lib/dubEngine.ts:1-13` (`SOURCE_SEGMENTS`), `:14-177` (`TRANSLATIONS`), `:180` (`translateSegments` falls back to English source silently) | Output is not dubbing; wrong language content played back as if correct | `DUB-003`, `DUB-005` |
| D-02 | S1 | Job progress is generated in the browser (`+6..14 %` per 900 ms) and the browser writes `status='completed'` to the database | `src/pages/Studio.tsx:50-67`, `:68`, `:193` | Fake progress, fake completion state persisted as truth | `UI-001`, `DAT-004` |
| D-03 | S1 | No dubbed media is ever produced; the player renders `project.video_url` (the source) | `src/pages/ProjectDetail.tsx:119`; no `dubbed_*` column exists anywhere in repo | Core product promise unfulfilled; exports hand the user the original video | `DUB-010`, `UI-010` |
| D-04 | S2 | Three "quality" scores are hardcoded constants | `src/pages/ProjectDetail.tsx:140` (`98.2%`, `99.1%`, `4.8/5`) | Misrepresentation; metrics unrelated to any measurement | `UI-003` |
| D-05 | S1 | "Payment" collects raw PAN/expiry/CVC into React state, sleeps 1.4 s, then the **client** POSTs a `purchases` row with `status:'completed'` | `src/components/CheckoutModal.tsx:57-73`, `:61`, `:118`; `api/purchases.js:22-31` | PCI-DSS scope violation, fake revenue, no payment ever occurred; user is told credits were added | `BIL-001`, `SEC-005` |
| D-06 | S1 | Any caller can mint or zero credits: `PUT /api/wallet` applies an arbitrary `delta` or absolute `credits_minutes` from the request body | `api/wallet.js:21-29` | Unbounded free usage; revenue bypass | `BIL-003`, `DAT-003` |
| D-07 | S1 | **No authentication or authorization anywhere.** All 12 handlers trust `req.query.email` / `body.user_email`; zero occurrences of session/JWT verification under `api/` | `api/projects.js:9-41`, `api/wallet.js:10`, `api/purchases.js:9`, `api/upload.js` | Any anonymous caller is every user | `SEC-002`, `SEC-003` |
| D-08 | S1 | Every request path uses the Supabase **service-role** key, and every handler sends `Access-Control-Allow-Origin: *` | `api/db-client.js:4-8`; header line in all handlers | Full-database authority exposed behind an unauthenticated, any-origin API | `SEC-001`, `SEC-004` |
| D-09 | S2 | IDOR: list any tenant's projects by email; delete any project/subtitle by numeric id; read any project's subtitles | `api/projects.js:10-19`, `:58-66`; `api/subtitles.js:25-35` | Data disclosure and destructive writes across tenants | `SEC-003` |
| D-10 | S2 | Uploads are base64 inside JSON (≈15 MB encoded for an 11 MB file, above the 4.5 MB serverless body limit), MIME type is client-supplied and unchecked, storage bucket is public, and `upsert:true` allows overwrite of an existing key | `api/upload.js:10-19`; `src/components/CreateDubModal.tsx:64-78` | Real uploads >3 MB fail in production; unrestricted content types in a public bucket; no per-user isolation | `SEC-006`, `SEC-008`, `DAT-008` |
| D-11 | S3 | Sample videos referenced by the landing page and the create-dub modal do not exist in the repo | `src/lib/dubEngine.ts:262-264`, `src/pages/Landing.tsx:81` | Broken primary demo path | `UI-004` |
| D-12 | S3 | Three pipeline sliders ("Voice stability", "Emotion transfer", "Clarity boost") are wired to local state that nothing consumes | `src/pages/ProjectDetail.tsx:24-26`, `:188` | Dead controls imply capability that does not exist | `UI-006` |
| D-13 | S2 | No schema, migration or seed in the repository; tables (`projects`, `wallets`, `voices`, `languages`, …) exist only in someone's Supabase project | whole repo | Environment cannot be created, reviewed, or rolled back; no data-integrity guarantees | `DAT-001`, `DAT-007` |
| D-14 | S2 | No tests and no CI; lint gate red at HEAD | §1 | No regression safety net for a 10-phase rewrite | `FND-001`, `FND-002` |
| D-15 | S1 | Voice cloning is offered ("Clone tone and emotion from the source video") with **no consent capture, no provenance, no revocation** | `src/components/CreateDubModal.tsx` (voice step, "Auto-match my voice"), `api/voices.js` (no consent model) | Voice-likeness law and platform-policy exposure; EU AI Act transparency obligations | `CON-001`…`CON-005` |
| D-16 | S2 | Unsubstantiated marketing claims: "98%+ word accuracy", "every voice comes from a real, consent-verified artist who earns royalties", "AI is dubbing now", "takes 20 seconds" | `src/pages/Landing.tsx:15-22`, `src/pages/Studio.tsx:105` | Consumer-protection / advertising-standards exposure | `UI-008` |
| D-17 | S3 | No rate limiting or abuse controls on any endpoint; unbounded project creation | all handlers | Cost amplification, scraping, storage abuse | `SEC-007` |
| D-18 | S2 | Bulk subtitle insert accepts an unbounded array without validation | `api/subtitles.js:13-18` | Payload/DB abuse, corrupt timings | `SEC-006` |
| D-19 | S3 | README is the unmodified Vite template; no env var documentation, no run instructions | `README.md` | Cannot be onboarded or deployed by a third party | `DOC-002` |
| D-20 | S2 | `vite.config.ts` inlines every `VITE_*` **and** `NEXT_PUBLIC_*` variable into the client bundle via `define`, while the server secret is read from `NEXT_PUBLIC_SUPABASE_URL` naming | `vite.config.ts:14-21`, `api/db-client.js:5-6` | One mis-prefixed secret (e.g. `NEXT_PUBLIC_SUPABASE_SERVICE_ROLE_KEY`) would be baked into public JS | `SEC-009` |
| D-21 | S3 | `vercel.json` sets `npm install --ignore-scripts`, which ignores the lockfile guarantee for reproducible installs | `vercel.json:2` | Non-reproducible production builds (rule R9) | `FND-003` |
| D-22 | S3 | URL-source projects never probe the real duration; credits are estimated from whatever duration happens to be in state (default 30 s) | `src/components/CreateDubModal.tsx` (`sourceType === 'url'` path, `duration` unchanged), `src/lib/dubEngine.ts:190-192` (`estimateCredits`) | Misbilling and wrong subtitle/translation timing basis | `DUB-001`, `BIL-004` |
| D-23 | S2 | CI workflow shipped with invalid YAML (unquoted `:` inside a step name) → GitHub created a run with **zero jobs** and reported "workflow file issue": CI appeared to exist but never ran. Found by the first real CI run and fixed within this phase. | `.github/workflows/ci.yml` (commit `c1d854e`) → fix `583085d`; regression test `tests/ci-workflow.test.ts` | False sense of gating; exactly the failure a gate must not have | `FND-001`, `TST-008` |
| D-24 | S2 | Subtitle timestamp formatting had two real bugs, found by the new unit tests: (a) `formatVttTime` emitted `90:00.000` for media ≥ 1 h — invalid WebVTT, so strict players drop cues; (b) float arithmetic lost a millisecond (`3599.999` → `00:59:59,998`), drifting exports away from the audio. Both fixed with integer-millisecond arithmetic + an hours component. | `src/lib/dubEngine.ts` (`splitMilliseconds`, `formatSrtTime`, `formatVttTime`); tests `tests/subtitles.test.ts` | Corrupt subtitle exports on long media; drift between audio and captions | `DUB-011` |

## 4. What is genuinely good and must be preserved (rule R2 of AGENTS.md)

* Visual identity and layout system (dark palette, gradient accents, rounded cards) across 5 pages — high quality.
* Component structure: `VideoPlayer` (custom controls, subtitle overlay), `Navbar`, `Footer`, `VoiceCard` — clean, reusable.
* Routing, loading/empty/error states, search/filter UX in `Studio`.
* Subtitle serialisation surface: SRT/VTT generation, time formatting (`src/lib/dubEngine.ts:196-235`) — correct arithmetic, worth keeping and testing.
* Marketing narrative and pricing-page structure (content claims need correction, not redesign).

## 5. Phase 01 exit criteria and their state

| Criterion | State |
|---|---|
| Audit documented with evidence | ✅ this file |
| Defect register with severities and mapped requirements | ✅ §3 |
| Tracking documents exist (`ARCHITECTURE`, `MASTER_ROADMAP`, `IMPLEMENTATION_LEDGER`, `ACCEPTANCE_MATRIX`, `SECURITY`, `DEPLOYMENT`, `AGENTS.md`) | ✅ |
| Regression-test harness runnable | ✅ `npm test` — 4 files / 24 tests pass locally **and** in CI (`FND-002`, `TST-001`) |
| CI gate executing on every push | ✅ `.github/workflows/ci.yml` — runs [51955001883](https://github.com/ay23-byte/dubbing-ai/actions/runs/51955001883) (push) and [51955002415](https://github.com/ay23-byte/dubbing-ai/actions/runs/51955002415) (PR), all 9 steps executed (`FND-001`). First attempt failed with a zero-job run (D-23) — fixed and re-verified. |
| Lint gate enforced (no new debt) | ✅ `FND-006` — ratchet in CI; debt stands at 8 errors / 1 warning and may only shrink, must reach 0 in Phase 08 |
| Simulated output cannot grow | ✅ `TST-007` budget enforced in CI: 41 occurrences recorded, additions fail the build |
| **No** fake behaviour removed yet (deliberately deferred to Phase 02 so this PR stays reviewable) | ⏳ Phase 02 |

## 6. Recommended immediate sequence

1. **Phase 02 (containment, ~1 PR):** delete fake checkout & client-side credit mutation, make
   endpoints fail closed when unauthenticated, remove wildcard CORS, strip fabricated metrics and
   the simulated progress loop, correct marketing claims, and delete `dubEngine.ts`'s canned data
   from every production path.
2. **Phase 03:** schema + RLS + auth (decision D-3 below) so Phase 04 has somewhere to put real jobs.
3. **Phase 04/05:** ingest + pipeline behind adapters — requires decisions D-1/D-2 (topology + budget).
