"""Durable job queue on Postgres.

The queue is a table, not an in-memory list, so a worker crash never loses work and two workers
never take the same job. Correctness rests on two database features:

  * `FOR UPDATE SKIP LOCKED` — the claim is atomic and contention-free;
  * a lease (`leased_until`) — a job whose worker died becomes claimable again after the lease
    expires, with `attempts` bounding retries so a poison job cannot spin forever.

The SQL lives in module constants so it can be reviewed and unit-tested without a database
(`tests/test_queue.py` asserts the invariants: locking clause, attempt bound, lease release).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Protocol

from .errors import QueueError

CLAIM_SQL = """
WITH candidate AS (
    SELECT id
      FROM jobs
     WHERE status = 'queued'
       AND attempts < %(max_attempts)s
       AND (leased_until IS NULL OR leased_until < now())
     ORDER BY created_at
     FOR UPDATE SKIP LOCKED
     LIMIT 1
)
UPDATE jobs AS job
   SET status = 'running',
       worker_id = %(worker_id)s,
       attempts = job.attempts + 1,
       leased_until = now() + make_interval(secs => %(lease_seconds)s),
       updated_at = now()
  FROM candidate
 WHERE job.id = candidate.id
RETURNING job.id, job.project_id, job.owner_email, job.correlation_id, job.attempts, job.payload;
"""

COMPLETE_SQL = """
UPDATE jobs
   SET status = 'succeeded', progress = 100, stage = 'completed',
       leased_until = NULL, error_code = NULL, error_message = NULL, updated_at = now()
 WHERE id = %(job_id)s
RETURNING id;
"""

FAIL_SQL = """
UPDATE jobs
   SET status = CASE WHEN attempts >= %(max_attempts)s THEN 'failed' ELSE 'queued' END,
       leased_until = NULL,
       error_code = %(error_code)s,
       error_message = %(error_message)s,
       stage = %(stage)s,
       updated_at = now()
 WHERE id = %(job_id)s
RETURNING id, status, attempts;
"""

PROGRESS_SQL = """
UPDATE jobs
   SET stage = %(stage)s, progress = %(progress)s, leased_until = now() + make_interval(secs => %(lease_seconds)s),
       updated_at = now()
 WHERE id = %(job_id)s AND worker_id = %(worker_id)s
RETURNING id;
"""

EVENT_SQL = """
INSERT INTO job_events (job_id, correlation_id, stage, level, message, data)
VALUES (%(job_id)s, %(correlation_id)s, %(stage)s, %(level)s, %(message)s, %(data)s::jsonb);
"""

QUEUE_READY_SQL = "SELECT to_regclass('public.jobs') IS NOT NULL AS present;"


@dataclass(frozen=True)
class QueuedJob:
    id: str
    project_id: int
    owner_email: str
    correlation_id: str
    attempts: int
    payload: dict[str, Any]


class JobQueue(Protocol):
    """What the pipeline needs from a queue. Implementations: Postgres (production), fakes in tests."""

    def claim(self) -> QueuedJob | None: ...

    def progress(self, job: QueuedJob, *, stage: str, percent: int) -> None: ...

    def complete(self, job: QueuedJob) -> None: ...

    def fail(self, job: QueuedJob, *, stage: str, code: str, message: str) -> str: ...


class PostgresQueue:
    """psycopg-backed queue. One short-lived connection per operation keeps the worker stateless."""

    def __init__(self, dsn: str, *, worker_id: str, lease_seconds: int, max_attempts: int, connect=None) -> None:
        self.dsn = dsn
        self.worker_id = worker_id
        self.lease_seconds = lease_seconds
        self.max_attempts = max_attempts
        self._connect = connect or self._default_connect

    @staticmethod
    def _default_connect(dsn: str):
        import psycopg  # imported lazily so unit tests do not need the driver installed

        return psycopg.connect(dsn, connect_timeout=10)

    def _execute(self, sql: str, params: dict, *, fetch: bool = True):
        try:
            with self._connect(self.dsn) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(sql, params)
                    row = cursor.fetchone() if fetch and cursor.description else None
                connection.commit()
                return row
        except Exception as error:
            raise QueueError("the durable queue is unavailable", details={"cause": str(error)}) from error

    # ---------------------------------------------------------------- probes
    def ready(self) -> str:
        row = self._execute(QUEUE_READY_SQL, {})
        if not row or not row[0]:
            raise QueueError("the jobs table is missing — apply db/migrations (see docs/DEPLOYMENT.md)")
        return "jobs table present"

    # ---------------------------------------------------------------- lifecycle
    def claim(self) -> QueuedJob | None:
        row = self._execute(
            CLAIM_SQL,
            {"worker_id": self.worker_id, "lease_seconds": self.lease_seconds, "max_attempts": self.max_attempts},
        )
        if row is None:
            return None
        payload = row[5] or {}
        if isinstance(payload, str):
            payload = json.loads(payload)
        return QueuedJob(
            id=str(row[0]),
            project_id=int(row[1]),
            owner_email=str(row[2]),
            correlation_id=str(row[3]),
            attempts=int(row[4]),
            payload=dict(payload),
        )

    def progress(self, job: QueuedJob, *, stage: str, percent: int) -> None:
        # Clamp once, so the row and the audit event can never disagree.
        bounded = max(0, min(100, int(percent)))
        self._execute(
            PROGRESS_SQL,
            {
                "job_id": job.id,
                "worker_id": self.worker_id,
                "stage": stage,
                "progress": bounded,
                "lease_seconds": self.lease_seconds,
            },
            fetch=False,
        )
        self.event(job, stage=stage, level="info", message=f"stage {stage} at {bounded}%")

    def complete(self, job: QueuedJob) -> None:
        self._execute(COMPLETE_SQL, {"job_id": job.id}, fetch=False)
        self.event(job, stage="completed", level="info", message="job completed")

    def fail(self, job: QueuedJob, *, stage: str, code: str, message: str) -> str:
        row = self._execute(
            FAIL_SQL,
            {
                "job_id": job.id,
                "max_attempts": self.max_attempts,
                "error_code": code,
                "error_message": message[:1000],
                "stage": stage,
            },
        )
        status = str(row[1]) if row else "failed"
        self.event(job, stage=stage, level="error", message=message, code=code)
        return status

    def event(self, job: QueuedJob, *, stage: str, level: str, message: str, code: str | None = None) -> None:
        self._execute(
            EVENT_SQL,
            {
                "job_id": job.id,
                "correlation_id": job.correlation_id,
                "stage": stage,
                "level": level,
                "message": message,
                "data": json.dumps({"code": code} if code else {}),
            },
            fetch=False,
        )
