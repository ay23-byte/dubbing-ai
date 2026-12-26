from __future__ import annotations

import pytest
from dubverse_worker.errors import QueueError
from dubverse_worker.queue import (
    CLAIM_SQL,
    COMPLETE_SQL,
    EVENT_SQL,
    FAIL_SQL,
    PROGRESS_SQL,
    PostgresQueue,
    QueuedJob,
)

DSN = "postgresql://dubverse:dubverse@localhost:5432/dubverse"


class ScriptedConnection:
    """Minimal DBAPI stand-in: returns scripted rows and records executed SQL."""

    def __init__(self, rows=None, *, error: Exception | None = None):
        self.rows = list(rows or [])
        self.error = error
        self.executed: list[tuple[str, dict]] = []
        self.committed = False

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def commit(self):
        self.committed = True

    def rollback(self):
        pass

    def cursor(self):
        return ScriptedCursor(self)


class ScriptedCursor:
    def __init__(self, connection: ScriptedConnection):
        self.connection = connection
        self.description = None
        self._row = None

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def execute(self, sql, params=None):
        self.connection.executed.append((sql, params or {}))
        if self.connection.error:
            raise self.connection.error
        self._row = self.connection.rows.pop(0) if self.connection.rows else None
        self.description = [("col",)] if self._row is not None else None

    def fetchone(self):
        return self._row

    def fetchall(self):
        return []


def make_queue(**kwargs):
    connection = ScriptedConnection(**kwargs)
    queue = PostgresQueue(
        DSN, worker_id="worker-test", lease_seconds=900, max_attempts=3, connect=lambda _dsn: connection
    )
    return queue, connection


def test_claim_sql_is_atomic_attempt_bounded_and_lease_aware():
    sql = CLAIM_SQL
    # Two workers must never take the same row.
    assert "FOR UPDATE SKIP LOCKED" in sql
    # A poison job must stop being retried.
    assert "attempts < %(max_attempts)s" in sql
    # A dead worker's job must come back after the lease expires.
    assert "leased_until IS NULL OR leased_until < now()" in sql
    # Claiming is the only place attempts increases.
    assert "attempts = job.attempts + 1" in sql
    assert "status = 'running'" in sql


def test_failure_is_retried_until_attempts_are_exhausted():
    assert "CASE WHEN attempts >= %(max_attempts)s THEN 'failed' ELSE 'queued' END" in FAIL_SQL
    assert "leased_until = NULL" in FAIL_SQL


def test_completion_and_progress_clear_the_lease_and_stay_worker_scoped():
    assert "status = 'succeeded'" in COMPLETE_SQL
    assert "leased_until = NULL" in COMPLETE_SQL
    # Only the worker holding the job may move it forward.
    assert "worker_id = %(worker_id)s" in PROGRESS_SQL
    assert "INSERT INTO job_events" in EVENT_SQL


def test_claim_maps_a_row_to_a_job():
    queue, _ = make_queue(
        rows=[("job-1", 7, "a@example.com", "req-1", 2, {"target_language": "hi"}, "dub")]
    )

    job = queue.claim()

    assert isinstance(job, QueuedJob)
    assert job.id == "job-1"
    assert job.project_id == 7
    assert job.owner_email == "a@example.com"
    assert job.correlation_id == "req-1"
    assert job.attempts == 2
    assert job.payload == {"target_language": "hi"}


def test_claim_decodes_a_json_string_payload():
    queue, _ = make_queue(
        rows=[("job-1", 7, "a@example.com", "req-1", 1, '{"target_language": "hi"}', "transcribe")]
    )
    assert queue.claim().payload == {"target_language": "hi"}


def test_claim_carries_the_job_kind_so_dispatch_never_guesses():
    queue, _ = make_queue(rows=[("job-1", 7, "a@example.com", "req-1", 1, {}, "transcribe")])
    assert queue.claim().kind == "transcribe"


def test_the_queue_targets_the_dubbing_jobs_table():
    """The worker and the migrations must agree on the table name, or nothing is ever claimed."""
    from dubverse_worker.queue import CLAIM_SQL, QUEUE_READY_SQL, RELEASE_SQL

    assert "FROM dubbing_jobs" in CLAIM_SQL
    assert "UPDATE dubbing_jobs" in CLAIM_SQL
    assert "public.dubbing_jobs" in QUEUE_READY_SQL
    assert "UPDATE dubbing_jobs" in RELEASE_SQL
    # owner_email is derived, not duplicated onto the job row.
    assert "from profiles p where p.id = job.created_by" in CLAIM_SQL


def test_the_transcribe_claim_restricts_by_kind():
    from dubverse_worker.queue import CLAIM_TRANSCRIBE_SQL

    assert "kind = 'transcribe'" in CLAIM_TRANSCRIBE_SQL


def test_claim_returns_none_when_the_queue_is_empty():
    queue, _ = make_queue(rows=[None])
    assert queue.claim() is None


def test_claim_passes_the_lease_and_attempt_bound_as_parameters():
    queue, connection = make_queue(rows=[None])
    queue.claim()

    _, params = connection.executed[0]
    assert params == {"worker_id": "worker-test", "lease_seconds": 900, "max_attempts": 3}


def test_progress_is_clamped_and_audited():
    queue, connection = make_queue(rows=[("job-1",), ("event-1",)])
    job = QueuedJob("job-1", 7, "a@example.com", "req-1", 1, {})
    queue.progress(job, stage="translate", percent=180)

    sql, params = connection.executed[0]
    assert params["progress"] == 100
    assert "progress = %(progress)s" in sql
    # The audit event must record the same clamped value, not the raw input.
    event_sql, event_params = connection.executed[1]
    assert "INSERT INTO job_events" in event_sql
    assert "at 100%" in event_params["message"]


def test_failure_returns_the_resulting_status():
    queue, _ = make_queue(rows=[("job-1", "queued", 2)])
    job = QueuedJob("job-1", 7, "a@example.com", "req-1", 2, {})
    assert queue.fail(job, stage="transcribe", code="MEDIA_INVALID", message="bad file") == "queued"


def test_ready_reports_a_missing_jobs_table():
    queue, _ = make_queue(rows=[(False,)])
    with pytest.raises(QueueError) as error:
        queue.ready()
    assert "jobs table is missing" in str(error.value)


def test_ready_passes_when_the_table_exists():
    queue, _ = make_queue(rows=[(True,)])
    assert queue.ready() == "jobs table present"


def test_connection_failures_become_typed_queue_errors():
    queue, _ = make_queue(error=OSError("connection refused"))
    with pytest.raises(QueueError) as error:
        queue.claim()
    assert "connection refused" in str(error.value.details["cause"])
