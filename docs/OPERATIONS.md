# Operations runbook

What to do when something is wrong. Every alert in `deploy/alerts/dubverse.rules.yml` links to a section
here; the anchors in this file are the ones the rules use.

The first thing to open is the health console (`/admin/health`, platform administrators only). It answers,
in one screen: is anything queued and stuck, what failed in the last day, are workers alive, what are we
spending, how much are we storing. The same facts are scraped from `worker:8081/metrics` for Prometheus.

## Signals, and what they mean

| Signal | Healthy | Investigate |
|---|---|---|
| `dubverse_jobs{status="queued"}` | 0–2 at rest | rising while `running` stays 0 |
| `dubverse_queue_oldest_seconds` | < 60 s | > 600 s |
| `dubverse_workers{state="live"}` | ≥ 1 per pool in use | 0 while work is waiting |
| `dubverse_readiness{required="true"}` | all 1 | any 0 for 10 min |
| `dubverse_jobs_failed_24h` | 0–2 | ≥ 5, or a single new error code |
| `dubverse_dead_letters_open` | 0 | ≥ 1 |
| `dubverse_spend_usd{window="24h"}` | within plan | a step change, not a slope |
| `dubverse_storage_bytes` | slow growth | > 10 GiB/day |

## QueueStalled

Jobs are waiting and the oldest has been waiting more than ten minutes.

1. Health console → **Workers**. Are any live? If none, go to [NoLiveWorkers](#noliveworkers).
2. If workers are live but idle, they are refusing to claim. Ask each worker `GET /ready`; the failing check
   names the reason (`ffmpeg`, `asr`, `mt`, `tts`, `database`).
3. Check `dubverse_jobs{status="queued"}` against the pool: a `gpu` job with only CPU workers will wait
   forever. Either deploy a GPU worker or requeue the job onto the CPU pool (see [Redrive](#redrive)).
4. Look for a stuck lease: a worker that died holding a job keeps it until `leased_until` passes. The reaper
   returns it within one lease period; confirm `worker_registry.heartbeat_at` is stale for that worker.

Do **not** delete queued rows. A queued job is a customer's work; if it cannot run, record why.

## NoLiveWorkers

Queued or running work exists and no worker has a heartbeat younger than two minutes.

1. `docker ps` / `kubectl get pods -n dubverse -l app.kubernetes.io/name=dubverse-worker`. Crash looping?
   Read the first 50 lines of its log: a missing model file and a bad `DATABASE_URL` look identical from
   outside and completely different in the log.
2. `GET /ready` on the worker, if it answers at all. A worker that answers `/health` but not `/ready` is
   alive and refusing work — that is the designed behaviour, not a bug.
3. Check the database: `select count(*) from worker_registry where heartbeat_at > now() - interval '2 minutes'`.
   Zero rows means workers cannot reach Postgres (network policy, credential rotation, pool exhaustion).
4. If the host is gone, start a replacement. The queue is durable; no work is lost by a gap.

## Stale worker

A worker's heartbeat is older than two minutes but it is still registered.

* The reaper reclaims its leases once `leased_until` passes; nothing to do if the guest is gone.
* If the process is alive but not heartbeating, it is wedged. `SIGTERM` it: it stops claiming, finishes what
  it holds (up to the grace period) and exits.
* Remove the row only after the leases have been reclaimed (`docker compose restart worker` is enough; the
  registry row is upserted per process id).

## JobFailureRate

Five or more failures in 24 hours, or one repeated new error code.

1. Health console → failures, then `select error_code, error_message, count(*) from dubbing_jobs
   where status in ('failed','dead_letter') and updated_at > now() - interval '24 hours'
   group by 1,2 order by 3 desc;`
2. One code dominating is usually an input problem (`MEDIA_UNREADABLE`, `VIDEO_TOO_LONG`) or a provider
   problem (`PROVIDER_UNAVAILABLE`, `PROVIDER_QUOTA`). A spread of codes right after a deploy is a bad
   deploy: roll back (see `docs/DEPLOYMENT.md` §8).
3. Customer-visible failures should produce a support note. Do not silently retry a permanent error — the
   pipeline already distinguishes retryable from permanent.

## DeadLettersOpen

One or more jobs exhausted their attempts and are sitting in `dead_letters`. A customer is waiting.

1. Read the row: `select job_id, stage, attempts, error_code, error_message, created_at from dead_letters
   where redriven_at is null order by created_at;`
2. Fix the cause (quota, model file, malformed media, a bug with a fix deployed).
3. Redrive: `POST /api/admin/jobs/<id>/redrive` (admin token) or
   `update dubbing_jobs set status='queued', attempts=0, next_attempt_at=now() where id = '<id>'` plus
   `update dead_letters set redriven_at = now() where job_id = '<id>'`. The `dead_letters` row is kept as
   history; never delete it.

### Redrive

Redriving resets attempts and returns the job to the queue. It is idempotent at the queue level (the job row
keeps its stages, so completed steps are not repeated and not re-charged). Redrive only after the cause is
fixed; a redrive that fails again produces a second dead letter and burns another attempt budget.

## ProviderUnavailable

A required readiness check has failed on every worker for ten minutes.

| Check | Usual cause | Fix |
|---|---|---|
| `database` | pool exhausted, credential rotated, network policy | check `pg_stat_activity`, rotate the secret, re-apply the policy |
| `ffmpeg` | binary missing from the image | rebuild the image; PyAV fallback is reported in the detail |
| `asr` / `mt` / `tts` | missing model file, unset provider, revoked API key | mount the model directory, set the provider, rotate the key |
| `provider_separation` | optional capability | leave it: jobs that need separation stay queued with a reason |

The worker refusing to claim is the **correct** behaviour: a missing model must never produce a silent
passthrough or a placeholder audio track.

## Spend

`MONTHLY_SPEND_CAP_USD=0` means no cap. Before enabling a hosted provider, set the cap and check the cost
monitor (`/api/admin/usage`, 24-hour window by kind and provider).

* A step change in spend is a retry loop or a misconfigured provider, not growth.
* The cap is enforced when a job is accepted; it does not stop a job already running.
* `ProviderSpendSurge` (> $5/hour) exists because a retry loop can burn a month's budget in an afternoon.

## Billing will not sell

A customer cannot check out, or the console says `sandbox price id(s) remaining`.

1. Open `/admin/health` and read `billing`: `live_ready`, `placeholders` and `required_variables`. The
   variables named are exactly the ones to set.
2. Run `node scripts/check-billing-config.mjs` on the host (offline; no database needed). It prints every item,
   its resolved price id and where that id came from — `env` or the migration seed.
3. With `BILLING_MODE=live` and a placeholder still in place, checkout answers `503 PRICE_NOT_CONFIGURED` and
   creates **no** session. That is the guard working, not an outage: set `STRIPE_PRICE_<CODE>` to the dashboard's
   `price_…` id and restart the API.
4. A `500 PRICE_CONFIG_INVALID` names the variable whose value is not a price id (a product id, a typo, a
   truncated paste). Fix the value; do not "work around" it.

Setting `BILLING_MODE=live` also requires `BILLING_LIVE_APPROVED=true` and a configured webhook secret; the
configuration is validated per request, so a half-configured deployment fails loudly rather than charging nobody.

## A data-subject export request

`GET /api/account/export` is self-service and needs no operator. If someone asks you to produce it for them, do
not: the endpoint is scoped to the caller's token by design, and an operator-side copy is a database read under
audit, not a product feature.

* The export writes an `account.exported` audit row with the row counts — that is your evidence that it was
  served, when, and how much it contained.
* Three exports per hour per user; a fourth answers `429 RATE_LIMITED`. If the person is in a hurry, they can
  wait, or you can tell them the exact figure in `manifest.row_counts` from the audit row.
* `X-Export-Truncated: true` means a collection hit its cap and the document is partial. Say so rather than
  implying completeness; the caps are listed in `manifest.limits`.
* A profile with a pending deletion request is refused. Do not re-enable it to satisfy an export request:
  deletion and access are the same right, exercised in that order.

## Storage

`dubverse_storage_bytes` counts live `media_assets` rows — the same source of truth retention uses.

* Growth without uploads means the retention purge is not running. Check the worker log for
  `retention.purged`; the job runs on the maintenance pool.
* Deleting a project flags media; the object is removed asynchronously. A cancelled deletion is a bug —
  report it, do not "clean up" the bucket by hand.
* Bucket lifecycle rules are a backstop, never the primary mechanism: a lifecycle rule cannot tell a
  deleted object from an active one.

## Scrape

`WorkerMetricsMissing` means Prometheus cannot reach a worker.

1. `curl http://<worker>:8081/metrics` from the Prometheus pod.
2. A 503 with `dubverse_metrics_unavailable` is deliberate: the worker could not read the database, and a
   zero would have looked healthy. Fix the database path, not the scrape.
3. If the worker is behind a network policy, allow the monitoring namespace only (that is what
   `deploy/k8s/30-edge.yaml` does).

## Restore

Two paths; know which one you are on.

**Point-in-time (preferred).** Provider console → restore to a timestamp → new instance → repoint
`DATABASE_URL` → restart the API and workers. This is the only path that recovers to an arbitrary minute.

**Logical dump (`scripts/db-backup.mjs`).**

```bash
npm run db:restore -- --in /backups/2026-12-26T02.json --target=postgres --yes-really --verify
```

The restore checks the sha256 manifest first, inserts in one transaction, and refuses to overwrite existing
rows. Storage objects are **not** in the dump: restore the bucket from the provider's backup, then re-run
the retention job to reconcile `media_assets` against the bucket. Rehearse this quarterly — the drill is
`tests/backup-restore.test.ts` for the database half, and a real bucket copy for the other half.

## Kill switches

Four environment variables, each refusing **writes** and leaving reads open. The API evaluates them before
authentication, so a switch can be pulled when the identity provider itself is the problem. Each refusal is a
`503 KILL_SWITCH_ACTIVE` naming the variable, and every switch is exported as `dubverse_kill_switch{scope}` so
the dashboard shows the cause next to the errors it produces.

| Switch | Refuses | Use when |
|---|---|---|
| `KILL_SWITCH_WRITES=true` | every non-GET request | the database is in doubt, or a migration went wrong |
| `KILL_SWITCH_JOBS=true` | new dubbing jobs (running ones finish) | provider outage, runaway spend, provider quota exhausted |
| `KILL_SWITCH_UPLOADS=true` | new uploads (existing media still served) | storage provider incident, suspected abuse |
| `KILL_SWITCH_BILLING=true` | checkout and plan changes (webhooks still apply entitlements) | a pricing or webhook defect |

Procedure:

1. Set the variable in the deployment's secret/config store and restart the API (the switch is read at boot).
2. Confirm: `curl -s -X POST https://api.example.com/api/projects` → `503` with `"scope":"jobs"`, and
   `curl -s https://api.example.com/api/health` → `200`.
3. Confirm the gauge: `curl -s -H "Authorization: Bearer $METRICS_TOKEN" https://api.example.com/api/metrics | grep kill_switch`.
4. Fix the underlying problem. Re-open deliberately, and say so in the incident log — a switch nobody turns
   off becomes the outage.

## Metrics endpoint

`GET /api/metrics` returns Prometheus text (`text/plain; version=0.0.4`).

* Requires `Authorization: Bearer $METRICS_TOKEN`. **Without `METRICS_TOKEN` configured the route answers 404**
  — it cannot be exposed by omission.
* If the operational queries fail, the scrape still returns 200 with `dubverse_metrics_degraded 1` rather than
  500, because a 500 makes the whole target `up == 0` and hides the facts that still work.
* Series: `dubverse_api_requests_total`, `dubverse_api_request_seconds_sum`,
  `dubverse_api_request_duration_seconds` (histogram), `dubverse_api_jobs{status}`,
  `dubverse_api_queue_oldest_seconds`, `dubverse_api_queue_stuck_jobs`, `dubverse_api_dead_letters_open`,
  `dubverse_api_jobs_failed_24h`, `dubverse_api_workers_{registered,live,stale}`,
  `dubverse_api_spend_24h_usd`, `dubverse_api_storage_bytes`, `dubverse_kill_switch{scope}`,
  `dubverse_build_info` (profile, auth mode, billing mode, whether live money can move).
* The API's gauges are prefixed `dubverse_api_` on purpose: the worker already exports `dubverse_jobs{status}`
  and `dubverse_queue_oldest_seconds`, and two targets exporting the same series makes a rule double-count.

## Retention job

`python -m dubverse_worker.maintenance` — hourly CronJob (`deploy/k8s/40-maintenance.yaml`), idempotent,
non-zero exit on failure, JSON report. Run it by hand during an incident:

```bash
kubectl create job --from=cronjob/dubverse-maintenance maintenance-manual -n dubverse
kubectl logs -n dubverse job/maintenance-manual | tail -40
```

A run that removes nothing is normal. A run that *fails* is not: check the object-store credentials first,
then `maintenance_runs` in Postgres for the last successful report. Retention windows and their semantics are
in `docs/DATA_RETENTION.md`.

## Rollback

```bash
node scripts/deploy-rollback.mjs --plan            # prints the six-step plan for the current tree
node scripts/deploy-rollback.mjs --plan --to v1.4.0
```

The application rolls back by image tag. **The database does not roll back**: `db/migrations` has no `down`
files by design, because a reverse migration assumes nobody wrote data in between. Rolling the schema back
means restoring the last verified backup, which loses every write after it — so the plan's second step is
always a pre-rollback dump. The executable half is
`node scripts/deploy-rollback.mjs --drill --backup <file>`, which restores that dump into a fresh database and
reads it with the API's own ops query (`docs/phase17/evidence/ROLLBACK.json`).

## Load and capacity

`node scripts/load-test.mjs --duration 20 --concurrency 50` measures the API edge against a real database:
latency distribution, error rate, and the atomicity of the rate limiter. Thresholds are declared in the script
before the run. On this 2-vCPU host: 41 988 requests in 20 s, p50 15.9 ms, p95 60.0 ms, p99 87.9 ms, 0 errors,
limiter exact under 20-way concurrency. Routes that depend on Supabase are measured separately and excluded
from the verdict — a missing dependency is not API capacity.

## Routine checks

| Cadence | Check |
|---|---|
| daily | health console: queue, failures, dead letters, spend |
| weekly | storage growth vs plan; backup file exists and its manifest matches; worker image digest unchanged since deploy |
| monthly | restore drill; `pip-audit` and `npm audit`; licence inventory (`npm run licenses`); rotate provider keys |
| quarterly | full restore rehearsal including bucket; review alert thresholds against real incidents |
