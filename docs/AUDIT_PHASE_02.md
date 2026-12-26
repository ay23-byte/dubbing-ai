# AUDIT — PHASE 02 (containment)

Scope: remove every simulated behaviour from production paths and make the API honest and
owner-scoped. **No new product features, no provider activation, no payment activation.**

Date: 2026-12-26 · Branch `arena/501947aa-dubbing-ai` · Base commit `01a92d1`

---

## 1. What was removed

| Removed | Was | Now |
|---|---|---|
| `src/lib/dubEngine.ts` | 10 canned English sentences + hand-written translations for 12 languages presented as ASR/MT output (D-01); `setInterval` progress simulator (D-02); fabricated preview speech attributed to a licensed artist | Split into real modules: `lib/languages.ts` (metadata), `lib/subtitles.ts` (SRT/VTT/clock maths), `lib/pipeline.ts` (stage + status contract), `lib/preview.ts` (browser TTS, **labelled as the browser voice**) |
| `src/contexts/WalletContext.tsx` | Client could mint dubbing minutes by writing `credits_minutes` to the database (D-06) | `SessionContext` exposes the wallet read-only; there is no client code path that writes a balance |
| `CheckoutModal` fake flow | Collected a card number locally, waited 1.4 s, declared success and added credits (D-05) | Redirects to a provider-hosted session (`POST /api/billing/checkout`); unconfigured deployment answers `503`, configured-but-unbuilt answers `501 CHECKOUT_NOT_IMPLEMENTED`. No card fields exist in the app |
| `ProjectDetail` metrics | `Translation accuracy 98.2%`, `Subtitle sync score 99.1%`, `Voice naturalness 4.8/5` (D-04) | Deleted. The page renders server-reported `status`/`stage`/`progress` only |
| `ProjectDetail` sliders | Voice stability / emotion transfer / clarity controls that changed nothing (D-12) | Deleted. Voice selection writes a real column; re-render is described honestly as a separate job |
| `Studio` simulator | `simulate()` walked a project 0→100 % on timers regardless of any worker | Polls the server while a job is non-terminal; renders `progress`, `stage`, `error_code` from the API |
| `CreateDubModal` canned content | Pre-seeded title/transcript, client-side credit deduction, invented subtitle cues | Sends a real create request with a required ownership attestation; shows the server's reason on rejection |
| `api/db-client.js`, `api/db-wake.js`, `api/upload.js` | Service-role Supabase client instantiated per request with `Access-Control-Allow-Origin: *` (D-07/D-08); base64 upload to a public bucket (D-10) | Deleted. The repository layer is the only holder of the admin client and it is created lazily inside `server/deps.js` |
| Marketing claims | `12M+ dubs`, `135k creators`, `4.9/5`, `100 % consent-verified`, royalty promises, `sample-founder.mp4` demo, "demo checkout — no real charges" | Replaced with substantiated copy and a capability badge that reads the deployment's real configuration |

## 2. What replaced it

* **One HTTP kernel** (`server/kernel.js`): config → CORS → method → auth → body → handler → single
  error envelope. Every response carries `X-Request-Id`; authenticated data is `no-store`.
* **Identity from the token only** (`server/auth.js`): `bearerToken` + Supabase `getUser`; there is
  no `req.query.email` path left. `?email=` on `/api/wallet` is ignored (proved by test).
* **Ownership in the repository** (`server/repository.js`): every project/subtitle/purchase query
  carries the caller's `user_email`. `deleteProject` filters the `DELETE` itself, not just the
  preceding `SELECT` — this gap was found by `tests/repository-ownership.test.ts` during Phase 02.
* **Validation** (`server/validation.js`): Zod schemas, `assertOnlyKeys` rejects unknown fields with
  422, so `status`, `progress`, `credits_used`, `user_email` cannot be written by a client.
* **Capability reporting** (`server/handlers/system.js`): the UI learns what is configured
  (`auth`, `database`, `billing`, `pipeline`, provider names, spend cap) instead of guessing.
* **Fail-closed billing** (`server/handlers/billing.js`): `503 FEATURE_NOT_CONFIGURED` when no
  provider is configured, `501 CHECKOUT_NOT_IMPLEMENTED` when one is.

## 3. Evidence

| Check | Command | Result |
|---|---|---|
| Typecheck (app + tests) | `npm run typecheck` | pass |
| Lint ratchet | `npm run lint:gate` | **clean — 0 errors, 0 warnings** (budget lowered 8/1 → 0/0) |
| Unit + contract + security tests | `npm test` | **9 files, 101 tests, all passing** |
| Production build | `npm run build` | pass (728 kB / 214 kB gzip) |
| Simulated-output guard | `tests/simulation-debt.test.ts` | **0 occurrences** across `src/`, `api/`, `server/`; budget file deleted, the gate is now absolute |
| Deployment config guards | `tests/deploy-config.test.ts` | 3 tests — lockfile-exact Vercel install, every `api/**` entrypoint is a thin adapter, no wildcard origin under `api/` |

The simulation budget (`tests/fixtures/simulation-debt.json`, 41 occurrences / 12 rules at the end
of Phase 01) is **gone**: the fixture was deleted and the guard now fails on the first occurrence.

## 4. Defect register movement

| Defect | Status |
|---|---|
| D-01 canned transcript/translations | Closed — module deleted |
| D-02 client progress simulator | Closed — server-owned state |
| D-04 fabricated metrics | Closed — removed |
| D-05 demo checkout | Closed — hosted session only, 503/501 otherwise |
| D-06 client credit mutation | Closed — wallet is read-only |
| D-07 no authentication | Closed — `401` on every private route |
| D-08 wildcard CORS + service-role everywhere | Closed — allow-list required at boot, admin client confined to `server/deps.js` |
| D-09 IDOR | Closed for the implemented routes — ownership predicates are asserted by test |
| D-10 base64 upload to public bucket | Mitigated by removal; real uploads are Phase 04 |
| D-12 dead sliders | Closed — removed |
| D-16 unsupported marketing claims | Closed — copy replaced |
| D-20 secret prefixing | Closed — config validation rejects `VITE_*`/`NEXT_PUBLIC_*` secret-shaped names at boot |
| D-21 `npm install --ignore-scripts` on Vercel | Closed — `vercel.json` now runs `npm ci --ignore-scripts`, verified with a clean install + build; guarded by `tests/deploy-config.test.ts` |
| D-22 client-supplied duration | Partially closed — `duration_seconds` is now optional and treated as a hint only; billing must use the measured value (Phase 05) |

## 5. Known gaps (deliberately not closed in Phase 02)

1. **No worker.** `api/` accepts a job and stores it `queued`; nothing advances it, because provider
   adapters are Phase 05 and require budget authorization (rule R7). The UI says so instead of
   animating progress.
2. **Uploads unavailable.** `POST /api/uploads/intent` is Phase 04 research; the previous endpoint
   was removed rather than secured in place, and the modal explains that URL sources only work.
3. **No rate limiting.** Per-user concurrency cap (`MAX_CONCURRENT_JOBS_PER_USER`) is enforced at
   job creation; request-rate limiting is Phase 09 (SEC-007).
4. **Bundle growth.** `@supabase/supabase-js` is now imported by the client for auth, taking the
   bundle from 510 kB to 729 kB. Code-splitting the auth path + Studio route is the next
   performance item; no behaviour depends on it.
5. **Legal sign-off** on consent UX (CON-005) is untouched and remains a human decision.

## 6. CI evidence

Phase 02 landed as commits `7d57b31`, `9700067`, `4d472b7` and ran green in GitHub Actions with all
nine substantive steps executed (install, typecheck, lint ratchet, tests, simulation guard, build,
then post-steps):

* push run [51956370227](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956370227) — `success`
* PR run [51956374956](https://github.com/ay23-byte/dubbing-ai/actions/runs/51956374956) — `success`

Row-by-row statuses are recorded in `docs/IMPLEMENTATION_LEDGER.md` (21 `VERIFIED`, including every
P02 requirement). The rows that remain `NOT_STARTED`/`BLOCKED` need Phase 03+ work (schema
migrations, uploads, worker, billing) and are not claimed as done.
