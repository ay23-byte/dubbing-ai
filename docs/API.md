# API guide

How to call the DubVerse API from outside the product. `docs/API_CONTRACT.md` is the reference — every route,
every response shape, every error code. This document is the part you read first.

## Base URL and versioning

| Environment | Base |
|---|---|
| Production | `https://app.example.com/api` |
| Local | `http://localhost:8787/api` |

Every canonical path also exists under `/api/v1/`. `X-API-Version: 1` is on every response. A breaking change
gets `/api/v2`; v1 keeps working until it is retired explicitly, and retirement is announced in
`docs/CHANGELOG.md`.

## Authentication

The API verifies a Supabase-issued JWT on every request except the public ones (`/api/health`, `/api/ready`,
`/api/system/status`, `/api/languages`, `/api/voices`, `/api/plans`, `/api/billing/catalogue`).

```bash
TOKEN=$(curl -s -X POST "$SUPABASE_URL/auth/v1/token?grant_type=password" \
  -H "apikey: $SUPABASE_ANON_KEY" -H 'Content-Type: application/json' \
  -d '{"email":"you@example.com","password":"…"}' | jq -r .access_token)

curl -s "$BASE/api/account" -H "Authorization: Bearer $TOKEN" | jq .
```

The server checks issuer, audience, expiry and signature (`server/jwt.js`); it does not trust a header or a
claimed role. Roles (`owner`/`admin`/`editor`/`viewer`) are read from the workspace membership row, not from
the token.

## Errors

Every error is the same envelope, so one handler on the client covers everything:

```json
{ "error": { "code": "QUOTA_EXCEEDED", "message": "This upload exceeds your plan", "requestId": "…", "details": { "limit": 536870912, "bytes": 800000000 } } }
```

| Status | Codes you will actually see |
|---|---|
| 400 | `VALIDATION_FAILED`, `SIGNATURE_INVALID`, `CONFIG_INVALID` |
| 401 | `UNAUTHORIZED` |
| 403 | `FORBIDDEN`, `ACCOUNT_DISABLED` |
| 404 | `NOT_FOUND` |
| 402 | `QUOTA_EXCEEDED`, `PAYMENT_REQUIRED` |
| 409 | `CONFLICT`, `IDEMPOTENCY_REPLAY` |
| 413 | `PAYLOAD_TOO_LARGE` |
| 429 | `RATE_LIMITED` |
| 500 | `INTERNAL`, `CONTRACT_VIOLATION` (a server bug, reported as one) |
| 503 | `FEATURE_NOT_CONFIGURED`, `NOT_READY` |

`requestId` is on every error and in every log line; quote it when you report a problem. Send
`X-Correlation-Id` if you have one and the API will use it instead of generating one.

## The happy path

```bash
# 1. create a project (multipart: file + fields)
curl -s -X POST "$BASE/api/projects" -H "Authorization: Bearer $TOKEN" \
  -F 'file=@talk.mp4' -F 'title=Launch talk' -F 'target_language=hi' \
  -F 'consent_attested=true' -D - | tee /tmp/created.txt

# the response carries X-Job-Id
JOB=$(grep -i '^x-job-id' /tmp/created.txt | tr -d '\r' | awk '{print $2}')

# 2. poll the job
curl -s "$BASE/api/jobs/$JOB" -H "Authorization: Bearer $TOKEN" | jq '{status,stage,progress,error_code}'

# 3. when status == "succeeded", fetch the export list and download via a signed URL
curl -s "$BASE/api/projects/1/exports" -H "Authorization: Bearer $TOKEN" | jq '.[0].download_url'
```

Uploads are checked server-side against your plan's `max_upload_bytes` **before** a byte is stored, and the
file's magic bytes are sniffed — renaming `.mkv` to `.mp4` does not pass.

## Idempotency

`POST /api/jobs` accepts `Idempotency-Key`. Two requests with the same key in the same workspace produce one
job: the second answers `409 CONFLICT` with `details.idempotent_replay: true` and the original job id. Use it
for anything a user can double-click.

## Polling and webhooks

This release has **no outbound webhooks**. Poll `GET /api/jobs/<id>`; the poll is cheap (one row) and the
response carries `stage`, `progress` (0–100) and `estimated_remaining_seconds` once enough history exists.
Polling faster than every 2 seconds gains nothing: the worker's heartbeat is 5 seconds.

## Rate limits

Applied at the edge, not in the handlers: 20 requests/second per IP with a burst of 40 (`deploy/nginx-tls.conf`
and the Ingress annotation). Authenticated endpoints additionally enforce plan concurrency, which is a queue
position rather than a rejection.

## Administrative endpoints

`GET /api/admin/health`, `/api/admin/usage`, `/api/admin/billing-report`, `/api/admin/reconciliation` are limited
to e-mails in `PLATFORM_ADMIN_EMAILS`. An empty list means nobody — there is no "first user becomes admin"
fallback. These are read-only; nothing in the admin surface mutates a job.

## Your own data: `GET /api/account/export`

One authenticated request returns everything your account holds, as a JSON document delivered with
`Content-Disposition: attachment` and `Cache-Control: no-store`:

```bash
curl -s "$BASE/api/account/export" -H "Authorization: Bearer $TOKEN" \
  -D /tmp/headers.txt -o dubverse-account.json
grep -i 'x-export-truncated' /tmp/headers.txt   # true when a collection hit its cap
jq '.manifest.row_counts' dubverse-account.json
```

What is inside: `account`, `workspaces` (id, name, slug, your role, join date), `projects`, `media_assets`
(bucket and object key — the bytes stay in storage), `jobs` (public state only), `transcripts`, `translations`,
`subtitles`, `voices` you own, `voice_consents`, `subscriptions`, `invoices`, `credit_ledger`, `usage_events`
and your own `audit_trail`. What is not, and why, is in `manifest.omitted` — co-members' identities, media
bytes, job payloads and anti-abuse records.

Limits: three exports per hour per user, audited as `account.exported`; caps per collection (1 000 projects,
2 000 media assets, 5 000 transcript/translation/subtitle rows, 2 000 ledger and usage rows). A capped
collection is reported in `manifest.truncated` and in the `X-Export-Truncated` response header, never by
silently returning fewer rows.

## Worker endpoints

The worker's HTTP surface is not part of the public API and must not be exposed to the internet:

| Path | Purpose |
|---|---|
| `GET /health` | liveness — never touches the database |
| `GET /ready` | readiness, naming the missing capability |
| `GET /version` | build metadata |
| `GET /metrics` | Prometheus text (queue, failures, workers, spend, storage, process) |

## Examples

A minimal client in Node, with the error envelope handled once:

```js
async function call(path, { method = 'GET', body, token } = {}) {
  const response = await fetch(`https://app.example.com/api${path}`, {
    method,
    headers: { Authorization: `Bearer ${token}`, ...(body ? { 'Content-Type': 'application/json' } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  const payload = await response.json().catch(() => null);
  if (!response.ok) {
    const error = payload?.error ?? {};
    throw Object.assign(new Error(error.message ?? `HTTP ${response.status}`), {
      code: error.code,
      requestId: error.requestId,
      details: error.details,
      status: response.status,
    });
  }
  return payload;
}
```

## What the API will not do

* Accept a job when a stage has no provider — `503 FEATURE_NOT_CONFIGURED` with the missing stage named.
* Return a placeholder result for a failed render; it returns the failure with its error code.
* Let the browser change a balance: credits move only through a verified payment event or a job refund.
* Serve a media object with a public URL; downloads are short-lived signed links minted after a membership
  check.
