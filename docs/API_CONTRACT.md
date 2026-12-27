# API CONTRACT (v1)

Every `/api/*` route is defined once in `server/handlers/*` and exposed two ways:

| Path | Purpose |
|---|---|
| `/api/<resource>` | Canonical path (used by the SPA) |
| `/api/v1/<resource>` | Versioned alias — `vercel.json` rewrites it, `scripts/dev-api.mjs` normalises it |

All responses carry:

| Header | Meaning |
|---|---|
| `X-API-Version: 1` | Contract version. A breaking change requires `/api/v2`; v1 keeps working until it is retired explicitly. |
| `X-Request-Id` | Also `X-Correlation-Id`. Echoed if the caller supplies one, otherwise generated. |
| `X-Job-Id` | On `POST /api/projects`: the queued job. Correlates the API request to the worker's log lines. |
| `Cache-Control: no-store` | On authenticated data. |

## Shape

Success bodies are the resource itself (object or array) — no envelope. Errors are always:

```json
{ "error": { "code": "UNAUTHORIZED", "message": "A valid session token is required", "requestId": "…", "details": {} } }
```

Response bodies are validated against `server/contracts.js` before they are sent. A handler that
returns a shape that violates its contract produces `500 CONTRACT_VIOLATION` plus a
`response.contract_violation` log line — a server bug is never passed to a client as if it were data.

## Routes

| Method | Path | Auth | Success | Notes |
|---|---|---|---|---|
| GET | `/api/health` | none | `200` `{status:"ok",…}` | Liveness only; touches no dependency. |
| GET | `/api/ready` | none | `200`/`503` `{status,checks}` | Readiness. Blocking checks: `database`, `queue`, `auth`. Informational: `pipeline`, `billing`. |
| GET | `/api/system/status` | none | `200` `{service,version,time,capabilities}` | What this deployment can actually do. |
| GET | `/api/languages` | none | `200` `Language[]` | Public catalogue (RLS applies). |
| GET | `/api/voices` | none | `200` `Voice[]` | Filters: `language_code`, `gender`, `category`, `search`. |
| GET | `/api/plans` | none | `200` `Plan[]` | |
| GET | `/api/credit-packs` | none | `200` `CreditPack[]` | |
| GET | `/api/testimonials` | none | `200` `Testimonial[]` | |
| GET | `/api/wallet` | bearer | `200` `Wallet` | Read-only; `?email=` is ignored. |
| GET | `/api/purchases` | bearer | `200` `Purchase[]` | Read-only; written only by a verified webhook (P07). |
| GET | `/api/projects` | bearer | `200` `Project[]` | `?id=` returns one, `?status=` filters. |
| POST | `/api/projects` | bearer | `201` `Project` + `X-Job-Id` | Requires `consent_attested: true`; `503 PIPELINE_NOT_CONFIGURED` unless every stage has a provider. |
| PUT | `/api/projects?id=` | bearer | `200` `Project` | Only `title` and `voice_id`; server-owned fields → `422`. |
| DELETE | `/api/projects?id=` | bearer | `200` `{ok:true}` | Cascades to subtitles and jobs. |
| GET | `/api/subtitles?project_id=` | bearer | `200` `Subtitle[]` | |
| PUT | `/api/subtitles` | bearer | `200` `Subtitle` | Text/timing corrections only. |
| DELETE | `/api/subtitles?id=` | bearer | `200` `{ok:true}` | |
| POST | `/api/billing/checkout` | bearer | `303`-style `{url}` | `503 FEATURE_NOT_CONFIGURED` when unconfigured, `501 CHECKOUT_NOT_IMPLEMENTED` when configured but not built. |

`POST /api/subtitles` and `POST /api/purchases` are refused (`405`): evidence of speech and evidence
of payment may only be written by the pipeline and the payment webhook respectively.

## Workspace-scoped routes (Phase 02)

These are the routes new clients should use. Every one resolves the caller's role from
`workspace_members` and answers `404` for a resource in a workspace the caller does not belong to
(the existence of someone else's project is not confirmed). Unknown or server-owned fields in a body
are a `422` with a `details.fields` list.

| Method | Path | Min role | Success | Notes |
|---|---|---|---|---|
| GET | `/api/auth/session` | any (verified) | `200` `{user, workspaces[]}` | Profile + memberships + credit balance. Use this instead of trusting client state. |
| GET | `/api/workspaces` | any (verified) | `200` `Workspace[]` | Only the caller's workspaces. |
| POST | `/api/workspaces` | any (verified) | `201` `Workspace` | Creates workspace + owner membership + 15-minute grant transactionally. Rate limited per user. |
| GET | `/api/workspace?id=` | viewer | `200` `Workspace` | |
| PATCH | `/api/workspace` | admin | `200` `Workspace` | Body `{workspace_id, name}`. |
| GET | `/api/workspace/members?workspace_id=` | viewer | `200` `Member[]` | |
| PATCH | `/api/workspace/members` | admin | `200` `{ok:true}` | Body `{workspace_id, profile_id, role}`; `role: owner` is refused (`403`). |
| DELETE | `/api/workspace/members` | admin (self: any) | `200` `{ok:true}` | Body `{workspace_id, profile_id}`; removing the owner is refused. |
| GET | `/api/workspace/invites?workspace_id=` | admin | `200` `Invite[]` | Never contains the token or its hash. |
| POST | `/api/workspace/invites` | admin | `201` `Invite & {token, accept_url}` | The raw token is returned exactly once. |
| DELETE | `/api/workspace/invites?workspace_id=&id=` | admin | `200` `{ok:true}` | Revokes a pending invite. |
| POST | `/api/invites/accept` | any (verified) | `200` `{ok:true, workspace_id}` | Body `{token}`; must match the caller's verified e-mail, single use, `409` when used/expired/revoked. |
| GET | `/api/workspace/audit-logs?workspace_id=` | admin | `200` `AuditEntry[]` | `limit` 1–200, newest first. |
| GET | `/api/workspace/projects?workspace_id=` | viewer | `200` `Project[]` | |
| POST | `/api/workspace/projects` | editor | `201` `Project` | Body `{workspace_id, title, source_language?, target_language, consent_attested?}`. |
| GET | `/api/workspace/project?id=` | viewer | `200` `Project` | `404` for a foreign project. |
| DELETE | `/api/workspace/project` | editor | `200` `{ok:true}` | Soft delete + audit. |
| GET | `/api/workspace/subtitles?id=` | viewer | `200` `Subtitle[]` | Integer milliseconds. |
| GET | `/api/workspace/exports?workspace_id=` | viewer | `200` `Export[]` | |
| GET | `/api/media?workspace_id=` | viewer | `200` `MediaAsset[]` | Metadata only, never a public URL. |
| POST | `/api/media` | editor | `201` `MediaAsset` | `object_key` must start with `<workspace_id>/` → else `422`. |
| POST | `/api/media/signed-url` | viewer | `200` `{url, expires_at, ttl_seconds, bucket}` | Body `{asset_id \| export_id, ttl_seconds?}`. TTL clamped 30–900 s (default 300); foreign asset → `404`. |
| GET | `/api/account` | any (verified) | `200` `Profile` | |
| PATCH | `/api/account` | any (verified) | `200` `Profile` | `display_name`, `locale`, `avatar_url`. |
| DELETE | `/api/account` | any (verified) | `200` `{ok:true, deletion:{…, retention_days:30}}` | Marks the account; the token then gets `403`. |

Rate limiting returns `429 RATE_LIMITED` with `X-RateLimit-Limit`, `X-RateLimit-Remaining` and
`X-RateLimit-Reset`. Expired sessions return `401 TOKEN_EXPIRED` (refresh and retry) rather than the
generic `401 UNAUTHORIZED`.

## Error taxonomy

| Code | Status | Meaning |
|---|---|---|
| `TOKEN_EXPIRED` | 401 | The bearer token was valid but has expired; refresh it and retry. |
| `RATE_LIMITED` | 429 | The per-identity window for this route is exhausted. |
| `UNAUTHORIZED` | 401 | Missing/invalid session token. |
| `FORBIDDEN` | 403 | Authenticated but not permitted. |
| `NOT_FOUND` | 404 | Resource absent **or not owned by the caller** (never leak existence). |
| `METHOD_NOT_ALLOWED` | 405 | Wrong verb for the resource. |
| `BAD_REQUEST` | 400 | Malformed JSON/query. |
| `UNPROCESSABLE` | 422 | Schema violation, including attempts to write server-owned fields. |
| `CONFLICT` | 409 | Concurrency limit reached. |
| `PIPELINE_NOT_CONFIGURED` | 503 | No ASR/MT/TTS provider; nothing is created or charged. |
| `FEATURE_NOT_CONFIGURED` | 503 | The integration behind this feature is absent. |
| `QUEUE_UNAVAILABLE` | 502 | Project saved but not queued (migrations not applied / queue down). |
| `CHECKOUT_NOT_IMPLEMENTED` | 501 | Billing configured but the checkout session is not built yet. |
| `UPSTREAM_UNAVAILABLE` | 502 | A data dependency failed. |
| `CONTRACT_VIOLATION` | 500 | The server produced an invalid response shape (server bug). |
| `CONFIG_INVALID` | 500 | Environment rejected at boot; details list every problem. |
| `INTERNAL` | 500 | Unhandled server error; the stack trace is logged, never returned. |

## Worker contract

The worker does not expose a public API. Its HTTP surface is operational only:

| Method | Path | Meaning |
|---|---|---|
| GET | `/health` | Liveness; 200 while the process can serve. |
| GET | `/ready` | Readiness; 503 with `checks.{database,ffmpeg,providers,spend_cap}`. |
| GET | `/version` | Build identity. |

Work enters through the `jobs` table (`db/migrations/0001_jobs_queue.sql`), claimed with
`FOR UPDATE SKIP LOCKED`. Progress, stage, completion and failure are written **only** by the worker.

---

## Phase 03 — transcripts, transcript edits and resumable uploads

All routes require a bearer token; authorization is the caller's role on the workspace that owns the
project (viewer to read, editor to write). Every response is contract-checked by the kernel.

### `GET /api/workspace/transcript?project_id=<id>&include_runs=true|false`

Returns the stored recognition output. There is no way to create transcript text through this API.

```json
{
  "project_id": 12,
  "segments": [
    {
      "id": 41, "sequence": 0, "start_ms": 210, "end_ms": 1400,
      "text": "he was not an ill disposed young man",
      "language": "en", "confidence": 0.62, "speaker_label": "SPK_1",
      "words": [{ "text": "he", "start": 0.21, "end": 0.34 }],
      "source": "asr", "asr_provider": "pocketsphinx", "asr_model": "pocketsphinx/en-us",
      "edit_count": 0, "edited_at": null
    }
  ],
  "latest_run": {
    "id": 7, "status": "succeeded", "provider": "pocketsphinx", "model": "pocketsphinx/en-us",
    "language": "en", "language_probability": null, "chunks": 1, "segment_count": 2,
    "word_count": 9, "realtime_factor": 0.45, "vad_detector": "energy",
    "silent_ratio": 0.097, "error_code": null, "error_message": null,
    "created_at": "2026-12-26T14:41:00.000Z"
  },
  "has_edits": false
}
```

`latest_run.status` is `queued | running | succeeded | empty | failed`. `empty` means no speech was
detected; `failed` carries `error_code`/`error_message`. Both are results, not errors of the endpoint.

### `PATCH /api/workspace/transcript`

```json
{ "project_id": 12, "segment_id": 41, "text": "he was not an ill-disposed young man" }
```

Sets `source = 'edited'`, `edited_at = now()`, increments `edit_count`, writes a `transcript_edits` row
with the previous text and an `audit_logs` entry. The recognition provider/model are preserved: an edit
never disguises itself as model output. `start_ms`/`end_ms` are not editable (422). Idempotent per
segment: re-sending the same text returns `changed: false`.

### `POST /api/workspace/transcript/regenerate`

```json
{ "project_id": 12, "language": "en", "diarize": true }
```

`202` with the queued job, or `503 FEATURE_NOT_CONFIGURED` when no ASR provider is configured on the
deployment (nothing is queued and no transcript is produced), or `422 NO_SOURCE_MEDIA` when the project
has no uploaded source.

### `POST /api/media/uploads`

```json
{ "project_id": 12, "filename": "interview.wav", "mime_type": "audio/wav", "bytes": 4096 }
```

`201` with the session, its namespaced `object_key` and — when storage is configured — a signed `upload`
target (`method: "PUT"`, `url`, `headers`). Rejections: `422 UPLOAD_UNSUPPORTED_TYPE`,
`422 UPLOAD_MIME_MISMATCH`, `422 UPLOAD_TOO_LARGE`, `422 UPLOAD_INVALID_SIZE`.

### `GET /api/media/uploads?session_id=<uuid>`

The resume token: `received_bytes` of `declared_bytes`, plus `status` and `expires_at`.

### `PUT /api/media/uploads`

```json
{ "session_id": "…", "received_bytes": 3145728, "checksum_sha256": "…" }
```

Monotonic: a lower value than already recorded is a no-op (`greatest`), so a retried or replayed report
cannot rewind the session. `422` if `received_bytes` exceeds the declared size or the session is closed.

### `POST /api/media/uploads/complete`

```json
{ "session_id": "…", "bytes": 4096, "detected_mime": "audio/wav" }
```

`201` with the completed session, the registered `media_assets` row, and a `next` hint. The size must
match the declaration (`422` otherwise) and a session completes once. Byte-level validation (magic
numbers, codecs, duration) happens in the worker before any transcription, so a file that is not media
fails there with `MEDIA_UNSUPPORTED_CONTAINER` / `MEDIA_MIME_MISMATCH` rather than producing a transcript.

## Phase 04 — translations, attributed edits and selective regeneration

Same authorization model as Phase 03: viewer to read, editor to write. Language and tone lists are not
documented from memory — they are the contents of `server/translation-capabilities.json`, which the
worker's registry exports, so an unknown language is a `422` here rather than a queued job that cannot
run.

### `GET /api/workspace/translations?project_id=<id>&language=<code>&include_runs=true|false`

```json
{
  "project_id": 12,
  "language": "hi",
  "segments": [
    {
      "id": 91, "transcript_segment_id": 41, "sequence": 0, "start_ms": 210, "end_ms": 1400,
      "source_text": "Good morning, this is Priya calling from Aurora Support.",
      "text": "सुप्रभात, मैं ऑरोरा सपोर्ट से प्रिया बोल रही हूँ।",
      "language": "hi", "speaker_label": "SPK_1",
      "status": "flagged", "flags": ["number_missing"], "qa": { "detail": {} },
      "confidence": 0.9, "provider": "gemini", "model": "gemini-2.5-flash", "tone": "neutral",
      "prompt_version": "mt-2026-12-26.1", "transliteration": null, "pronunciation": null,
      "edit_count": 0, "edited_at": null, "stale": false
    }
  ],
  "latest_run": {
    "id": 7, "status": "flagged", "source_language": "en", "target_language": "hi", "tone": "neutral",
    "provider": "gemini", "model": "gemini-2.5-flash", "prompt_version": "mt-2026-12-26.1",
    "segment_count": 2, "translated_count": 2, "flagged_count": 1, "error_count": 0,
    "cost_usd": 0.000081, "cost_status": "known", "latency_ms": 900,
    "error_code": null, "error_message": null, "quality": { "status": "flagged" },
    "created_at": "2026-12-26T18:02:00.000Z"
  },
  "counts": { "segments": 2, "machine": 1, "flagged": 1, "edited": 0, "missing": 0, "stale": 0 }
}
```

`status` is `machine | flagged | edited | missing | rejected`. `missing`/`rejected` are the only states
whose `text` may be empty: a segment the provider did not answer for is stored empty and flagged, never
filled from the source. `stale` compares the SHA-256 of the current transcript text with the
`source_hash` recorded when the line was translated, so a correction made after translation is visible
instead of silently shipped. `cost_status` is `known | unknown | free`; `cost_usd` is `null` when
unknown — never `0`, which would read as free.

### `PATCH /api/workspace/translations`

```json
{ "project_id": 12, "segment_id": 41, "language": "hi", "text": "आपका ऑर्डर 48213 12 मार्च को भेजा गया।" }
```

`segment_id` is the **transcript** segment id (stable across regeneration). The row becomes `edited`,
`edit_count` increments, the machine's `flags` stay on the row as history, a `translation_edits` row
records the previous text, the actor and the flags after the edit, and `translation.edited` is audited.
`422` for empty or over-long text (4000 characters); re-sending the same text returns
`changed: false` without a second history row. Re-running the quality rules belongs to the worker
(`mt/editor.py`): an edit cannot launder a flag it did not fix.

### `POST /api/workspace/translations/request`

```json
{ "project_id": 12, "target_languages": ["hi", "ja"], "tone": "formal", "back_translate": false }
```

`202` with the queued `translate` job, or `503 FEATURE_NOT_CONFIGURED` when `MT_PROVIDER` is unset on the
deployment (nothing is queued), or `422 NO_TRANSCRIPT` when the project has no transcript segments.
`target_languages` accepts 1–4 codes; `tone` is one of `neutral | formal | casual | educational |
documentary`; `glossary_id` and `source_language` are optional. No request field carries translated text.

### `POST /api/workspace/translations/regenerate`

```json
{ "project_id": 12, "language": "hi", "segment_ids": [41], "tone": "formal" }
```

or `{ "project_id": 12, "language": "hi", "only_flagged": true }`. `202` with the queued job. A
regeneration must name what it regenerates (`422` otherwise), and segments edited by hand are preserved
unless they are named explicitly.

## Phase 05 — voice: synthesis, measured clips, selective re-rendering

Same authorization model as Phase 03/04: viewer to read, editor to write. Languages, voices, tones and emotions
are not documented from memory — they are the contents of `server/tts-capabilities.json`, which the worker's
registry exports, so an unsupported language or an unknown voice is a `422` here rather than a queued job that
cannot run.

Two words are kept strictly apart throughout:

* **configured** — this deployment has the model/key and could try;
* **verified** — a machine measured the audio and it passed. `verified` is `true` only for `status: "ok"`.

Nothing in this surface claims a language is "verified"; that is a measurement in `docs/PHASE_05_VOICE_EVALUATION.md`.

### `GET /api/workspace/voice?project_id=<id>&language=<code>&include_runs=true|false`

```json
{
  "project_id": 12,
  "language": "hi",
  "clips": [
    {
      "id": 301, "sequence": 0, "start_ms": 0, "end_ms": 4300,
      "text": "सुप्रभात, मैं ऑरोरा सपोर्ट से प्रिया बोल रही हूँ।",
      "spoken_text": "सुप्रभात, मैं औरोरा सपोर्ट से प्रिया बोल रही हूँ।",
      "speaker_label": "SPK_1", "voice_label": "kokoro:hf_alpha",
      "provider": "kokoro", "model": "kokoro-82m-v1.0-q8", "language": "hi", "sample_rate": 24000,
      "status": "flagged", "flags": ["level_reduced", "asr_unavailable"],
      "qa": { "acoustic": { "flags": ["level_reduced"] }, "lexical": { "executed": false } },
      "peak": 0.98, "rms": 0.161, "clipping_ratio": 0, "silence_ratio": 0.236,
      "wer": null, "consistency": 0.994,
      "clip_sha256": "…64 hex…", "bytes": 173008, "cached": false,
      "attempts": 1, "regenerated": 0, "verified": false
    }
  ],
  "latest_run": {
    "id": 9, "status": "flagged", "language": "hi", "spoken_language": "hi",
    "tone": "formal", "emotion": "warm", "rate": 1,
    "provider": "kokoro", "model": "kokoro-82m-v1.0-q8", "voice_ids": ["kokoro:hf_alpha", "kokoro:hm_psi"],
    "segment_count": 3, "ok_count": 0, "flagged_count": 3, "failed_count": 0,
    "chars": 240, "audio_ms": 12053, "cache_hits": 0, "requests": 3, "retries": 0,
    "latency_ms": 11600, "cost_usd": null, "cost_status": "free",
    "quality": { "checks": [] }, "notes": ["voice selection: SPK_1 → kokoro:hf_alpha (hi)"],
    "unresolved": [],
    "error_code": null, "error_message": null, "created_at": "2026-12-26T18:45:00.000Z"
  },
  "counts": { "clips": 3, "ok": 0, "flagged": 3, "failed": 0, "cached": 0, "unverified": 3 }
}
```

`status` is `pending | ok | flagged | failed | skipped`. `flags` are the machine's reasons (`silent`,
`repeated_words`, `omitted_words`, `clipped`, `clipped_hard`, `truncated`, `overflow`, `underflow`,
`low_level`, `level_reduced`, `asr_noise_floor`, `number_unverified`, `asr_unavailable`,
`transliteration_approximate`, `speaker_drift`, `provider_failed`). `wer` and `consistency` are `null` when the
check could not run: an unmeasured clip is never reported as a passing one. `unresolved` lists the segment ids
that still fail after regeneration — a run with any of them is `failed`, never "shipped".

### `POST /api/workspace/voice/request`

```json
{ "project_id": 12, "language": "hi", "tone": "formal", "emotion": "warm",
  "voices": { "SPK_1": "kokoro:hf_alpha" }, "pronounce": true, "regeneration_rounds": 1 }
```

`202` with the queued `synthesize` job; `503 FEATURE_NOT_CONFIGURED` when `TTS_PROVIDER` is unset (nothing is
queued); `422 NO_TRANSCRIPT` when the project has no transcript; `422 NO_TRANSLATION` when there is no
translation in that language and the transcript is in another one. `rate` is 0.8–1.2. `voices` may only name
stock voices from the capability file, and a voice whose language does not match is refused by the worker rather
than substituted. `clone: true` is rejected with a reason: no consented cloning provider is enabled.

### `POST /api/workspace/voice/regenerate`

```json
{ "project_id": 12, "language": "hi", "segment_ids": [41] }
```

or `{ "project_id": 12, "language": "hi", "only_flagged": true }`. A regeneration must name what it re-renders
(`422` otherwise). Clips that are not named keep their audio and their stored checksum; the worker re-runs QA on
the new take and reports anything still failing.

### `GET /api/workspace/voice/capabilities`

The list the UI renders and the API validates against: languages, tones, emotions, providers with
`configured`/`detail`, the 45 licensed stock voices with `commercial_use`, and the cloning status. `configured`
is not a claim about measured output and the response says so in `note`.

### `POST /api/workspace/voice/pronunciation`

```json
{ "project_id": 12, "language": "hi", "term": "Aurora", "spoken": "ऑरोरा", "kind": "term" }
```

Workspace-scoped (`201`), audited as `voice.pronunciation_saved`. A term mapped to itself is refused by the
database (`422`), because a no-op entry hides a mistake. `kind` is `term | phoneme | literal`.


## Phase 10 — billing, entitlements and usage metering

All billing routes live under `/api/billing`, except the administrative reports. Prices and allowances are
rows in `plans` / `credit_packs`; the API never accepts an amount from the client.

### `GET /api/billing/catalogue` (public)

```json
{ "plans": [{ "code": "creator", "name": "Creator", "monthly_minutes": "300.00", "max_concurrent_jobs": 2,
              "max_upload_bytes": 2147483648, "gpu_rendering": false, "price_cents": 1900,
              "currency": "usd", "provider_price_id": "price_sandbox_creator_monthly", "features": {...} }],
  "packs": [{ "code": "pack_60", "name": "60 minutes", "minutes": "60.00", "price_cents": 2900, ... }] }
```

### `GET /api/billing/subscription?workspace_id=…` · `POST /api/billing/subscription`

`GET` requires membership and returns `{ subscription, allowance_minutes, consumed_minutes, balance_minutes }`.
`POST` takes `{ workspace_id, action: "upgrade" | "downgrade" | "cancel" | "resume", plan_code? }` and answers
`202 { status: "pending_provider", message }` — the plan changes when the provider's webhook says so, and a
`subscription_changes` row records the request.

### `POST /api/billing/checkout`

```json
{ "workspace_id": "…", "kind": "plan" | "pack", "code": "creator" | "pack_60", "billing_cycle": "monthly" }
```

Requires `editor`. Returns `201 { id, url, provider, livemode, mode, amount_cents, currency, sandbox }`. Sandbox
sessions are `cs_sandbox_*` with `livemode: false` and a `.invalid` URL, which is why the UI reports
"no card was taken" instead of redirecting. No request field accepts card data; the free plan is `422`.

### `POST /api/billing/webhook`

Provider-to-server only. Requires `t=…,v1=…` HMAC-SHA256 over `<t>.<raw body>` within 300 s. Verified events are
recorded in `payment_events` (`(provider, id)` primary key); a replay returns
`200 { duplicate: true, applied: false }`. Forged, tampered, stale or unsigned requests are `400 SIGNATURE_INVALID`
and write nothing. `invoice.paid` grants the plan's minutes keyed by the invoice id.

### `GET /api/billing/invoices?workspace_id=…`

Membership-scoped list from `invoices` (`amount_paid_cents`, `amount_refunded_cents`, `hosted_invoice_url`,
`status`). This is a copy of what the provider reported, not a tax document.

### `GET /api/admin/billing-report` · `GET /api/admin/reconciliation`

`PLATFORM_ADMIN_EMAILS` only (`403` otherwise). The report returns paid invoices, granted vs consumed minutes,
provider cost by usage kind and per-workspace rows; reconciliation compares `paid_cents` with `granted_minutes`
via the `billing_reconciliation` view.

### `GET /api/admin/health` · `GET /api/admin/usage` (P12)

`PLATFORM_ADMIN_EMAILS` only (`403` otherwise, and `403` to everyone when the list is empty — there is no
implicit admin). `health` returns the operational snapshot the console renders:

```json
{
  "as_of": "2026-12-26T12:00:00.000Z",
  "jobs": { "queued": 2, "running": 1, "paused": 0, "succeeded": 120, "failed": 3, "cancelled": 1, "dead_letter": 1 },
  "queue": { "oldest_queued_seconds": 42.5, "queued_stuck": 0, "healthy": true },
  "failures": { "failed_last_24h": 2, "dead_lettered": 1, "dead_letters_open": 1 },
  "throughput": { "succeeded_last_24h": 40, "mean_job_seconds": 96.4, "worst_job_seconds": 310.2 },
  "workers": { "registered": 2, "live": 2, "stale": 0, "by_pool": { "cpu": 1, "gpu": 1 }, "detail": [ … ] },
  "spend": { "last_24h_usd": 0.125, "total_usd": 1.5 },
  "storage": { "bytes": 1048576, "objects": 7, "media_bytes": 1048576, "artefacts_bytes": 0 },
  "providers": { "configured": { … }, "missing": [], "note": "Configuration only. …", "spend_cap_usd": 25 },
  "billing": {
    "mode": "sandbox",
    "live_ready": false,
    "placeholders": [{ "kind": "plan", "code": "creator", "price_id": "price_sandbox_creator_monthly", "env": "STRIPE_PRICE_CREATOR" }],
    "required_variables": ["STRIPE_PRICE_CREATOR", "STRIPE_PRICE_PROFESSIONAL", "STRIPE_PRICE_BUSINESS", "STRIPE_PRICE_PACK_60", "STRIPE_PRICE_PACK_200"]
  }
}
```

`billing` is the commercial counterpart of the provider block: `live_ready` is false while any sellable item
still carries a `price_sandbox_*` id, and `required_variables` names the environment variables that would fix
it. It is omitted when the catalogue cannot be read — absence is reported as absence, not as "fine".

`usage` returns the last 24 hours grouped by `kind` and `provider`. Both are read-only: redriving a job is a
separate, explicit action. `503 FEATURE_NOT_CONFIGURED` when the API has no database rather than a body full of
zeros, because a fake zero is a lie an alert will believe.

The worker exposes the same facts for scrapers at `GET :8081/metrics` (Prometheus text, 0.0.4). A scrape that
cannot read the database answers `503` with `dubverse_metrics_unavailable 1`.

### `GET /api/account/export` (P12 follow-up)

The account holder's whole account as one JSON document: `format: "dubverse-account-export/1"`,
`generated_at`, `account`, `workspaces`, `projects`, `media_assets`, `jobs`, `transcripts`, `translations`,
`subtitles`, `voices`, `voice_consents`, `subscriptions`, `invoices`, `credit_ledger`, `usage_events`,
`audit_trail`, and a `manifest` of `row_counts`, `limits`, `truncated` and `omitted`.

Scope is the caller's workspace membership, taken from the token and from a subquery on
`workspace_members` — there is no parameter that names another user. Responses carry
`Content-Disposition: attachment; filename="dubverse-account-YYYY-MM-DD.json"`,
`Cache-Control: no-store`, `X-Export-Format` and `X-Export-Truncated`. Rate limited to 3 per hour per user
(`429 RATE_LIMITED`), audited as `account.exported` with the row counts, and `401`/`403` for a token whose
profile is not `active` (a deletion request stops exports).

### Quota errors

`402 QUOTA_EXCEEDED` (upload ceiling, concurrency ceiling, insufficient minutes — details carry the numbers) and
`402 PAYMENT_REQUIRED` (subscription ended). Both are raised before any row is created or any job is queued.
