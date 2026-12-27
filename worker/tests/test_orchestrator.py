"""Phase 08 unit tests: the orchestrator's rules, without a database.

The reliability harness (`orchestrator/reliability.py`) proves the behaviour against real PostgreSQL; these
tests pin the rules that must hold *before* a database is involved, and they are the ones that fail loudly
when somebody "simplifies" the retry policy or the checkpoint logic:

* backoff grows, is jittered, and is capped;
* a rate limiter never exceeds its concurrency or its rate;
* the runner skips checkpointed stages, cancels, pauses, releases and dead-letters on the right conditions;
* progress is weighted work, not time;
* the sweeps remove what they should and keep what they should.
"""

from __future__ import annotations

import time
from pathlib import Path
from random import Random

import pytest
from dubverse_worker.orchestrator import backoff as backoff_module
from dubverse_worker.orchestrator import cleanup, metrics, ratelimit
from dubverse_worker.orchestrator import store as store_module
from dubverse_worker.orchestrator.runner import JobRunner, RunnerConfig
from dubverse_worker.orchestrator.stages import (
    STAGE_ORDER,
    StageContext,
    StageFailed,
    StageUnavailable,
    progress_after,
    required_capabilities,
)

# ------------------------------------------------------------------ backoff


def test_backoff_grows_jitters_and_caps() -> None:
    policy = backoff_module.Backoff(base_seconds=1.0, cap_seconds=8.0, max_attempts=10, jitter=0.5)
    first = policy.delay_seconds(1, random=Random(0))
    assert 0.5 <= first <= 1.0
    plain = backoff_module.Backoff(base_seconds=1.0, cap_seconds=8.0, max_attempts=10, jitter=0.0)
    assert [plain.delay_seconds(n) for n in range(1, 6)] == [1.0, 2.0, 4.0, 8.0, 8.0]
    for attempt in range(1, 12):
        value = policy.delay_seconds(attempt, random=Random(attempt))
        assert 0.5 * min(8.0, 2 ** (attempt - 1)) <= value <= min(8.0, 2 ** (attempt - 1))
    assert plain.exhausted(3) is False and plain.exhausted(10) is True
    with pytest.raises(ValueError):
        policy.delay_seconds(0)
    with pytest.raises(ValueError):
        backoff_module.Backoff(base_seconds=1.0, cap_seconds=0.5)


def test_backoff_sql_matches_the_python_schedule() -> None:
    policy = backoff_module.Backoff(base_seconds=2.0, cap_seconds=16.0)
    sql = policy.next_attempt_interval_sql()
    assert "power(2" in sql and "16.0" in sql and "random()" in sql and "least(" in sql


# ------------------------------------------------------------------ rate limits


def test_rate_limiter_enforces_concurrency_and_rate() -> None:
    slept: list[float] = []
    limiter = ratelimit.ProviderLimiter(
        {"tts": ratelimit.ProviderLimit(concurrency=1, calls_per_second=50.0, burst=50)}, sleep=slept.append
    )
    with limiter.acquire("tts"):
        pass
    with limiter.acquire("tts"):
        pass
    stats = limiter.stats()["tts"]
    assert stats["calls"] == 2 and stats["failures"] == 0

    # A very slow provider: the token bucket must make the caller wait rather than burst.
    slow = ratelimit.ProviderLimiter(
        {"asr": ratelimit.ProviderLimit(concurrency=2, calls_per_second=0.5, burst=1)},
        sleep=slept.append,
    )
    with slow.acquire("asr"):
        pass
    with slow.acquire("asr"):
        pass
    assert slept and slept[-1] > 0.5  # second call waited for a refill
    assert slow.stats()["asr"]["rate_limit_wait_seconds"] > 0.5


def test_unknown_provider_is_an_error_not_an_unlimited_slot() -> None:
    limiter = ratelimit.ProviderLimiter({"tts": ratelimit.ProviderLimit()})
    with pytest.raises(ratelimit.ProviderNotConfigured):
        limiter.acquire("asr")


def test_limiter_from_config_overrides_defaults() -> None:
    limiter = ratelimit.limiter_from_config({"tts": {"concurrency": 3, "calls_per_second": 9.0}})
    assert limiter.as_dict()["limits"]["tts"]["concurrency"] == 3
    assert "asr" in limiter.as_dict()["limits"]  # defaults are kept


# ------------------------------------------------------------------ stages and progress


def test_progress_is_weighted_and_monotonic() -> None:
    values = [progress_after(name) for name in STAGE_ORDER]
    assert values == sorted(values)
    assert values[-1] == 100
    assert values[0] < 10  # nothing is "20%" after the first probe


def test_required_capabilities_covers_the_pipeline() -> None:
    assert "asr" in required_capabilities()
    assert "ffmpeg" in required_capabilities("render")
    assert "asr" not in required_capabilities("validate")


# ------------------------------------------------------------------ runner against a fake store


class FakeStore:
    """The subset of `PipelineStore` the runner uses, with the same semantics."""

    def __init__(
        self,
        *,
        existing_stages: dict[str, str] | None = None,
        cancel_after: int | None = None,
        pause_after: int | None = None,
        stage_pause_after: int | None = None,
        fail_status: str = "queued",
    ) -> None:
        self.jobs: dict[str, dict] = {}
        self.stage_rows: dict[str, dict[str, dict]] = {}
        self.existing = existing_stages or {}
        self.cancel_after = cancel_after
        self.pause_after = pause_after
        self.stage_pause_after = stage_pause_after
        self.stages_started = 0
        self.progress_calls: list[int] = []
        self.fail_status = fail_status
        self.events: list[dict] = []
        self.ledger: list[dict] = []
        self.calls = 0
        self.lease_renewals = 0

    def add_job(self, job_id: str, *, workspace="ws-1", payload=None) -> dict:
        job = {
            "id": job_id,
            "project_id": 1,
            "workspace_id": workspace,
            "correlation_id": "corr",
            "attempts": 1,
            "payload": {"reserved_minutes": 2.0, **(payload or {})},
            "cancel_requested_at": None,
            "pause_requested_at": None,
        }
        self.jobs[job_id] = job
        self.stage_rows[job_id] = {
            name: {"stage": name, "status": status, "position": position, "progress": 100, "output": {"stage": name}}
            for position, (name, status) in enumerate(self.existing.items())
        }
        return job

    # --- the runner's API
    def job(self, job_id: str) -> dict:
        job = dict(self.jobs[job_id])
        self.calls += 1
        if self.cancel_after is not None and self.calls > self.cancel_after:
            job["cancel_requested_at"] = "now"
        if self.pause_after is not None and self.calls > self.pause_after:
            job["pause_requested_at"] = "now"
        if self.stage_pause_after is not None and self.stages_started >= self.stage_pause_after:
            job["pause_requested_at"] = "now"
        return job

    def stages(self, job_id: str) -> list[dict]:
        return sorted(self.stage_rows[job_id].values(), key=lambda row: row["position"])

    def stage_start(self, *, job_id, stage, position, attempt):
        self.stages_started += 1
        row = self.stage_rows[job_id].setdefault(
            stage, {"stage": stage, "status": "pending", "position": position, "progress": 0, "output": None}
        )
        if row["status"] != "succeeded":
            row["status"] = "running"
        return row

    def stage_finish(self, *, job_id, stage, status, progress, output, metrics, error_code, error_message):
        row = self.stage_rows[job_id].setdefault(stage, {"stage": stage, "position": 0})
        if row.get("status") == "succeeded":
            return None
        row.update(
            status=status,
            progress=progress,
            output=output,
            metrics=metrics,
            error_code=error_code,
            error_message=error_message,
        )
        return row

    def stage_progress(self, *, job_id, stage, progress):
        self.stage_rows[job_id].setdefault(stage, {"stage": stage, "position": 0})["progress"] = progress
        return {}

    def job_progress(self, *, job_id, worker_id, stage, progress, lease_seconds):
        self.lease_renewals += 1
        self.progress_calls.append(int(progress))
        self.jobs[job_id]["stage"] = stage
        self.jobs[job_id]["progress"] = progress
        return {}

    def complete(self, *, job_id, metrics):
        if self.jobs[job_id].get("status") == "cancelled":
            return None
        self.jobs[job_id]["status"] = "succeeded"
        return {"id": job_id}

    def settle_charge(self, *, workspace_id, job_id, minutes, note=""):
        if any(row["reason"] == "job_consumption" for row in self.ledger):
            return False
        self.ledger.append({"reason": "job_consumption", "minutes": minutes})
        return True

    def fail(self, *, job_id, stage, error_code, error_message, base_seconds, cap_seconds):
        exhausted = self.jobs[job_id]["attempts"] >= self.jobs[job_id].get("max_attempts", 3)
        status = "dead_letter" if exhausted or self.fail_status == "dead_letter" else "queued"
        self.jobs[job_id].update(status=status, error_code=error_code, error_message=error_message, stage=stage)
        return {"status": status, "attempts": self.jobs[job_id]["attempts"], "next_attempt_at": "later"}

    def release(self, *, job_id, stage, error_code, error_message, retry_seconds):
        self.jobs[job_id].update(status="queued", error_code=error_code, stage=stage)
        return {"status": "queued"}

    def dead_letter(self, job_id):
        self.jobs[job_id]["dead_letter"] = True
        return {"id": job_id}

    def cancel(self, job_id):
        self.jobs[job_id]["status"] = "cancelled"
        return {"status": "cancelled"}

    def pause(self, job_id):
        self.jobs[job_id]["status"] = "paused"
        return {"status": "paused"}

    def refund_charge(self, *, workspace_id, job_id, minutes, note=""):
        if any(row["reason"] == "job_refund" for row in self.ledger):
            return False
        self.ledger.append({"reason": "job_refund", "minutes": minutes})
        return True

    def event(self, *, job_id, correlation_id, stage, level, message, data=None):
        self.events.append({"stage": stage, "level": level, "message": message, "data": data or {}})
        return {"id": len(self.events)}


def runner_for(store: FakeStore, stages: dict, tmp_path: Path, *, config: RunnerConfig | None = None) -> JobRunner:
    return JobRunner(
        store=store,
        stages=stages,
        work_root=tmp_path,
        config=config or RunnerConfig(control_poll_seconds=0.0),
    )


def simple_registry(calls: dict[str, int], *, failing: str | None = None):
    def make(name: str):
        def stage(context: StageContext) -> dict:
            calls[name] = calls.get(name, 0) + 1
            (context.work_dir / f"{name}.tmp").write_text("x", encoding="utf-8")
            context.report_progress(50)
            if name == failing:
                raise StageFailed(name, "boom", code="BOOM")
            return {"stage": name}

        return stage

    return {name: make(name) for name in STAGE_ORDER}


def test_runner_skips_checkpointed_stages_and_completes(tmp_path: Path) -> None:
    store = FakeStore(existing_stages={"upload": "succeeded", "validate": "succeeded"})
    store.add_job("j1")
    calls: dict[str, int] = {}
    outcome = runner_for(store, simple_registry(calls), tmp_path).run(store.job("j1"), worker_id="w1")
    assert outcome.status == "succeeded"
    assert outcome.stages_skipped == ["upload", "validate"]
    assert "upload" not in calls and "validate" not in calls
    assert outcome.stages_run == list(STAGE_ORDER[2:])
    assert store.jobs["j1"]["status"] == "succeeded"
    assert any(row["reason"] == "job_consumption" for row in store.ledger)
    assert not (tmp_path / "j1").exists()  # working files removed on success


def test_runner_fails_a_stage_and_schedules_a_retry(tmp_path: Path) -> None:
    store = FakeStore()
    store.add_job("j2")
    calls: dict[str, int] = {}
    outcome = runner_for(store, simple_registry(calls, failing="translate"), tmp_path).run(
        store.job("j2"), worker_id="w1"
    )
    assert outcome.status == "queued"
    assert outcome.error["stage"] == "translate" and outcome.error["code"] == "BOOM"
    assert store.stage_rows["j2"]["translate"]["status"] == "failed"
    assert store.stage_rows["j2"]["asr"]["status"] == "succeeded"
    assert any(event["level"] == "error" for event in store.events)


def test_runner_dead_letters_when_attempts_are_spent(tmp_path: Path) -> None:
    store = FakeStore(fail_status="dead_letter")
    store.add_job("j3")
    outcome = runner_for(store, simple_registry({}, failing="asr"), tmp_path).run(store.job("j3"), worker_id="w1")
    assert outcome.status == "dead_letter"
    assert store.jobs["j3"].get("dead_letter") is True


def test_runner_releases_without_consuming_an_attempt_when_unavailable(tmp_path: Path) -> None:
    def unavailable(context: StageContext) -> dict:
        raise StageUnavailable("asr", "no ASR provider on this worker", needs=["asr"])

    store = FakeStore()
    store.add_job("j4")
    registry = simple_registry({})
    registry["asr"] = unavailable
    outcome = runner_for(store, registry, tmp_path).run(store.job("j4"), worker_id="w1")
    assert outcome.status == "queued"
    assert outcome.error["code"] == "PROVIDER_UNCONFIGURED" or outcome.error["code"] == StageUnavailable.code
    assert outcome.error["consumes_attempt"] is False
    assert store.stage_rows["j4"]["asr"]["status"] == "unavailable"


def test_runner_cancels_refunds_and_cleans_up_once(tmp_path: Path) -> None:
    store = FakeStore(cancel_after=2)
    store.add_job("j5")
    outcome = runner_for(store, simple_registry({}), tmp_path).run(store.job("j5"), worker_id="w1")
    assert outcome.status == "cancelled"
    assert store.jobs["j5"]["status"] == "cancelled"
    assert [row["reason"] for row in store.ledger] == ["job_refund"]
    assert store.ledger[0]["minutes"] == 2.0
    # A second cancel of the same job cannot refund twice: the ledger's unique index refuses it.
    assert store.refund_charge(workspace_id="ws-1", job_id="j5", minutes=2.0) is False
    assert not (tmp_path / "j5").exists()
    cancelled_rows = [row for row in store.stage_rows["j5"].values() if row["status"] == "cancelled"]
    assert cancelled_rows  # the stage that was running is recorded as cancelled, not left running


def test_runner_pauses_and_keeps_the_checkpoints(tmp_path: Path) -> None:
    store = FakeStore(stage_pause_after=3)
    store.add_job("j6")
    outcome = runner_for(store, simple_registry({}), tmp_path).run(store.job("j6"), worker_id="w1")
    assert outcome.status == "paused"
    assert store.jobs["j6"]["status"] == "paused"
    assert (tmp_path / "j6").exists()  # a paused job keeps its files: it will resume into them
    succeeded = [row for row in store.stage_rows["j6"].values() if row["status"] == "succeeded"]
    assert succeeded


def test_progress_reported_to_the_store_is_real_work(tmp_path: Path) -> None:
    store = FakeStore()
    store.add_job("j7")
    runner_for(store, simple_registry({}), tmp_path).run(store.job("j7"), worker_id="w1")
    assert store.progress_calls, "the runner must report progress to the database"
    assert all(0 <= value <= 100 for value in store.progress_calls)
    assert store.progress_calls == sorted(store.progress_calls)  # progress never goes backwards
    # Progress is weighted work: it advances past the first stage's share without any clock being consulted,
    # and every stage renewed the lease that keeps the job from being reclaimed while it runs.
    assert max(store.progress_calls) > progress_after("asr")
    assert store.jobs["j7"]["status"] == "succeeded"
    assert store.lease_renewals >= 2 * len(STAGE_ORDER)


# ------------------------------------------------------------------ metrics


def test_stage_metrics_measure_rather_than_estimate() -> None:
    tracked = metrics.StageMetrics("asr")
    time.sleep(0.01)
    payload = tracked.finish()
    assert payload["duration_ms"] >= 5
    assert payload["peak_rss_mb"] > 0
    assert payload["cpu_user_seconds"] >= 0
    assert "read_bytes" in payload and "write_bytes" in payload
    summary = metrics.summarise_stage_metrics([payload, {**payload, "stage": "tts", "duration_ms": 90.0}])
    assert summary["stage_count"] == 2
    assert summary["slowest_stage"] == "tts"
    assert summary["total_stage_ms"] == round(payload["duration_ms"] + 90.0, 1)


# ------------------------------------------------------------------ cleanup


class SweepStore:
    def __init__(self, *, cleanable: list[str], expired: list[dict] | None = None) -> None:
        self.cleanable = cleanable
        self.expired = expired or []
        self.marked: list[str] = []

    def cleanable_jobs(self, *, older_than_seconds: int) -> list[str]:
        return self.cleanable

    def expired_exports(self, *, limit: int = 100) -> list[dict]:
        return self.expired

    def mark_export_deleted(self, export_id: str) -> dict:
        self.marked.append(export_id)
        return {"id": export_id}


def test_sweep_removes_only_terminal_jobs(tmp_path: Path) -> None:
    for name in ("done-job", "live-job"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "audio.wav").write_bytes(b"x" * 16)
    store = SweepStore(cleanable=["done-job"])
    report = cleanup.sweep_workdirs(store, tmp_path)
    assert report.removed_dirs == ["done-job"]
    assert not (tmp_path / "done-job").exists()
    assert (tmp_path / "live-job" / "audio.wav").exists()  # a running job keeps its files


class FakeStorage:
    def __init__(self, *, fail_for: str | None = None) -> None:
        self.deleted: list[str] = []
        self.fail_for = fail_for

    def delete(self, *, bucket: str, object_key: str) -> None:
        if object_key == self.fail_for:
            raise RuntimeError("storage unavailable")
        self.deleted.append(object_key)


def test_storage_sweep_deletes_then_marks_the_row() -> None:
    store = SweepStore(
        cleanable=[],
        expired=[
            {"id": "e1", "bucket": "artefacts", "object_key": "ws/1/video/a.mp4"},
            {"id": "e2", "bucket": "artefacts", "object_key": "ws/1/video/b.mp4"},
        ],
    )
    storage = FakeStorage(fail_for="ws/1/video/b.mp4")
    report = cleanup.sweep_storage(store, storage)
    assert report.removed_objects == ["ws/1/video/a.mp4"]
    assert store.marked == ["e1"]  # the failing object is not marked deleted
    assert report.errors and "b.mp4" in report.errors[0]


# ------------------------------------------------------------------ SQL invariants


def test_claim_sql_keeps_every_guard() -> None:
    sql = store_module.CLAIM_SQL
    for fragment in (
        "FOR UPDATE SKIP LOCKED",
        "next_attempt_at <= now()",
        "attempts < max_attempts",
        "pool = 'any' OR pool = ANY",
        "required_capabilities <@",
        "leased_until IS NULL OR leased_until < now()",
        "ORDER BY priority DESC",
    ):
        assert fragment in sql, fragment


def test_failure_sql_bounds_its_backoff_and_dead_letters() -> None:
    sql = store_module.FAIL_SQL
    assert "dead_letter" in sql
    assert "least(%(cap_seconds)s" in sql and "power(2" in sql
    assert "leased_until = NULL" in sql  # a failed job cannot keep its lease
    assert "attempts >= max_attempts" in sql


def test_cancel_and_pause_are_separate_statements() -> None:
    assert "status = 'cancelled'" in store_module.CANCEL_SQL
    assert "status = 'paused'" in store_module.PAUSE_SQL
    assert "paused_at" in store_module.PAUSE_SQL
    assert "status = 'queued'" in store_module.RESUME_SQL


def test_heartbeat_only_renews_the_workers_own_jobs() -> None:
    sql = store_module.HEARTBEAT_SQL
    assert "worker_id = %(worker_id)s" in sql and "status = 'running'" in sql
    assert "cancel_requested_at" in sql  # the heartbeat is also how a running job learns it was cancelled


def test_stage_completion_is_a_compare_and_set() -> None:
    assert "status <> 'succeeded'" in store_module.STAGE_FINISH_SQL
    assert "job_stages.status <> 'succeeded'" in store_module.STAGE_START_SQL
    migration = (Path(__file__).resolve().parents[2] / "db" / "migrations" / "0012_durable_pipeline.sql").read_text(
        encoding="utf-8"
    )
    assert "unique (job_id, stage)" in migration


def test_reaper_requires_an_expired_lease_and_a_stale_heartbeat() -> None:
    sql = store_module.REAP_SQL
    assert "leased_until < now()" in sql
    assert "coalesce(heartbeat_at, updated_at) < now() - make_interval" in sql
