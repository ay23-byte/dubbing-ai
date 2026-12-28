# Data retention and deletion

What is kept, for how long, where, and how it goes away. Written to be checkable against the code rather
than aspirational: every row cites the mechanism that implements it.

## Summary

| Data | Where | Default lifetime | Deleted by |
|---|---|---|---|
| Account and profile | `auth.users`, `profiles` | until deletion is requested | `DELETE /api/account` → retention worker |
| Workspace, projects, jobs | Postgres | until deletion is requested | same |
| Source media, renders, exports | private object store + `media_assets` | until the project is deleted (then purge window) | retention job |
| Transcripts and translations | Postgres | with the project | cascade |
| TTS cache (synthesised takes) | object store + `tts_cache` rows | 30 days, or when the voice is deleted | cache purge |
| Per-job scratch space | worker `/work` | 6 hours after the job reaches a terminal state | `orchestrator/cleanup.py`, run hourly by `dubverse_worker.maintenance` |
| Structured logs | platform log store | 30 days (deployment setting) | platform |
| Audit log | `audit_logs` | 12 months | manual, with a documented reason |
| Usage, credit ledger, invoices, payment events | Postgres | 7 years (financial records) | not deleted on account deletion; anonymised instead |
| Backups (logical dump) | operator storage | 35 days | rotation |
| Provider backups (PITR) | managed Postgres | provider window (7–30 days) | provider |

## Deletion flow

`DELETE /api/account` is a **request**, not an immediate erase, and the response says so:

```json
{ "ok": true, "deletion": { "workspaces_deleted": 2, "memberships_removed": 5, "media_flagged": 41, "retention_days": 30 } }
```

1. The profile is marked immediately; existing sessions stop working on the next request.
2. Workspaces the user owns are soft-deleted; memberships are removed; media rows are flagged
   (`deleted_at`).
3. The retention worker removes objects from storage and then hard-deletes the flagged rows. Storage first,
   rows second: an orphaned object is recoverable, a row pointing at a missing object is not.
4. An audit row records the request, the counts and the actor.

Physical deletion is asynchronous **by design**: an HTTP request cannot delete objects from a bucket, and
pretending it did would leave orphans. The worker is the only component with the storage credentials to do
it. `docs/OPERATIONS.md#storage` describes how to confirm it happened.

### What actually runs (Phase 17.20–17.22)

`python -m dubverse_worker.maintenance` is the job; `deploy/k8s/40-maintenance.yaml` runs it hourly with
`concurrencyPolicy: Forbid`. One run does, in this order:

1. **Work directories** of terminal jobs older than the window (default 6 h).
2. **Expired exports**: object deleted, then the row marked. A crash between the two leaves a row pointing at
   a missing object — the safe direction.
3. **Flagged media** past the grace window (default 30 days): object deleted, then the row.
4. **Deleted accounts** past the window (default 30 days): the account's objects, then its soft-deleted
   workspaces, then the profile (which cascades memberships, projects, jobs and usage).
5. **Rate-limit counters** older than the longest window.

The run is idempotent, exits non-zero if any step reported an error, and writes its report to stdout and to
`maintenance_runs` (operator-only table). The drill that proves it is `scripts/phase17-drills.mjs` step
`retention`; the evidence is `docs/phase17/evidence/DB_DRILLS.json`.

### Three things the deletion path taught us

Executing the erasure workflow for the first time (Phase 17.22) found that it could not finish, for three
independent reasons that are now fixed in `db/migrations/0014_deletion_completes.sql`:

* `workspaces.owner_id` is `on delete restrict`, so a soft-deleted workspace still blocked the profile;
  the job now removes the workspace first.
* `app.keep_workspace_owner()` raised on the cascade delete of the owner membership, so the workspace itself
  could never be removed; the guard now applies only while the workspace exists.
* `audit_logs` and `credit_ledger` are append-only, and their foreign keys are `on delete set null` — the
  referential action was itself an `UPDATE` and was refused. The records now survive with their references
  nulled (pseudonymisation), which is what the financial and audit retention obligations require, and every
  other mutation is still refused.

Consequence worth stating plainly: **audit and ledger rows are not deleted on erasure**. They are
pseudonymised. The record of the erasure itself is in `maintenance_runs` and the operator log. This is a legal
judgement, not an engineering convenience, and it is listed for professional review in
`docs/PHASE_17_REPORT.md` (17.31).

## Why some data survives account deletion

| Data | Why | What happens instead |
|---|---|---|
| Invoices, credit ledger, usage events | tax and accounting obligations; a customer cannot delete a record of money that moved | the row is retained; identifiers are pseudonymised where the law allows, and the profile is not |
| Audit logs | security forensics: "who deleted what, when" is the record that protects the remaining users | retained 12 months, then reviewed |
| Backup copies | a restore must be possible for the whole database | age out of the backup window (35 days for logical dumps) |
| Aggregated metrics | counts and durations, no media, no transcripts | already non-identifying; kept for capacity planning |

This is a *deletion* policy, not a *retention* policy for content: transcripts, translations, audio and video
are all content, and all of them go.

## Retention windows you can configure

| Setting | Default | Effect |
|---|---|---|
| Account deletion purge window | 30 days | time between the request and physical removal |
| Job scratch retention | 24 hours | worker working directories |
| TTS cache | 30 days | synthesised takes, keyed by text + voice + settings |
| Log retention | 30 days | set on the log store, not in the app |
| Backup retention | 35 days | `scripts/db-backup.mjs` outputs |

Shortening the purge window is a data-protection improvement and a support risk: a customer who deleted "by
accident" can be helped inside the window, and cannot after it.

## GDPR-style requests, and what the product actually supports

| Request | Supported | How |
|---|---|---|
| Access / portability | **yes** | `GET /api/account/export` returns one JSON document: profile, workspaces and roles, projects, media listing, jobs, transcripts, translations, subtitles, owned voices and consents, invoices, credit ledger, usage and the caller's own audit trail. Capped per collection (1 000 projects, 5 000 segments, …) and `manifest.truncated` says when a cap was hit. Media bytes are listed by storage key rather than inlined; co-members' identities are excluded by design and the manifest says so. Rate limited to 3 per hour and audited as `account.exported`. |
| Erasure | yes | `DELETE /api/account` as above, with the exceptions listed |
| Rectification | yes | `PATCH /api/account`, editable transcript/translation |
| Restriction of processing | no | not implemented; a workspace can be emptied instead |
| Objection to automated decisions | n/a | the product makes no automated decision with legal effect; quality gates reject output, they do not judge people |

## Where the data physically lives

* Postgres — the deployment's managed instance (region chosen by the operator).
* Object storage — the deployment's private bucket (same region, recommended).
* Worker scratch — ephemeral disk on the worker host.
* Logs — the platform's log store.
* Backups — the operator's storage, encrypted at rest by the storage layer (the dump itself is `0600` JSON).

No data is sent to a third-party AI provider unless the operator configures a hosted provider, in which case
the audio (for ASR/TTS) or text (for MT) of a job is sent to that provider. That is a deployment decision, and
`docs/PROVIDERS.md` lists it as such.
