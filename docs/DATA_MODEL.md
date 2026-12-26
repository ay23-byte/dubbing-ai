# DATA MODEL

Owner: engineering · Phase 02 · Source of truth: `db/migrations/*.sql` (7 migrations, applied in
filename order). Every statement in this document is executable against those files.

---

## 1. How the schema is installed

```bash
npm run db:migrate            # embedded Postgres (PGlite): no Docker, no credentials
npm run db:migrate:postgres   # DATABASE_URL, e.g. the Supabase session-mode DSN
```

`scripts/db-migrate.mjs` applies each file **once**, inside a transaction, and records
`(filename, sha256, applied_at)` in `schema_migrations`. A file that changed after being applied is a
hard error (`MIGRATION_DRIFT`, exit code 2) unless `--allow-drift` is passed — a deployed schema must
equal the repository, not "something similar". `tests/db/schema.test.ts` runs the same runner against
an empty database and then asserts the result, which is the evidence behind DAT-001.

`0001` also installs a **Supabase-compatible `auth` stub** (`auth.users`, `auth.uid()` reading
`request.jwt.claim.sub`) when the `auth` schema is absent. On Supabase the block is a no-op; on a bare
Postgres the schema installs and RLS can be exercised without a vendor account.

## 2. Entities (25)

| # | Table | Purpose | Tenancy key | Delete behaviour |
|---|---|---|---|---|
| 1 | `profiles` | One row per `auth.users` row, created by `app.handle_new_user` trigger | `id` (self) | cascade from `auth.users` |
| 2 | `workspaces` | Billing + ownership boundary | `id` | soft delete (`deleted_at`) |
| 3 | `workspace_members` | Role per user per workspace | `workspace_id` | cascade |
| 4 | `workspace_invites` | Hashed, expiring, single-use invitations | `workspace_id` | cascade |
| 5 | `projects` | Unit of dubbing work | `workspace_id` | soft delete |
| 6 | `media_assets` | Registered private objects (source, dubbed, consent) | `workspace_id` | soft delete + purge |
| 7 | `dubbing_jobs` | Durable queue | `workspace_id` | cascade |
| 8 | `job_attempts` | One row per worker attempt | via job | cascade |
| 9 | `job_events` | Append-only job timeline | via job | cascade |
| 10 | `transcript_segments` | ASR output: integer ms, word timings, provenance (`source`, `asr_provider`, `asr_model`), speaker label, edit count | via project | cascade |
| 11 | `translation_segments` | MT output per language | via project | cascade |
| 12 | `speakers` | Diarised speakers, ≤1 primary | via project | cascade |
| 13 | `voices` | Preset and cloned voices | owner profile | restrict |
| 14 | `voice_consents` | Consent artefacts, revocable | grantor | restrict |
| 15 | `audio_segments` | Synthesised audio windows, generated `duration_ms` | via project | cascade |
| 16 | `subtitles` | Cue rows per language | via project | cascade |
| 17 | `exports` | Download artefacts | `workspace_id` | soft delete |
| 18 | `subscriptions` | One per workspace, provider-mirrored | `workspace_id` | cascade |
| 19 | `credit_ledger` | Append-only minutes ledger (balance derived) | `workspace_id` | cascade |
| 20 | `usage_events` | Metering per artefact/provider | `workspace_id` | cascade |
| 21 | `processed_webhooks` | `(provider, event_id)` PK → replay-safe payments | — (service role) | retained |
| 22 | `audit_logs` | Append-only privileged-action log | `workspace_id` + actor | retained |
| 23 | `transcription_runs` | One row per recognition attempt: provider, model, language, chunk/segment counts, RTF, VAD, outcome | via project | cascade |
| 24 | `transcript_edits` | Immutable before/after record of every human correction | via segment | cascade |
| 25 | `upload_sessions` | Resumable upload state: declared vs received bytes, expiry, checksum | `workspace_id` | cascade |

Supporting infrastructure tables: `rate_limit_counters` (fixed-window counters) and
`schema_migrations` (runner bookkeeping). Engine-only tables (`dubbing_jobs`, `job_attempts`,
`job_events`, `processed_webhooks`, `rate_limit_counters`) have RLS enabled with **no** policies: no
client role can read them, and the API projects only the fields the UI needs.

## 3. Invariants enforced in the database

| Invariant | Mechanism |
|---|---|
| Exactly one owner per workspace | partial unique index `workspace_members_single_owner (workspace_id) where role='owner'` |
| Owner membership cannot be deleted | trigger `workspace_members_protect_owner` → `42501` |
| Ownership is never granted by a role change or an invite | `app.change_member_role` refuses `'owner'`; `workspace_invites.role` check `<> 'owner'` |
| One pending invite per (workspace, address) | partial unique index on `lower(email)` where pending |
| Invites carry hashes, never tokens | `token_hash` `unique`, 64 hex chars; API hashes a 256-bit random token |
| Consent attestation is all-or-nothing | `projects_consent_consistency` check |
| Object keys are namespaced by workspace | `media_assets_key_namespaced`, `exports_key_namespaced` checks + storage policies |
| Timing is integer milliseconds and monotonic | `start_ms`/`end_ms` checks, `transcript_segments_timing`, `subtitles_timing`, `audio_segments_timing` |
| A transcript is either model output or human text, never both | `transcript_segments_source` check (`asr`/`edited`); an `asr` row keeps its provider and model |
| An edit records when it happened | `transcript_segments_edited_at` check: `source='edited'` ⇒ `edited_at is not null` |
| Word timings are structured | `transcript_segments_words_array` check: `words` is a JSON array |
| A completed upload is complete | `upload_sessions_complete` check: `status='completed'` ⇒ `received_bytes = declared_bytes` |
| Progress never regresses | `upload_sessions_progress` check on `received_bytes`, written with `greatest(...)` |
| A successful run names its engine | `transcription_runs_succeeded` check: `status='succeeded'` ⇒ `provider is not null` |
| Money cannot be edited | `credit_ledger` append-only trigger; balance only via `app.workspace_credit_balance` |
| Audit cannot be rewritten | `audit_logs` append-only trigger |
| Payment events are idempotent | `processed_webhooks` primary key `(provider, event_id)` |

## 4. Ownership model and roles

```
auth.users ──1:1── profiles ──< workspace_members >── workspaces ──< projects ──< artefacts
                                        │                    │
                                        └── workspace_invites└── credit_ledger / subscriptions
```

| Action | viewer | editor | admin | owner |
|---|---|---|---|---|
| Read workspace, projects, subtitles, exports, audit (own) | ✅ | ✅ | ✅ | ✅ |
| Create/update projects, register media, request signed URLs | — | ✅ | ✅ | ✅ |
| Rename workspace, list members, invite, change roles, read audit log | — | — | ✅ | ✅ |
| Delete workspace, transfer ownership, manage billing | — | — | — | ✅ |

Server-side: `server/tenancy.js` (role matrix + `requireMembership` / `requireProjectAccess` /
`requireObjectAccess`) and `db/migrations` policies. Both layers check independently; a bug in one
does not grant access.

## 5. Row-level security

`app` schema helpers are `SECURITY DEFINER` with a pinned `search_path` so a policy never recurses:

| Helper | Meaning |
|---|---|
| `app.current_profile_id()` | `auth.uid()` where the profile is `active` |
| `app.is_workspace_member(uuid)` | caller belongs to the workspace (and it is not deleted) |
| `app.has_workspace_role(uuid, workspace_role[])` | caller's role is in the allowed set |
| `app.has_project_role(bigint, workspace_role[])` | role via `projects.workspace_id` (children) |
| `app.object_workspace(text)` / `app.can_read_object` / `app.can_write_object` | key → workspace → role, for storage |

Policy shape, per table: `select` for members, `insert/update` for editor+, `delete` for admin+
(workspace deletion: owner). `profiles` is self-only; `audit_logs` is insert-by-self and
read-by-admin-or-own-actor; `workspace_invites` is admin-only in every direction, so an address alone
can never enumerate invitations.

## 6. Private storage

Two buckets, always `public = false`: **`media`** (source/dubbed audio & video, thumbnails, consent
recordings) and **`artefacts`** (subtitles, exports). Object layout:

```
<workspace_id>/<project_id>/<kind>/<uuid>.<ext>
```

Anonymous roles have **no** grant and **no** policy on `storage.objects` / `storage.buckets`. Signed
URLs are issued per request by the API (`POST /api/media/signed-url`) after a membership + role check,
with a TTL clamped to 30–900 s (default 300 s) and `Cache-Control: no-store`.

## 7. Transactions the API relies on

`db/migrations/0005_workspace_operations.sql` holds the operations that span several rows, so they
cannot half-succeed:

| Function | Writes |
|---|---|
| `app.create_workspace(actor, name, slug, request_id)` | workspace + owner membership + 15-minute grant + audit |
| `app.create_invite(...)` / `app.accept_invite(actor, token_hash, ...)` | invite row / membership + `accepted_at` + audit (single-use, expiry, address match) |
| `app.change_member_role` / `app.remove_member` | membership + audit; refuses owner edits |
| `app.request_account_deletion(actor, request_id)` | profile → `deletion_requested`, dissenting memberships removed, owned workspaces soft-deleted, media flagged, audit |
| `app.consume_rate_limit(bucket, window, limit)` | atomic counter upsert → `allowed`, `remaining`, `reset_at` |

Each function re-checks the actor's permission itself, takes the caller's uuid explicitly (the service
role has no `auth.uid()`), and pins `search_path`.

## 8. Migration policy

1. Migrations are append-only: fix forward with a new file, never edit an applied one.
2. Every file must be idempotent where PostgreSQL allows it (`if not exists`, `drop ... if exists`),
   so a partially-configured database can be brought up to date rather than needing a reset.
3. No destructive `drop table` / `drop column` in a migration without a documented, dated data
   migration step.
4. RLS is enabled in the same file that creates the table — a table is never "temporarily" open.
5. `npm run db:migrate` runs in CI before the test suite, so a schema that cannot be installed from
   zero fails the build.
