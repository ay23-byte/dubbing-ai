"""The durable state of the pipeline: jobs, stage checkpoints, worker heartbeats, dead letters, money.

Everything the orchestrator needs to survive a crash lives here, and every rule lives in SQL rather than in
Python, because the database is the only component that is still there after the worker dies:

* a claim is `FOR UPDATE SKIP LOCKED` **and** respects `next_attempt_at`, the pool and the worker's
  capabilities, so a CPU worker never takes a GPU job and a backed-off job is not retried early;
* a heartbeat renews the lease, so a slow render is not reclaimed while it is demonstrably alive;
* an expired lease is only reclaimed when the heartbeat is stale too;
* a stage is finished at most once: `job_stages` has a unique `(job_id, stage)` and the update is a
  compare-and-set on `status`, which is what makes a resumed run idempotent;
* a charge is written once per job: `credit_ledger_job_once` (migration 0004) refuses the second row.

SQL is kept in module constants so the invariants can be reviewed and unit-tested without a server
(`tests/test_orchestrator_store.py`).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

#: Claim: one job at a time, no contention, no early retry, no wrong pool, no missing capability.
CLAIM_SQL = """
WITH candidate AS (
    SELECT id
      FROM dubbing_jobs
     WHERE status = 'queued'
       AND attempts < max_attempts
       AND next_attempt_at <= now()
       AND (leased_until IS NULL OR leased_until < now())
       AND (pool = 'any' OR pool = ANY(%(pools)s))
       AND required_capabilities <@ %(capabilities)s
     ORDER BY priority DESC, next_attempt_at, created_at
     FOR UPDATE SKIP LOCKED
     LIMIT 1
)
UPDATE dubbing_jobs AS job
   SET status = 'running',
       worker_id = %(worker_id)s,
       attempts = job.attempts + 1,
       leased_until = now() + make_interval(secs => %(lease_seconds)s),
       heartbeat_at = now(),
       stage_started_at = now(),
       updated_at = now()
  FROM candidate
 WHERE job.id = candidate.id
RETURNING job.id, job.project_id, job.workspace_id, job.kind, job.attempts, job.max_attempts,
          job.payload, job.stage, job.correlation_id, job.pool, job.priority;
"""

#: Heartbeat: renew the lease of the jobs this worker still holds. Returns how many it renewed, which is how
#: a worker discovers that its job was cancelled or reclaimed while it was busy.
HEARTBEAT_SQL = """
UPDATE dubbing_jobs
   SET heartbeat_at = now(),
       leased_until = now() + make_interval(secs => %(lease_seconds)s),
       updated_at = now()
 WHERE worker_id = %(worker_id)s AND status = 'running'
RETURNING id, cancel_requested_at, pause_requested_at;
"""

#: Reaper: a job whose lease expired *and* whose heartbeat went stale is abandoned. It goes back to the queue
#: with backoff, or to the dead-letter shelf when the attempts are spent.
REAP_SQL = """
WITH stale AS (
    SELECT id
      FROM dubbing_jobs
     WHERE status = 'running'
       AND leased_until < now()
       AND coalesce(heartbeat_at, updated_at) < now() - make_interval(secs => %(stale_seconds)s)
       FOR UPDATE SKIP LOCKED
)
UPDATE dubbing_jobs AS job
   SET status = CASE WHEN job.attempts >= job.max_attempts THEN 'dead_letter' ELSE 'queued' END,
       leased_until = NULL,
       worker_id = NULL,
       dead_letter_at = CASE WHEN job.attempts >= job.max_attempts THEN now() ELSE job.dead_letter_at END,
       next_attempt_at = CASE WHEN job.attempts >= job.max_attempts THEN job.next_attempt_at ELSE
                              now() + make_interval(secs => %(base_seconds)s) END,
       error_code = coalesce(job.error_code, 'LEASE_EXPIRED'),
       error_message = coalesce(job.error_message, 'the worker holding this job stopped heartbeating'),
       updated_at = now()
  FROM stale
 WHERE job.id = stale.id
RETURNING job.id, job.status;
"""

#: Compare-and-set stage completion: the second writer gets no row, so a resumed run cannot double-count a
#: stage or overwrite its checkpoint with a re-run's output.
STAGE_START_SQL = """
INSERT INTO job_stages (job_id, stage, position, status, attempt, started_at)
VALUES (%(job_id)s, %(stage)s, %(position)s, 'running', %(attempt)s, now())
ON CONFLICT (job_id, stage) DO UPDATE
   SET status = 'running',
       attempt = greatest(job_stages.attempt, EXCLUDED.attempt),
       started_at = coalesce(job_stages.started_at, now()),
       finished_at = NULL,
       error_code = NULL,
       error_message = NULL,
       updated_at = now()
 WHERE job_stages.status <> 'succeeded'
RETURNING id, attempt, started_at;
"""

STAGE_FINISH_SQL = """
UPDATE job_stages
   SET status = %(status)s,
       progress = %(progress)s,
       output = %(output)s::jsonb,
       metrics = %(metrics)s::jsonb,
       error_code = %(error_code)s,
       error_message = %(error_message)s,
       finished_at = now(),
       updated_at = now()
 WHERE job_id = %(job_id)s AND stage = %(stage)s AND status <> 'succeeded'
RETURNING id, status;
"""

STAGE_PROGRESS_SQL = """
UPDATE job_stages
   SET progress = %(progress)s, updated_at = now()
 WHERE job_id = %(job_id)s AND stage = %(stage)s
RETURNING id;
"""

JOB_PROGRESS_SQL = """
UPDATE dubbing_jobs AS job
   SET stage = %(stage)s,
       progress = %(progress)s,
       stage_started_at = CASE WHEN job.stage IS DISTINCT FROM %(stage)s THEN now() ELSE job.stage_started_at END,
       heartbeat_at = now(),
       leased_until = now() + make_interval(secs => %(lease_seconds)s),
       updated_at = now()
 WHERE id = %(job_id)s AND worker_id = %(worker_id)s AND status = 'running'
RETURNING id;
"""

#: Failure with exponential backoff, or the dead-letter shelf when the attempts are spent.
FAIL_SQL = """
UPDATE dubbing_jobs
   SET status = CASE WHEN attempts >= max_attempts THEN 'dead_letter' ELSE 'queued' END,
       leased_until = NULL,
       worker_id = NULL,
       stage = %(stage)s,
       error_code = %(error_code)s,
       error_message = %(error_message)s,
       dead_letter_at = CASE WHEN attempts >= max_attempts THEN now() ELSE dead_letter_at END,
       next_attempt_at = CASE WHEN attempts >= max_attempts THEN next_attempt_at ELSE
           now() + make_interval(secs => least(%(cap_seconds)s, %(base_seconds)s * power(2, greatest(attempts - 1, 0)))
                                        * (0.5 + random() * 0.5)) END,
       updated_at = now()
 WHERE id = %(job_id)s
RETURNING id, status, attempts, next_attempt_at;
"""

#: Release: the deployment cannot run a stage at all. The job goes back to the queue **without** consuming a
#: retry, because nothing was attempted and no provider was called (the rule the worker has followed since
#: Phase 01). `next_attempt_at` is pushed out so a fleet of unconfigured workers does not spin.
RELEASE_SQL = """
UPDATE dubbing_jobs
   SET status = 'queued',
       stage = %(stage)s,
       leased_until = NULL,
       worker_id = NULL,
       error_code = %(error_code)s,
       error_message = %(error_message)s,
       next_attempt_at = now() + make_interval(secs => %(retry_seconds)s),
       attempts = GREATEST(attempts - 1, 0),
       updated_at = now()
 WHERE id = %(job_id)s
RETURNING id, status, attempts;
"""

COMPLETE_SQL = """
UPDATE dubbing_jobs
   SET status = 'succeeded', progress = 100, stage = 'completed',
       leased_until = NULL, worker_id = NULL,
       error_code = NULL, error_message = NULL,
       metrics = %(metrics)s::jsonb,
       finished_at = now(), updated_at = now()
 WHERE id = %(job_id)s AND status = 'running'
RETURNING id;
"""

CANCEL_SQL = """
UPDATE dubbing_jobs
   SET status = 'cancelled', leased_until = NULL, worker_id = NULL,
       error_code = coalesce(error_code, 'CANCELLED'),
       error_message = coalesce(error_message, 'cancelled by the customer'),
       finished_at = now(), updated_at = now()
 WHERE id = %(job_id)s AND status IN ('queued', 'running', 'paused')
RETURNING id, status;
"""

PAUSE_SQL = """
UPDATE dubbing_jobs
   SET status = 'paused', leased_until = NULL, worker_id = NULL,
       paused_at = now(), updated_at = now()
 WHERE id = %(job_id)s AND status IN ('queued', 'running')
RETURNING id, status, stage;
"""

RESUME_SQL = """
UPDATE dubbing_jobs
   SET status = 'queued', paused_at = NULL, pause_requested_at = NULL,
       next_attempt_at = now(), updated_at = now()
 WHERE id = %(job_id)s AND status = 'paused'
RETURNING id, status;
"""

DEAD_LETTER_SQL = """
INSERT INTO dead_letters (job_id, stage, attempts, error_code, error_message, payload)
SELECT id, coalesce(stage, 'unknown'), attempts, coalesce(error_code, 'UNKNOWN'), error_message, payload
  FROM dubbing_jobs
 WHERE id = %(job_id)s AND status = 'dead_letter'
ON CONFLICT (job_id) DO UPDATE
   SET attempts = EXCLUDED.attempts, error_code = EXCLUDED.error_code, error_message = EXCLUDED.error_message
RETURNING id;
"""

REDRIVE_SQL = """
WITH revived AS (
    UPDATE dubbing_jobs
       SET status = 'queued', attempts = 0, next_attempt_at = now(), leased_until = NULL,
           worker_id = NULL, dead_letter_at = NULL, error_code = NULL, error_message = NULL,
           updated_at = now()
     WHERE id = %(job_id)s AND status = 'dead_letter'
     RETURNING id
)
UPDATE dead_letters SET redriven_at = now()
 WHERE job_id IN (SELECT id FROM revived)
RETURNING job_id;
"""

ENQUEUE_SQL = """
INSERT INTO dubbing_jobs
    (workspace_id, project_id, created_by, kind, correlation_id, payload, pool, priority,
     required_capabilities, max_attempts, idempotency_key, next_attempt_at)
VALUES (%(workspace_id)s, %(project_id)s, %(created_by)s, %(kind)s, %(correlation_id)s, %(payload)s::jsonb,
        %(pool)s, %(priority)s, %(capabilities)s, %(max_attempts)s, %(idempotency_key)s, now())
ON CONFLICT (workspace_id, idempotency_key) WHERE idempotency_key IS NOT NULL DO NOTHING
RETURNING id, status;
"""

FIND_BY_KEY_SQL = """
SELECT id, status, attempts, created_at FROM dubbing_jobs
 WHERE workspace_id = %(workspace_id)s AND idempotency_key = %(idempotency_key)s;
"""

#: Money moves through the same SQL functions the API uses (migration 0013), never through a bare
#: insert: `app.reserve_credits` refuses a job the workspace cannot pay for and takes an advisory lock,
#: so two workers racing for the last minutes cannot both be admitted. `created` distinguishes a new
#: hold from a replay, which is what the duplicate-request test asserts.
RESERVE_SQL = """
SELECT reserved, balance_after, created
  FROM app.reserve_credits(%(workspace_id)s::uuid, %(job_id)s, %(minutes)s::numeric, %(note)s);
"""

#: Settlement releases the hold and charges the measured amount in one transaction. `settled` is false
#: on a replay, so a retried settle cannot charge twice.
SETTLE_SQL = """
SELECT charged, balance_after, settled
  FROM app.settle_credits(%(workspace_id)s::uuid, %(job_id)s, %(minutes)s::numeric, %(note)s);
"""

REFUND_SQL = """
SELECT released, balance_after, released_now
  FROM app.release_credits(%(workspace_id)s::uuid, %(job_id)s, %(note)s);
"""

REGISTER_WORKER_SQL = """
INSERT INTO worker_registry
    (worker_id, pool, hostname, pid, version, capabilities, concurrency, status, heartbeat_at, started_at)
VALUES (%(worker_id)s, %(pool)s, %(hostname)s, %(pid)s, %(version)s, %(capabilities)s, %(concurrency)s,
        'running', now(), now())
ON CONFLICT (worker_id) DO UPDATE
   SET pool = EXCLUDED.pool, hostname = EXCLUDED.hostname, pid = EXCLUDED.pid, version = EXCLUDED.version,
       capabilities = EXCLUDED.capabilities, concurrency = EXCLUDED.concurrency, status = 'running',
       heartbeat_at = now(), stopped_at = NULL
RETURNING worker_id;
"""

WORKER_HEARTBEAT_SQL = """
UPDATE worker_registry
   SET heartbeat_at = now(), status = CASE WHEN status = 'dead' THEN 'running' ELSE status END
 WHERE worker_id = %(worker_id)s
RETURNING worker_id, heartbeat_at;
"""

WORKER_STOP_SQL = """
UPDATE worker_registry
   SET status = %(status)s, stopped_at = now(), heartbeat_at = now(),
       jobs_completed = jobs_completed + %(completed)s,
       jobs_failed = jobs_failed + %(failed)s,
       cpu_seconds = cpu_seconds + %(cpu_seconds)s
 WHERE worker_id = %(worker_id)s
RETURNING worker_id;
"""

MARK_DEAD_WORKERS_SQL = """
UPDATE worker_registry
   SET status = 'dead'
 WHERE status <> 'dead' AND heartbeat_at < now() - make_interval(secs => %(stale_seconds)s)
RETURNING worker_id;
"""

EVENT_SQL = """
INSERT INTO job_events (job_id, correlation_id, stage, level, message, data)
VALUES (%(job_id)s, %(correlation_id)s, %(stage)s, %(level)s, %(message)s, %(data)s::jsonb)
RETURNING id, created_at;
"""

STAGES_SQL = """
SELECT stage, position, status, attempt, progress, output, metrics, error_code, error_message
  FROM job_stages WHERE job_id = %(job_id)s ORDER BY position;
"""

JOB_SQL = """
SELECT id, workspace_id, project_id, kind, status, stage, progress, attempts, max_attempts, pool, priority,
       payload, error_code, error_message, metrics, created_at, updated_at, finished_at, next_attempt_at,
       heartbeat_at, cancel_requested_at, pause_requested_at, paused_at, dead_letter_at
  FROM dubbing_jobs WHERE id = %(job_id)s;
"""

REQUEST_CANCEL_SQL = """
UPDATE dubbing_jobs
   SET cancel_requested_at = now(), updated_at = now()
 WHERE id = %(job_id)s AND status IN ('queued', 'running', 'paused')
RETURNING id, status, cancel_requested_at;
"""

REQUEST_PAUSE_SQL = """
UPDATE dubbing_jobs
   SET pause_requested_at = now(), updated_at = now()
 WHERE id = %(job_id)s AND status IN ('queued', 'running')
RETURNING id, status, pause_requested_at;
"""

#: Temporary-file cleanup: work directories belonging to jobs that reached a terminal state long enough ago
#: that nothing is going to read them again.
CLEANABLE_JOBS_SQL = """
SELECT id FROM dubbing_jobs
 WHERE status IN ('succeeded', 'failed', 'cancelled', 'dead_letter')
   AND coalesce(finished_at, updated_at) < now() - make_interval(secs => %(older_than_seconds)s);
"""

#: Storage lifecycle: artefact rows whose expiry has passed are the ones whose objects may be removed.
EXPIRED_EXPORTS_SQL = """
SELECT id, bucket, object_key FROM exports
 WHERE deleted_at IS NULL AND expires_at < now()
 LIMIT %(limit)s;
"""


#: Retention: media rows a deletion flagged, once the grace window has passed (migration 0005 / 0006).
FLAGGED_MEDIA_SQL = """
SELECT id, bucket, object_key, project_id
  FROM media_assets
 WHERE deleted_at IS NOT NULL AND deleted_at < now() - make_interval(days => %(grace_days)s)
 ORDER BY deleted_at
 LIMIT %(limit)s;
"""

#: Retention: accounts soft-deleted past the window. `deletion_requested` is not enough — only an account
#: that has actually been marked deleted is purged, so an export-in-progress request cannot be raced.
PURGEABLE_PROFILES_SQL = """
SELECT id FROM profiles
 WHERE status = 'deleted'
   AND coalesce(deleted_at, updated_at) < now() - make_interval(days => %(older_than_days)s)
 ORDER BY coalesce(deleted_at, updated_at)
 LIMIT %(limit)s;
"""

MEDIA_FOR_PROFILE_SQL = """
SELECT id, bucket, object_key FROM media_assets WHERE created_by = %(profile_id)s;
"""


@dataclass
class JobSnapshot:
    """A job as the database sees it, used by the runner and the harness."""

    id: str
    status: str
    stage: str | None
    progress: int
    attempts: int
    max_attempts: int
    pool: str
    payload: dict[str, Any] = field(default_factory=dict)
    error_code: str | None = None
    metrics: dict[str, Any] | None = None

    @property
    def terminal(self) -> bool:
        return self.status in ("succeeded", "failed", "cancelled", "dead_letter")


class PipelineStore:
    """psycopg-backed durable state. One short-lived connection per call keeps the worker stateless."""

    def __init__(self, dsn: str, *, connect=None) -> None:
        self.dsn = dsn
        self._connect = connect or self._default_connect

    @staticmethod
    def _default_connect(dsn: str):
        import psycopg  # lazily imported so unit tests need no driver
        from psycopg.rows import dict_row

        return psycopg.connect(dsn, connect_timeout=10, row_factory=dict_row)

    # ---------------------------------------------------------------- plumbing
    def _one(self, sql: str, params: dict) -> dict | None:
        with self._connect(self.dsn) as connection, connection.cursor() as cursor:
            cursor.execute(sql, params)
            row = cursor.fetchone() if cursor.description else None
            connection.commit()
            return row

    def _all(self, sql: str, params: dict) -> list[dict]:
        with self._connect(self.dsn) as connection, connection.cursor() as cursor:
            cursor.execute(sql, params)
            rows = cursor.fetchall() if cursor.description else []
            connection.commit()
            return list(rows)

    @staticmethod
    def _json(value: Any) -> str:
        return json.dumps(value, default=str)

    # ---------------------------------------------------------------- workers
    def register_worker(
        self,
        *,
        worker_id: str,
        pool: str,
        hostname: str,
        pid: int,
        version: str,
        capabilities: list[str],
        concurrency: int,
    ) -> dict:
        return (
            self._one(
                REGISTER_WORKER_SQL,
                {
                    "worker_id": worker_id,
                    "pool": pool,
                    "hostname": hostname,
                    "pid": pid,
                    "version": version,
                    "capabilities": list(capabilities),
                    "concurrency": concurrency,
                },
            )
            or {}
        )

    def worker_heartbeat(self, worker_id: str) -> dict | None:
        return self._one(WORKER_HEARTBEAT_SQL, {"worker_id": worker_id})

    def worker_stop(
        self, worker_id: str, *, status: str, completed: int, failed: int, cpu_seconds: float
    ) -> dict | None:
        return self._one(
            WORKER_STOP_SQL,
            {
                "worker_id": worker_id,
                "status": status,
                "completed": completed,
                "failed": failed,
                "cpu_seconds": cpu_seconds,
            },
        )

    def heartbeat_jobs(self, worker_id: str, *, lease_seconds: int) -> list[dict]:
        return self._all(HEARTBEAT_SQL, {"worker_id": worker_id, "lease_seconds": lease_seconds})

    def mark_dead_workers(self, *, stale_seconds: int) -> list[dict]:
        return self._all(MARK_DEAD_WORKERS_SQL, {"stale_seconds": stale_seconds})

    # ---------------------------------------------------------------- queue
    def enqueue(
        self,
        *,
        workspace_id: str,
        project_id: int,
        created_by: str | None,
        kind: str,
        correlation_id: str,
        payload: dict,
        pool: str,
        priority: int,
        capabilities: list[str],
        max_attempts: int,
        idempotency_key: str | None,
    ) -> tuple[dict, bool]:
        """Insert a job, or return the one that already exists for this idempotency key."""
        row = self._one(
            ENQUEUE_SQL,
            {
                "workspace_id": workspace_id,
                "project_id": project_id,
                "created_by": created_by,
                "kind": kind,
                "correlation_id": correlation_id,
                "payload": self._json(payload),
                "pool": pool,
                "priority": priority,
                "capabilities": list(capabilities),
                "max_attempts": max_attempts,
                "idempotency_key": idempotency_key,
            },
        )
        if row:
            return row, True
        existing = self._one(FIND_BY_KEY_SQL, {"workspace_id": workspace_id, "idempotency_key": idempotency_key})
        if not existing:
            raise RuntimeError("enqueue conflicted but no job carries that idempotency key")
        return existing, False

    def claim(self, *, worker_id: str, pools: list[str], capabilities: list[str], lease_seconds: int) -> dict | None:
        return self._one(
            CLAIM_SQL,
            {
                "worker_id": worker_id,
                "pools": list(pools),
                "capabilities": list(capabilities),
                "lease_seconds": lease_seconds,
            },
        )

    def reap_expired(self, *, stale_seconds: int, base_seconds: float) -> list[dict]:
        return self._all(REAP_SQL, {"stale_seconds": stale_seconds, "base_seconds": base_seconds})

    # ---------------------------------------------------------------- stages
    def stage_start(self, *, job_id: str, stage: str, position: int, attempt: int) -> dict | None:
        return self._one(STAGE_START_SQL, {"job_id": job_id, "stage": stage, "position": position, "attempt": attempt})

    def stage_finish(
        self,
        *,
        job_id: str,
        stage: str,
        status: str,
        progress: int,
        output: dict | None,
        metrics: dict | None,
        error_code: str | None,
        error_message: str | None,
    ) -> dict | None:
        return self._one(
            STAGE_FINISH_SQL,
            {
                "job_id": job_id,
                "stage": stage,
                "status": status,
                "progress": progress,
                "output": self._json(output) if output is not None else None,
                "metrics": self._json(metrics) if metrics is not None else None,
                "error_code": error_code,
                "error_message": (error_message or None) and error_message[:1000],
            },
        )

    def stage_progress(self, *, job_id: str, stage: str, progress: int) -> dict | None:
        return self._one(STAGE_PROGRESS_SQL, {"job_id": job_id, "stage": stage, "progress": progress})

    def stages(self, job_id: str) -> list[dict]:
        return self._all(STAGES_SQL, {"job_id": job_id})

    def job(self, job_id: str) -> dict | None:
        return self._one(JOB_SQL, {"job_id": job_id})

    def job_progress(
        self, *, job_id: str, worker_id: str, stage: str, progress: int, lease_seconds: int
    ) -> dict | None:
        return self._one(
            JOB_PROGRESS_SQL,
            {
                "job_id": job_id,
                "worker_id": worker_id,
                "stage": stage,
                "progress": max(0, min(100, int(progress))),
                "lease_seconds": lease_seconds,
            },
        )

    def complete(self, *, job_id: str, metrics: dict) -> dict | None:
        return self._one(COMPLETE_SQL, {"job_id": job_id, "metrics": self._json(metrics)})

    def fail(
        self,
        *,
        job_id: str,
        stage: str,
        error_code: str,
        error_message: str,
        base_seconds: float,
        cap_seconds: float,
    ) -> dict | None:
        return self._one(
            FAIL_SQL,
            {
                "job_id": job_id,
                "stage": stage,
                "error_code": error_code,
                "error_message": error_message[:1000],
                "base_seconds": base_seconds,
                "cap_seconds": cap_seconds,
            },
        )

    def release(
        self, *, job_id: str, stage: str, error_code: str, error_message: str, retry_seconds: float
    ) -> dict | None:
        return self._one(
            RELEASE_SQL,
            {
                "job_id": job_id,
                "stage": stage,
                "error_code": error_code,
                "error_message": error_message[:1000],
                "retry_seconds": retry_seconds,
            },
        )

    def dead_letter(self, job_id: str) -> dict | None:
        return self._one(DEAD_LETTER_SQL, {"job_id": job_id})

    def redrive(self, job_id: str) -> dict | None:
        return self._one(REDRIVE_SQL, {"job_id": job_id})

    def cancel(self, job_id: str) -> dict | None:
        return self._one(CANCEL_SQL, {"job_id": job_id})

    def pause(self, job_id: str) -> dict | None:
        return self._one(PAUSE_SQL, {"job_id": job_id})

    def resume(self, job_id: str) -> dict | None:
        return self._one(RESUME_SQL, {"job_id": job_id})

    def request_cancel(self, job_id: str) -> dict | None:
        return self._one(REQUEST_CANCEL_SQL, {"job_id": job_id})

    def request_pause(self, job_id: str) -> dict | None:
        return self._one(REQUEST_PAUSE_SQL, {"job_id": job_id})

    # ---------------------------------------------------------------- money
    def reserve_charge(self, *, workspace_id: str, job_id: str, minutes: float, note: str = "") -> bool:
        """Reserve credits for a job. Returns True only when this call created the reservation."""
        row = self._one(
            RESERVE_SQL,
            {"workspace_id": workspace_id, "job_id": job_id, "minutes": minutes, "note": note or None},
        )
        return bool(row and row.get("created"))

    def settle_charge(self, *, workspace_id: str, job_id: str, minutes: float, note: str = "") -> bool:
        """Release the reservation and charge the real amount. True only when this call charged."""
        row = self._one(
            SETTLE_SQL,
            {"workspace_id": workspace_id, "job_id": job_id, "minutes": minutes, "note": note or None},
        )
        return bool(row and row.get("settled"))

    def refund_charge(self, *, workspace_id: str, job_id: str, minutes: float, note: str = "job cancelled") -> bool:
        """Release a reservation for a job that will never complete. False when nothing was held."""
        row = self._one(
            REFUND_SQL,
            {"workspace_id": workspace_id, "job_id": job_id, "note": note or None},
        )
        return bool(row and row.get("released_now"))

    def ledger_for_job(self, job_id: str) -> list[dict]:
        return self._all(
            """select id, delta_minutes, reason from credit_ledger
                where reference_type = 'dubbing_job' and reference_id = %(job_id)s order by id""",
            {"job_id": job_id},
        )

    # ---------------------------------------------------------------- events, cleanup, lifecycle
    def event(
        self, *, job_id: str, correlation_id: str, stage: str, level: str, message: str, data: dict | None = None
    ) -> dict | None:
        return self._one(
            EVENT_SQL,
            {
                "job_id": job_id,
                "correlation_id": correlation_id,
                "stage": stage,
                "level": level,
                "message": message,
                "data": self._json(data or {}),
            },
        )

    def cleanable_jobs(self, *, older_than_seconds: int) -> list[str]:
        return [row["id"] for row in self._all(CLEANABLE_JOBS_SQL, {"older_than_seconds": older_than_seconds})]

    def expired_exports(self, *, limit: int = 100) -> list[dict]:
        return self._all(EXPIRED_EXPORTS_SQL, {"limit": limit})

    def mark_export_deleted(self, export_id: str) -> dict | None:
        return self._one(
            "update exports set deleted_at = now() where id = %(id)s and deleted_at is null returning id",
            {"id": export_id},
        )


    # ---------------------------------------------------------------- retention (Phase 17.20-17.22)
    def flagged_media(self, *, grace_days: int, limit: int = 200) -> list[dict]:
        """Media rows a deletion flagged, past the grace window. Objects first, rows second."""
        return self._all(FLAGGED_MEDIA_SQL, {"grace_days": grace_days, "limit": limit})

    def purge_media_row(self, media_id: str) -> bool:
        """Remove a flagged media row. Only a flagged row can be purged, so this cannot delete live media."""
        row = self._one(
            "delete from media_assets where id = %(id)s and deleted_at is not null returning id",
            {"id": media_id},
        )
        return bool(row)

    def purgeable_profiles(self, *, older_than_days: int, limit: int = 200) -> list[dict]:
        return self._all(PURGEABLE_PROFILES_SQL, {"older_than_days": older_than_days, "limit": limit})

    def media_for_profile(self, profile_id: str) -> list[dict]:
        return self._all(MEDIA_FOR_PROFILE_SQL, {"profile_id": profile_id})

    def purge_soft_deleted_workspaces(self, profile_id: str) -> int:
        """Remove the soft-deleted workspaces an account still owns.

        `workspaces.owner_id` is `on delete restrict` on purpose: a live workspace may never lose its owner
        by accident. The consequence, discovered by the Phase 17 restore drill, is that the purge order and
        the foreign key disagree — a soft-deleted workspace still references the profile, so the profile can
        never be deleted. Removing the soft-deleted workspaces first (cascading their projects, jobs and
        members) is what makes the documented deletion workflow finish.
        """
        row = self._one(
            """with gone as (
                   delete from workspaces
                    where owner_id = %(profile_id)s and deleted_at is not null
                returning id)
               select count(*)::int as removed from gone""",
            {"profile_id": profile_id},
        )
        return int((row or {}).get("removed") or 0)

    def purge_profile(self, profile_id: str) -> bool:
        """Delete a soft-deleted profile; cascades take memberships, projects and jobs with it."""
        row = self._one(
            "delete from profiles where id = %(id)s and status = 'deleted' returning id",
            {"id": profile_id},
        )
        return bool(row)

    def prune_rate_limit_counters(self, *, older_than_seconds: int) -> int:
        row = self._one(
            """with gone as (
                   delete from rate_limit_counters
                    where window_start < now() - make_interval(secs => %(older_than_seconds)s)
                returning 1)
               select count(*)::int as pruned from gone""",
            {"older_than_seconds": older_than_seconds},
        )
        return int((row or {}).get("pruned") or 0)


__all__ = ["JobSnapshot", "PipelineStore"]
