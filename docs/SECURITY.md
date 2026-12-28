# SECURITY

## Phase 17 audit

`docs/SECURITY_AUDIT_PHASE_17.md` records the Phase 17 audit: the nine defects it found by executing the
database, API and alert workflows (three of which meant the product could not do what this document and
`docs/DATA_RETENTION.md` promised), what was fixed, and the seven requirements that remain BLOCKED on
infrastructure, credentials or professional review. Read it before trusting any claim in this file.


Owner: engineering · Status at Phase 02: **application-layer authorization, RLS and private storage are in place and tested; the platform is still not launch-ready** (pipeline, billing and retention worker outstanding)
(register: `docs/AUDIT_PHASE_01.md` §3). This document states the threat model, the policies that
must hold before launch, and how each is verified.

---

## 1. Assets

| Asset | Why it matters |
|---|---|
| Users' uploaded video/audio | Private, potentially confidential pre-release content |
| Voice recordings and cloned-voice models | Biometric-adjacent personal data; irreversible harm if leaked or misused |
| Credit balances and payment records | Direct financial value |
| Provider API credentials, DB service key | Full compromise if leaked (billing drain, data exfiltration) |
| Output artefacts (dubbed video/audio) | Watermarked synthetic media attributable to the platform |

## 2. Threat model (STRIDE, scoped to this system)

| Threat | Vector in the current codebase | Required control | Req |
|---|---|---|---|
| **Spoofing** | No authentication at all: identity is a string in the query/body (`api/*.js`) | Verified session JWT on every non-public endpoint | SEC-002 |
| **Tampering** | Client writes `progress`, `status='completed'`, `credits_minutes`, `purchases.status` | Server-owned state machine; append-only ledger; Zod validation | SEC-006, DAT-003, DAT-004 |
| **Repudiation** | No audit trail of credit grants, voice creation or deletions | Append-only audit log with actor + request id | SEC-012 |
| **Information disclosure** | IDOR (`?email=`, `id=`), public storage bucket, `Access-Control-Allow-Origin: *` | Ownership checks + RLS + private buckets + signed URLs + origin allow-list | SEC-001, SEC-003, SEC-008 |
| **Denial of service / cost** | No rate limits; every request can trigger expensive provider work | Rate limits, quotas, per-user concurrent-job caps, spend kill-switch | SEC-007, OPS-005 |
| **Elevation of privilege** | Service-role key behind unauthenticated endpoints; client-mintable credits | Separation of privileged paths; credits only via verified payment events | SEC-004, BIL-003 |
| **Supply chain** | Unpinned installs (`npm install --ignore-scripts`), non-commercial model weights | Lockfile-pinned installs, licence registry, dependency review | FND-003, R8 |
| **Media abuse** | Arbitrary remote URLs (SSRF), unvalidated uploads, public overwrite (`upsert:true`) | Scheme/host allow-list, ffprobe validation, private per-user keys, no overwrite | SEC-006, SEC-011, SEC-008 |
| **Voice misuse / impersonation** | Cloning offered without consent capture (D-15) | Consent artefact, revocation, watermarking, attestation | CON-001…CON-005 |

Out of scope for the platform itself (documented residual surface): the correctness of a *user's*
right to dub third-party content (mitigated by attestation `CON-004`, not enforceable technically).

## 3. Authentication & authorization policy

1. Identity is established **only** by a server-verified token (Supabase JWT or equivalent). No
   endpoint may read a user identifier from the query string, body, `Referer`, or a custom header.
2. Authorization is enforced twice: in the API handler (explicit ownership predicate) and in the
   database (RLS). A bug in one layer must not grant access.
3. Privileged operations (storage writes to another user's prefix, credit grants, job state
   transitions) use the service role and live in code paths that never accept client-supplied
   identifiers without an ownership check.
4. All failures default to deny: unauthenticated → `401`, unauthorized → `403` (never `404`-
   disguising for correctness-critical paths; consistent 404 for resources is acceptable and
   documented per endpoint).
5. Public endpoints are limited to: static site assets, `POST /api/billing/webhook` (signature
   verified), and read-only marketing content.

### 3.1 What is implemented (Phase 02) and how it is proven

| Control | Implementation | Proof (executed) |
|---|---|---|
| Token verification | `server/jwt.js` — HS256 or JWKS/RS256, `exp`/`nbf`/`iat`, `aud`, `iss`, algorithm allow-list, constant-time compare, `service_role` tokens refused | `tests/security/tokens.test.ts` (15) |
| Session lifecycle in the client | `src/lib/auth.ts` — register + e-mail verification, password sign-in, magic link, password reset, password update, sign-out (`scope: global`), session restore/refresh | typecheck + lint gates; flow exercised against Supabase Auth (provider not reachable here) |
| Role matrix | `server/tenancy.js` — `owner ⊃ admin ⊃ editor ⊃ viewer`, `requireMembership` / `requireProjectAccess` / `requireObjectAccess` | `tests/api-tenancy.test.ts` (27) |
| Per-resource ownership | ownership is derived from `projects.workspace_id` / `media_assets.workspace_id` / `exports.workspace_id`, never from the request | same, plus `tests/db/tenant-isolation.test.ts` (17) |
| RLS | `db/migrations/0001/0002/0004/0006` — 48 policies, SECURITY DEFINER helpers, `anon` excluded | executed as the real `authenticated`/`anon` roles |
| Private storage | two `public=false` buckets, key `<workspace_id>/…`, policies parse the prefix, signed URLs 30–900 s | `tests/db/tenant-isolation.test.ts`, `tests/storage.test.ts`, `tests/api-tenancy.test.ts` |
| Invitations | 256-bit token, SHA-256 at rest, single use, expiry, address match, admin-only issuance | `tests/db/schema.test.ts`, `tests/api-tenancy.test.ts` |
| Audit trail | append-only `audit_logs`, written by every operation function, read by admin+ | `tests/db/schema.test.ts`, `tests/api-tenancy.test.ts` |
| Rate limiting | `app.consume_rate_limit` fixed window per identity, `429` + `X-RateLimit-*` | `tests/db/schema.test.ts`, `tests/api-tenancy.test.ts` |
| Safe errors | one envelope, no SQL/stack text, `ValidationError` → field list, `StoreError` → generic 500 | `tests/security/http-contract.test.ts`, `tests/api-tenancy.test.ts` |
| Deletion | `app.request_account_deletion` + `DELETE /api/account` (profile marked, memberships removed, workspaces soft-deleted, media flagged) | `tests/api-tenancy.test.ts` |

Residual risks carried forward: retention/purge worker (DAT-006), Stripe webhook idempotency handler
(BIL-002), SSRF guard for remote media (SEC-011), and the legacy e-mail-keyed endpoints that are
superseded by the workspace-scoped routes.

## 4. Secrets policy

| Rule | Detail |
|---|---|
| Server-only names | `SUPABASE_SERVICE_ROLE_KEY`, `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`, provider keys (`ASR_*`, `MT_*`, `TTS_*`), `DATABASE_URL`. None may carry a `VITE_`/`NEXT_PUBLIC_` prefix (D-20). |
| Client-visible | Only `VITE_SUPABASE_URL` and `VITE_SUPABASE_ANON_KEY` (RLS-restricted). |
| Config validation | One typed env module loaded at boot; the process refuses to start with a missing/mis-prefixed secret (`FND-004`). |
| Scanning | CI runs a secret scan (gitleaks or equivalent) on every push; pre-commit hook recommended. |
| Rotation | Service-role and provider keys rotate quarterly and on any suspected exposure; Stripe webhook secret rotates with endpoint re-creation. |
| Logging | Never log request bodies for media uploads, tokens, or provider keys; redact `Authorization` headers. |

Current state: **no secrets are committed** (verified by grep, AUDIT §1). `SUPABASE_JWT_SECRET` was
added to the secret-name list so a client-prefixed variant fails at boot (D-20 closed); `DATABASE_URL`
is now consumed by the API's SQL store, not only by the worker.

## 5. Payment security (PCI)

The application must never see, transmit, or store card data. Current code violates this (D-05) by
collecting PAN/CVC in React state. Target: Stripe Checkout/hosted elements only; the app stores
opaque session/payment-intent ids. Webhooks must be signature-verified and replayed safely
(`webhook_events` unique constraint). Any historical card data captured in the demo flow must be
treated as compromised-by-design and never persisted (it currently is not persisted — verified).

## 6. Voice consent & synthetic-media policy

1. **No cloning without consent** (`CON-001`). Consent record: speaker legal name, contact, the exact
   consent text version, timestamp, IP/user agent, and a checksum of the reference audio.
2. **Revocation is real** (`CON-002`): revoking deletes the cloned voice artefacts and blocks future
   synthesis; existing outputs are flagged.
3. **Marking** (`CON-003`): the Chatterbox provider embeds a PerTh watermark and it must remain enabled;
   every rendered file additionally carries a synthetic-media disclosure in its container metadata
   (`render/commands.py`). The default Kokoro path has no watermark — a tag, not an inaudible signal — so
   the publisher-facing disclosure in `docs/VOICE_CONSENT_AND_AUP.md` is the control that always applies.
   The product copy says "tag, not watermark" for exactly this reason.
4. **Attestation** (`CON-004`): the uploader must affirm they own or are authorized to dub the
   source content and voices.
5. **Transparency** (`CON-005`): user-facing disclosure that output is AI-generated; keep records to
   satisfy the EU AI Act Art. 50 marking/transparency duty and platform (e.g. YouTube) synthetic-
   media labels. This is an engineering control, not legal advice — counsel must review.

## 7. Data protection

* Media in private buckets, per-user prefixes, signed URLs with ≤15 min TTL.
* Retention: source media deleted N days after project deletion; consent artefacts retained while the
  voice exists and for the statutory period afterwards.
* Deletion requests purge DB rows, storage objects and derived artefacts, and are logged.
* No cross-region replication of voice data without explicit configuration.

## 8. Verification plan (each becomes a test)

| Req | Test |
|---|---|
| SEC-002 | For every route: request without/with expired token → 401; wrong user's resource → 403/404 — **done**: `tests/security/tokens.test.ts`, `tests/api-tenancy.test.ts` |
| SEC-003 | Two-user matrix: each route × owner/non-owner, asserting no leakage — **done**: `tests/api-tenancy.test.ts`, `tests/db/tenant-isolation.test.ts` |
| SEC-006 | Schema fuzz: oversized arrays, wrong types, extra fields rejected |
| SEC-011 | SSRF payloads (`file://`, `169.254.169.254`, `127.0.0.1`, redirect-to-private) rejected |
| SEC-008 | Attempt to read another user's object without signature → denied; signed URL expires — **done**: `tests/storage.test.ts`, `tests/db/tenant-isolation.test.ts` |
| BIL-002 | Webhook replay → single credit grant; tampered signature → 400 |
| CON-001/2 | Clone without consent → 403; revoke → synthesis blocked |

## 9. Disclosure

Security reports: `security@<domain>` (to be configured before launch). Acknowledgement within 72 h;
no public disclosure before a fix ships. There is currently no bug-bounty programme.

### Private dubbing delivery (migration 0015)
Verified export state is worker-owned. A browser cannot post a verified export, and signed
export URLs require a successful worker job in the same workspace and project with a matching
worker-namespaced object key. Authenticated clients have read-only export table access; storage
policies allow client writes in the media bucket, not the artefacts bucket. Server-side grants
remain required for trusted delivery. Legacy rows without successful worker provenance are not
accepted by the verified-download API. Real hosted storage and deployment configuration must
still be verified before launch.
