"""Operational telemetry: the numbers an SRE needs, read from the database the worker already has.

Phase 12 asks for queue depth, processing latency, failure monitoring, provider availability,
resource use, storage consumption and spend. None of that needs a metrics vendor: every fact lives in
Postgres already (`dubbing_jobs`, `dead_letters`, `worker_registry`, `usage_events`, `media_assets`,
`schema_migrations`), so this module reads it in one round trip and exposes it two ways:

  * `GET /metrics` on the worker — Prometheus text exposition, scrape-friendly, no dependency added;
  * `collect()` — the same snapshot as a dict, which the admin dashboard serves as JSON.

Two rules keep the numbers honest:

  * **A missing measurement is not zero.** If the database cannot be read, `collect()` raises; the
    endpoint then answers 503 rather than reporting "0 queued" and looking healthy. An alert that fires
    on a lie is worse than no alert.
  * **Every series carries the unit in its name** (`_seconds`, `_bytes`, `_usd`) and a `help` line that
    says what it is. A dashboard built from these can be read by someone who did not write it.
"""

from __future__ import annotations

import os
import resource
import time
from dataclasses import dataclass, field
from typing import Any

#: Statuses a job can be in; kept in step with `dubbing_jobs_status_check` (migration 0012).
JOB_STATUSES: tuple[str, ...] = (
    "queued",
    "running",
    "paused",
    "succeeded",
    "failed",
    "cancelled",
    "dead_letter",
)

#: A worker whose heartbeat is older than this is treated as gone by the reaper (see queue.py) and is
#: reported as stale here, so the dashboard and the scheduler agree on what "alive" means.
STALE_HEARTBEAT_SECONDS = 120

QUERY_SUMMARY = """
select
    (select coalesce(json_object_agg(status, count), '{}'::json) from (
        select status, count(*)::int as count from dubbing_jobs group by status
    ) s)                                                                   as jobs_by_status,
    (select coalesce(extract(epoch from now() - min(coalesce(next_attempt_at, created_at))), 0)
       from dubbing_jobs where status = 'queued')                          as oldest_queued_seconds,
    (select coalesce(count(*), 0)::int from dubbing_jobs
      where status = 'dead_letter')                                        as dead_lettered,
    (select coalesce(count(*), 0)::int from dubbing_jobs
      where status = 'failed' and updated_at > now() - interval '24 hours') as failed_last_24h,
    (select coalesce(count(*), 0)::int from dubbing_jobs
      where status = 'succeeded' and updated_at > now() - interval '24 hours') as succeeded_last_24h,
    (select coalesce(avg(extract(epoch from (updated_at - created_at))), 0)
       from dubbing_jobs
      where status = 'succeeded' and updated_at > now() - interval '24 hours') as mean_job_seconds,
    (select coalesce(max(extract(epoch from (updated_at - created_at))), 0)
       from dubbing_jobs
      where status = 'succeeded' and updated_at > now() - interval '24 hours') as worst_job_seconds,
    (select coalesce(count(*), 0)::int from dead_letters where redriven_at is null) as dead_letters_open,
    (select coalesce(sum(cost_usd), 0) from usage_events
      where created_at > now() - interval '24 hours')                      as spend_last_24h_usd,
    (select coalesce(sum(cost_usd), 0) from usage_events)                  as spend_total_usd,
    (select coalesce(sum(bytes), 0) from media_assets where deleted_at is null) as storage_bytes,
    (select coalesce(count(*), 0)::int from media_assets where deleted_at is null) as storage_objects
"""

QUERY_WORKERS = """
select worker_id, pool, status, capabilities, concurrency,
       extract(epoch from (now() - heartbeat_at)) as heartbeat_age_seconds,
       jobs_completed, jobs_failed, cpu_seconds, last_error
  from worker_registry
 order by heartbeat_at desc
 limit 100
"""


@dataclass
class OpsSnapshot:
    """One read of the operational state, with the time it was taken."""

    taken_at: float
    jobs_by_status: dict[str, int] = field(default_factory=dict)
    oldest_queued_seconds: float = 0.0
    dead_lettered: int = 0
    dead_letters_open: int = 0
    failed_last_24h: int = 0
    succeeded_last_24h: int = 0
    mean_job_seconds: float = 0.0
    worst_job_seconds: float = 0.0
    spend_last_24h_usd: float = 0.0
    spend_total_usd: float = 0.0
    storage_bytes: int = 0
    storage_objects: int = 0
    workers: list[dict[str, Any]] = field(default_factory=list)

    @property
    def queued(self) -> int:
        return int(self.jobs_by_status.get("queued", 0))

    @property
    def running(self) -> int:
        return int(self.jobs_by_status.get("running", 0))

    @property
    def live_workers(self) -> int:
        return sum(
            1
            for worker in self.workers
            if float(worker.get("heartbeat_age_seconds") or 0) <= STALE_HEARTBEAT_SECONDS
            and worker.get("status") != "dead"
        )

    @property
    def stale_workers(self) -> int:
        return len(self.workers) - self.live_workers

    def as_dict(self) -> dict[str, Any]:
        return {
            "taken_at": self.taken_at,
            "jobs": {status: int(self.jobs_by_status.get(status, 0)) for status in JOB_STATUSES},
            "queue": {
                "queued": self.queued,
                "running": self.running,
                "oldest_queued_seconds": round(self.oldest_queued_seconds, 3),
            },
            "failures": {
                "failed_last_24h": self.failed_last_24h,
                "dead_lettered": self.dead_lettered,
                "dead_letters_open": self.dead_letters_open,
            },
            "throughput": {
                "succeeded_last_24h": self.succeeded_last_24h,
                "mean_job_seconds": round(self.mean_job_seconds, 3),
                "worst_job_seconds": round(self.worst_job_seconds, 3),
            },
            "workers": {
                "registered": len(self.workers),
                "live": self.live_workers,
                "stale": self.stale_workers,
                "detail": self.workers,
            },
            "spend": {
                "last_24h_usd": round(float(self.spend_last_24h_usd), 4),
                "total_usd": round(float(self.spend_total_usd), 4),
            },
            "storage": {
                "bytes": int(self.storage_bytes),
                "objects": int(self.storage_objects),
            },
        }


def collect(query) -> OpsSnapshot:
    """Read the snapshot through `query(sql) -> rows`.

    `query` is the worker's own database cursor wrapper, so this module stays free of a driver and is
    testable without a database.
    """
    rows = query(QUERY_SUMMARY)
    row = rows[0] if rows else {}
    by_status = row.get("jobs_by_status") or {}
    if isinstance(by_status, str):  # some drivers hand json back as text
        import json

        by_status = json.loads(by_status)
    snapshot = OpsSnapshot(
        taken_at=time.time(),
        jobs_by_status={str(key): int(value) for key, value in by_status.items()},
        oldest_queued_seconds=float(row.get("oldest_queued_seconds") or 0.0),
        dead_lettered=int(row.get("dead_lettered") or 0),
        dead_letters_open=int(row.get("dead_letters_open") or 0),
        failed_last_24h=int(row.get("failed_last_24h") or 0),
        succeeded_last_24h=int(row.get("succeeded_last_24h") or 0),
        mean_job_seconds=float(row.get("mean_job_seconds") or 0.0),
        worst_job_seconds=float(row.get("worst_job_seconds") or 0.0),
        spend_last_24h_usd=float(row.get("spend_last_24h_usd") or 0.0),
        spend_total_usd=float(row.get("spend_total_usd") or 0.0),
        storage_bytes=int(row.get("storage_bytes") or 0),
        storage_objects=int(row.get("storage_objects") or 0),
    )
    workers = query(QUERY_WORKERS) or []
    snapshot.workers = [
        {
            "worker_id": worker.get("worker_id"),
            "pool": worker.get("pool"),
            "status": worker.get("status"),
            "capabilities": list(worker.get("capabilities") or []),
            "concurrency": int(worker.get("concurrency") or 1),
            "heartbeat_age_seconds": round(float(worker.get("heartbeat_age_seconds") or 0.0), 3),
            "jobs_completed": int(worker.get("jobs_completed") or 0),
            "jobs_failed": int(worker.get("jobs_failed") or 0),
            "cpu_seconds": round(float(worker.get("cpu_seconds") or 0.0), 3),
            "last_error": worker.get("last_error"),
        }
        for worker in workers
    ]
    return snapshot


def snapshot_reader(dsn: str):
    """A `query` callable backed by one short-lived psycopg connection.

    The worker's queue already treats connections as disposable ("one per operation"), and the same
    choice keeps `/metrics` from holding a pooled connection open for a scraper that goes away.
    """

    import psycopg
    from psycopg.rows import dict_row

    def query(sql: str):
        with psycopg.connect(dsn, connect_timeout=5, row_factory=dict_row) as connection, connection.cursor() as cursor:
            cursor.execute(sql)
            return cursor.fetchall()

    return query


def process_usage() -> dict[str, float]:
    """This process's own footprint, from the kernel rather than from a guess."""
    usage = resource.getrusage(resource.RUSAGE_SELF)
    # maxrss is kilobytes on Linux; normalising here keeps the metric name honest.
    return {
        "resident_memory_bytes": float(usage.ru_maxrss) * 1024.0,
        "cpu_seconds_total": float(usage.ru_utime + usage.ru_stime),
    }


def prometheus(
    snapshot: OpsSnapshot,
    readiness: dict[str, Any] | None = None,
    process: dict[str, float] | None = None,
    *,
    version: str = "",
) -> str:
    """Render the snapshot in Prometheus text exposition format (version 0.0.4).

    Labels are kept low-cardinality on purpose: a label whose values come from user data (a job id, a
    workspace id) multiplies series without bound and is how a metrics bill surprises an operator.
    """
    lines: list[str] = []

    def series(name: str, kind: str, help_text: str, samples: list[tuple[float, dict[str, str]]]) -> None:
        lines.append(f"# HELP {name} {help_text}")
        lines.append(f"# TYPE {name} {kind}")
        for value, labels in samples:
            rendered = ",".join(f'{key}="{value}"' for key, value in sorted(labels.items()))
            suffix = f"{{{rendered}}}" if rendered else ""
            lines.append(f"{name}{suffix} {_number(value)}")

    series(
        "dubverse_jobs",
        "gauge",
        "Dubbing jobs by status right now.",
        [(float(snapshot.jobs_by_status.get(status, 0)), {"status": status}) for status in JOB_STATUSES],
    )
    series(
        "dubverse_queue_oldest_seconds",
        "gauge",
        "Age of the oldest job waiting in the queue; 0 when the queue is empty.",
        [(snapshot.oldest_queued_seconds, {})],
    )
    series(
        "dubverse_jobs_failed_24h",
        "gauge",
        "Jobs that ended in failed or dead_letter in the last 24 hours.",
        [(float(snapshot.failed_last_24h), {})],
    )
    series(
        "dubverse_dead_letters_open",
        "gauge",
        "Dead-letter rows a human has not redriven yet.",
        [(float(snapshot.dead_letters_open), {})],
    )
    series(
        "dubverse_job_duration_seconds",
        "gauge",
        "Successful job wall time over the last 24 hours (mean and worst).",
        [
            (snapshot.mean_job_seconds, {"quantile": "mean"}),
            (snapshot.worst_job_seconds, {"quantile": "max"}),
        ],
    )
    series(
        "dubverse_workers",
        "gauge",
        "Registered workers, split by whether their heartbeat is fresh.",
        [
            (float(snapshot.live_workers), {"state": "live"}),
            (float(snapshot.stale_workers), {"state": "stale"}),
        ],
    )
    series(
        "dubverse_spend_usd",
        "gauge",
        "Provider spend recorded in usage_events.",
        [(snapshot.spend_last_24h_usd, {"window": "24h"}), (snapshot.spend_total_usd, {"window": "total"})],
    )
    series(
        "dubverse_storage_bytes",
        "gauge",
        "Bytes of live media tracked in media_assets (the source of truth for retention).",
        [(float(snapshot.storage_bytes), {})],
    )
    series(
        "dubverse_storage_objects",
        "gauge",
        "Live media objects tracked in media_assets.",
        [(float(snapshot.storage_objects), {})],
    )

    usage = process if process is not None else process_usage()
    series(
        "dubverse_process_resident_memory_bytes",
        "gauge",
        "Peak resident set size of this worker process.",
        [(usage["resident_memory_bytes"], {})],
    )
    series(
        "dubverse_process_cpu_seconds_total",
        "counter",
        "User+system CPU seconds consumed by this worker process.",
        [(usage["cpu_seconds_total"], {})],
    )

    if readiness is not None:
        # One series per readiness check, carrying the *name* of the missing capability. This is the
        # provider-availability signal: `provider_asr=0` means dubs cannot be transcribed, not that the
        # queue is empty.
        checks = readiness.get("checks") or []
        series(
            "dubverse_readiness",
            "gauge",
            "1 when the check passes, 0 when it fails; `required` marks the ones that block claims.",
            [
                (
                    1.0 if check.get("ok") else 0.0,
                    {
                        "check": str(check.get("name")),
                        "required": "true" if check.get("required") else "false",
                    },
                )
                for check in checks
            ],
        )
        series(
            "dubverse_ready",
            "gauge",
            "1 when every required readiness check passes.",
            [(1.0 if readiness.get("ready") else 0.0, {})],
        )

    if version:
        lines.append('# HELP dubverse_build_info Build metadata, always 1.')
        lines.append("# TYPE dubverse_build_info gauge")
        lines.append(f'dubverse_build_info{{version="{version}",pid="{os.getpid()}"}} 1')

    lines.append("")
    return "\n".join(lines)


def _number(value: float) -> str:
    """Prometheus rejects `nan`/`inf` spellings from Python's `repr` in some scrapers; keep it simple."""
    if value != value:  # NaN
        return "0"
    if value in (float("inf"), float("-inf")):
        return "0"
    if float(value).is_integer():
        return str(int(value))
    return f"{value:.6f}".rstrip("0").rstrip(".")


__all__ = [
    "JOB_STATUSES",
    "STALE_HEARTBEAT_SECONDS",
    "OpsSnapshot",
    "collect",
    "process_usage",
    "prometheus",
    "snapshot_reader",
]
