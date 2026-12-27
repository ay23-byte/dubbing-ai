"""Tests for the operational snapshot and its Prometheus rendering (Phase 12).

The module is deliberately driver-free: `collect()` takes a `query` callable, so these tests feed it
rows shaped like the real `QUERY_SUMMARY` / `QUERY_WORKERS` output and assert on the numbers an alert
would fire on. The cases that matter are the ones where a naive implementation lies:

  * an unreachable database must not render as an empty, healthy queue;
  * a worker with a stale heartbeat must not count as live;
  * a dead-letter row that a human already redriven must not still be "open";
  * a NaN must not reach a scraper, because Prometheus rejects it.
"""

from __future__ import annotations

import pytest
from dubverse_worker.health import create_app
from dubverse_worker.observability import (
    STALE_HEARTBEAT_SECONDS,
    OpsSnapshot,
    collect,
    prometheus,
)
from dubverse_worker.readiness import Check, ReadinessReport

SUMMARY = {
    "jobs_by_status": {"queued": 3, "running": 1, "succeeded": 120, "failed": 2, "dead_letter": 1},
    "oldest_queued_seconds": 42.5,
    "dead_lettered": 1,
    "dead_letters_open": 0,
    "failed_last_24h": 2,
    "succeeded_last_24h": 40,
    "mean_job_seconds": 96.4,
    "worst_job_seconds": 310.2,
    "spend_last_24h_usd": 0.125,
    "spend_total_usd": 1.5,
    "storage_bytes": 1048576,
    "storage_objects": 7,
}

WORKERS = [
    {
        "worker_id": "worker-cpu-1",
        "pool": "cpu",
        "status": "running",
        "capabilities": ["ffmpeg", "asr", "tts"],
        "concurrency": 2,
        "heartbeat_age_seconds": 3.0,
        "jobs_completed": 11,
        "jobs_failed": 1,
        "cpu_seconds": 320.5,
        "last_error": None,
    },
    {
        "worker_id": "worker-gpu-1",
        "pool": "gpu",
        "status": "draining",
        "capabilities": ["ffmpeg", "render"],
        "concurrency": 1,
        "heartbeat_age_seconds": STALE_HEARTBEAT_SECONDS + 30,
        "jobs_completed": 4,
        "jobs_failed": 0,
        "cpu_seconds": 12.0,
        "last_error": "OOM during render",
    },
]


def reader(summary=SUMMARY, workers=WORKERS):
    def query(sql: str):
        return [summary] if "jobs_by_status" in sql else workers

    return query


def test_snapshot_counts_queue_failures_and_storage():
    snapshot = collect(reader())

    assert snapshot.queued == 3
    assert snapshot.running == 1
    assert snapshot.dead_lettered == 1
    assert snapshot.dead_letters_open == 0  # already redriven
    assert snapshot.storage_bytes == 1048576
    assert snapshot.spend_last_24h_usd == pytest.approx(0.125)


def test_stale_heartbeat_is_not_live():
    snapshot = collect(reader())

    assert snapshot.live_workers == 1
    assert snapshot.stale_workers == 1
    payload = snapshot.as_dict()
    assert payload["workers"]["live"] == 1
    assert payload["workers"]["stale"] == 1


def test_every_job_status_is_reported_even_when_absent():
    snapshot = collect(reader(summary={**SUMMARY, "jobs_by_status": {"queued": 2}}))
    payload = snapshot.as_dict()

    # A dashboard that has to handle a missing key is a dashboard that shows a blank panel at 3am.
    assert set(payload["jobs"]) == {
        "queued",
        "running",
        "paused",
        "succeeded",
        "failed",
        "cancelled",
        "dead_letter",
    }
    assert payload["jobs"]["cancelled"] == 0
    assert payload["jobs"]["queued"] == 2


def test_jsonb_returned_as_text_is_parsed():
    snapshot = collect(reader(summary={**SUMMARY, "jobs_by_status": '{"queued": 5}'}))

    assert snapshot.queued == 5


def test_prometheus_text_is_valid_exposition():
    snapshot = collect(reader())
    text = prometheus(
        snapshot,
        {
            "ready": False,
            "checks": [
                {"name": "database", "required": True, "ok": True},
                {"name": "provider_tts", "required": True, "ok": False},
            ],
        },
        {"resident_memory_bytes": 268435456.0, "cpu_seconds_total": 12.5},
        version="0.12.0",
    )
    lines = [line for line in text.splitlines() if line]

    for line in lines:
        if line.startswith("#"):
            assert line.split()[1] in {"HELP", "TYPE"}
            continue
        assert line.startswith("dubverse_"), line
        assert line.split()[-1].replace(".", "", 1).replace("-", "", 1).isdigit(), line

    assert 'dubverse_jobs{status="queued"} 3' in lines
    assert 'dubverse_workers{state="stale"} 1' in lines
    assert 'dubverse_readiness{check="provider_tts",required="true"} 0' in lines
    assert "dubverse_ready 0" in lines
    assert 'dubverse_build_info{version="0.12.0",pid=' in text
    # HELP/TYPE precede their samples, which is what a strict parser requires.
    help_index = lines.index("# HELP dubverse_jobs Dubbing jobs by status right now.")
    assert help_index < lines.index('dubverse_jobs{status="queued"} 3')


def test_nan_and_inf_never_reach_the_scraper():
    snapshot = OpsSnapshot(taken_at=0.0, mean_job_seconds=float("nan"), worst_job_seconds=float("inf"))
    text = prometheus(snapshot, None, {"resident_memory_bytes": float("nan"), "cpu_seconds_total": 0.0})

    assert "nan" not in text.lower().replace("nan.", "")
    assert "inf" not in text.lower()
    assert "dubverse_job_duration_seconds{quantile=\"mean\"} 0" in text


def test_metrics_route_reports_503_when_the_provider_cannot_read():
    def broken():
        return ("# dubverse_metrics_unavailable 1\n", 503)

    app = create_app(lambda: ReadinessReport(checks=(Check("database", True, True, "ok"),)), metrics_provider=broken)
    route = next(r for r in app.routes if getattr(r, "path", "") == "/metrics")

    response = route.endpoint()
    assert response.status_code == 503
    assert "dubverse_metrics_unavailable" in response.body.decode()


def test_metrics_route_serves_prometheus_content_type():
    snapshot = collect(reader())

    def provider():
        return (prometheus(snapshot, {"ready": True, "checks": []}), 200)

    app = create_app(lambda: ReadinessReport(checks=()), metrics_provider=provider)
    route = next(r for r in app.routes if getattr(r, "path", "") == "/metrics")

    response = route.endpoint()
    assert response.status_code == 200
    assert response.media_type == "text/plain; version=0.0.4; charset=utf-8"
    assert b"dubverse_storage_bytes 1048576" in response.body


def test_metrics_route_absent_without_a_provider():
    app = create_app(lambda: ReadinessReport(checks=()))

    assert not any(getattr(route, "path", "") == "/metrics" for route in app.routes)
