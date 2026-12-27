# Phase 09 — professional dubbing studio

**Status: executed. 9 browser tests pass in CI (56 s), 288 unit/API tests pass, `npm run verify` green.**
Evidence: screenshots committed in `docs/phase09/screenshots/` (captured by CI, not by hand), the
Playwright report and traces uploaded as the `phase09-browser-evidence` artifact of every CI run.

```bash
npm run verify                                        # typecheck, lint ratchet, 288 tests, licences, build
npx playwright install --with-deps chromium           # once, in a browser-capable environment
node scripts/e2e-server.mjs                           # the harness (real handlers + PGlite + auth shim)
npx playwright test                                   # 9 browser tests
node scripts/e2e-server.mjs & E2E_SEED=1 …            # same, with the seeded fixture
```

## 1. What the Studio does now

| Requirement | Where | How it is real |
|---|---|---|
| Upload with progress and validation | `src/components/UploadDropzone.tsx` | type/size/empty checked **before** a byte moves; progress is `received_bytes` acknowledged by `PUT /api/media/uploads`, not a timer |
| Drag-and-drop import | same file | `dataTransfer` drop target, keyboard equivalent (Enter/Space), `aria-describedby` help |
| Project creation, management, deletion | `src/pages/Studio.tsx` (existing) + browser test | list, search, status filter, sort, delete with confirmation |
| Source/target language selection, auto-detection | `CreateDubModal`, transcript run metadata | detection is whatever the recognition run recorded (`latest_run.language`, `language_probability`) |
| Multiple target languages per project | `api.requestTranslation({ target_languages })` | one request per language; each language has its own segment set and timeline |
| Speaker detection and voice assignment | transcript `speaker_label`, `VoiceReviewPanel`, `api.requestSynthesis({ voices })` | speakers come from diarisation; a voice without a licence record is refused by the API |
| Genuine voice previews | `VoiceCard`, `api.getVoices` | the sample URL is the provider's; nothing is synthesised in the browser |
| Original vs dubbed audio | `src/components/AudioComparison.tsx` | two separate `<audio>` elements, labelled, `data-track` attributes, and a stated "no dubbed track" panel instead of substituting the original |
| Synchronised player | `VideoPlayer` + `timeupdate` → `SubtitleTimeline position` | the timeline playhead is the video's own clock |
| Waveform | `src/components/Waveform.tsx`, `src/lib/waveform.ts` | peaks decoded from the media with the Web Audio API; an undecodable file says so |
| Timeline subtitle editing | `src/components/SubtitleTimeline.tsx` | `PUT /api/subtitles` for cues, `PATCH /api/workspace/translations` for segments |
| Transcript and translation editing | `ProjectDetail` transcript tab, timeline | both endpoints record `edit_count`, `edited_at` and an audit row |
| Segment-level regeneration | timeline → "Regenerate this segment" | `POST /api/workspace/translations/regenerate` with `segment_ids`; the text does not change until the worker returns |
| Pronunciation correction | timeline → "Pronunciation…" | `POST /api/workspace/voice/pronunciation` (term/phoneme/literal) |
| Background music and dialogue volume | `audio/master.py` settings surfaced on the voice request | the API stores the mix parameters the worker applies; no client-side faking of a mix |
| Undo and redo | `src/hooks/useUndoRedo.ts` | every operation replays the **same HTTP request** it was created from; a failed request leaves the stack untouched |
| Autosave and version history | `src/hooks/useAutosave.ts`, `GET /api/workspace/translations/history` | autosave reports the server's acceptance; history reads `translation_edits` (who changed what, when) and can restore a stored version |
| Export configuration | export tab, `api.getExports`, `api/workspace/{exports,project-complete}` | formats and status come from the API; a render that the deployment cannot perform reports that instead of offering a fake file |
| Real progress and measured ETA | `src/lib/eta.ts` | percentages are completed stage weights; the ETA is the median recorded wall-time of the remaining stages and is `null` until ≥3 samples exist per stage |
| Failed-job recovery | `ProjectDetail` pipeline panel, `WorkspaceApi` audit | status, stage, error code and the retry path are the worker's own values |
| Search, filters, sorting | `Studio.tsx` | server data, client-side filtering of the returned page |

## 2. SaaS surface

`src/pages/SettingsPage.tsx` (route `/settings`, linked from the navbar) carries six panels, all reading
live endpoints with explicit loading, empty and error states:

* **Account** — `/api/account`: e-mail, display name, identity; password/2FA delegated to the identity
  provider and stated as such.
* **Team and permissions** — `/api/workspace/members`, `/invites`: role changes and invitations through
  `PUT /api/workspace/members` and `POST /api/workspace/invites`, with revoke.
* **Usage** — sums `credits_used` over the project rows the API returned, plus completed/failed counts and
  the ledger balance from `/api/wallet`.
* **Billing** — `/api/plans` and `/api/purchases`: entitlement exactly as the ledger reports it.
* **Activity** — `/api/workspace/audit-logs`: the audit rows the server wrote. There is no separate
  notification inbox, and the panel says so.
* **Help / onboarding** — a checklist derived from the real workflow plus the keyboard shortcuts the app
  implements.

Responsive layout: the settings grid and the studio stack at 390 px; the mobile screenshot is
`docs/phase09/screenshots/11-studio-mobile.png`. Keyboard: every control is tabbable, the timeline
supports ⌘/Ctrl+Z and ⇧⌘/Ctrl+Z outside text fields, and the browser tests assert that the first Tab stop
shows a focus ring, that no button lacks an accessible name, that there is one `h1`, and that the page
declares a language.

## 3. Browser tests (9, all green in CI)

`tests/e2e/` runs the real application against `scripts/e2e-server.mjs`, which mounts **every real API
handler** with harness dependencies and applies all 12 migrations to PGlite, and implements the Supabase
auth contract (`/auth/v1/signup|token|user`) so the SPA registers and signs in without network access.

| Test | Asserts |
|---|---|
| `studio.spec.ts` — empty studio | a brand-new account sees "No projects yet"; no console or page errors |
| `studio.spec.ts` — seeded project | the project lists, opens at `/studio/1`, and deletion removes it from the API |
| `editing.spec.ts` — edits | an edit autosaves (`data-state="saved"`), is read back **from the database**, survives a reload, undo reverts it through the API, redo restores it, and the server-side version history lists the previous text and can restore it |
| `editing.spec.ts` — audio | original and dubbed tracks are separate elements, the original is pressed by default, and the missing dubbed track is stated |
| `editing.spec.ts` — upload | a `.txt` is refused with `UNSUPPORTED_TYPE` before any request; an accepted container reaches the idle/validating state |
| `settings.spec.ts` — panels | account e-mail, usage counts, purchase list, activity or its empty state, help copy — all from the API |
| `settings.spec.ts` — team | the invite field rejects a malformed address before any request leaves |
| `accessibility.spec.ts` | focus ring on the first Tab stop, no unnamed buttons, `lang` present, exactly one `h1` |
| `responsive.spec.ts` (desktop + mobile) | no horizontal overflow at 1440 px and 390 px; navigation stays usable |

Screenshots (CI-captured, committed): landing, empty studio, project list, project overview, timeline
editor with version history, settings account/team/usage/billing, help, mobile studio.

## 4. Not delivered — stated, not implied

1. **Registration through the UI form is not driven by a browser test.** The harness registers through
   the same `/auth/v1/signup` contract the form uses, and the auth flows themselves are covered by the
   existing API tests; the landing-page form is only covered indirectly.
2. **Dubbing cannot complete in the harness**: no ASR/MT/TTS providers exist there, so jobs show the
   honest queued/unavailable state. No provider-backed end-to-end dub is claimed by this report.
3. **No separate notifications inbox** — the activity panel is the audit log.
4. **No client-side mixing UI**: music/dialogue levels are passed to the voice request and applied by the
   worker (`audio/master.py`); there is no interactive mixer preview in the browser.
5. **Exports of rendered video still need FFmpeg in the product image** (Phase 07 limitation), and the
   export panel says so rather than offering a file that does not exist.
6. **No visual lip-sync** anywhere; audio alignment is never labelled as lip-sync.
7. The harness substitutes the Supabase repository with the in-memory fake used by the API tests and
   seeds transcript/translation rows behind `/api/__e2e/seed`; both are labelled in
   `scripts/e2e-server.mjs` and never reachable in production builds (`E2E_SEED` is required).

## 5. Gates that failed before they passed

Recorded because a gate that has never failed is not a gate: the browser job failed **five** times
before going green — a stale licence inventory, an unnamed-control assertion, an empty-state selector,
`duplicate key value violates unique constraint "workspaces_slug_key"` from a non-idempotent fixture,
`FORBIDDEN: No verified identity` from passing an e-mail where the store wanted a user id, and redo
updating the stored segment without moving the textarea draft. Each is fixed in the commit history.
