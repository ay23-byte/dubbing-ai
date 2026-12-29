"""One claimed job, executed stage by stage, resumably.

The contract this module implements is short and testable:

1. **Resume, do not restart.** Stages that already have a `succeeded` row are skipped, and their checkpoint
   output is fed to the stages that follow. A worker killed during `synthesize` costs one `synthesize`.
2. **Progress is work.** The percentage is the weighted fraction of the pipeline that has *finished*, plus the
   current stage's own reported fraction — never a clock and never a random walk.
3. **Control is checked between stages and during them.** Cancellation and pause are database flags; a stage
   that takes a minute calls `check_control()` inside its loop and stops. Cancel refunds, pause preserves the
   checkpoints.
4. **Failure has three shapes.** `StageUnavailable` → the job waits (no attempt consumed, because nothing was
   tried). Any other exception → the job is retried with exponential backoff, then dead-lettered.
5. **Idempotent by construction.** Every money movement and every stage transition is a single SQL statement
   guarded by a unique constraint or a `status <> 'succeeded'` predicate, so replaying any of them is a no-op.
"""

from __future__ import annotations

import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import metrics as metrics_module
from .backoff import Backoff
from .stages import STAGES, StageContext, StageFailed, StageRegistry, StageUnavailable, progress_after


class StageCancelled(RuntimeError):
    """The customer cancelled the job."""


class StagePaused(RuntimeError):
    """The customer paused the job; checkpoints are kept."""


class ControlFlag:
    """A snapshot of the job's control columns, refreshed from the database on a schedule."""

    def __init__(self, snapshot: dict | None) -> None:
        self.cancel_requested = bool(snapshot and snapshot.get("cancel_requested_at"))
        self.pause_requested = bool(snapshot and snapshot.get("pause_requested_at"))


@dataclass
class RunnerConfig:
    """Timings the worker promises the database. Every one of them is visible in `worker_registry`."""

    lease_seconds: int = 60
    heartbeat_seconds: int = 10
    control_poll_seconds: float = 0.5
    #: How long an unconfigured deployment waits before offering the job to the fleet again.
    unavailable_retry_seconds: float = 60.0
    #: Working files are removed when a job finishes, unless it is asked to keep them (debugging, evidence).
    keep_workdir: bool = False
    backoff: Backoff = field(default_factory=Backoff)

    def as_dict(self) -> dict:
        return {
            "lease_seconds": self.lease_seconds,
            "heartbeat_seconds": self.heartbeat_seconds,
            "control_poll_seconds": self.control_poll_seconds,
            "unavailable_retry_seconds": self.unavailable_retry_seconds,
            "keep_workdir": self.keep_workdir,
            "backoff": self.backoff.as_dict(),
        }


@dataclass
class RunOutcome:
    job_id: str
    status: str
    stage: str | None
    stages_run: list[str] = field(default_factory=list)
    stages_skipped: list[str] = field(default_factory=list)
    progress: int = 0
    error: dict[str, Any] | None = None
    metrics: dict[str, Any] = field(default_factory=dict)
    cleaned: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "job_id": self.job_id,
            "status": self.status,
            "stage": self.stage,
            "stages_run": self.stages_run,
            "stages_skipped": self.stages_skipped,
            "progress": self.progress,
            "error": self.error,
            "metrics": self.metrics,
            "cleaned": self.cleaned,
        }


class JobRunner:
    """Executes one claimed job against a `PipelineStore` (or anything that implements its methods)."""

    def __init__(
        self,
        *,
        store,
        stages: StageRegistry,
        work_root: Path,
        config: RunnerConfig | None = None,
        limiter=None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.store = store
        self.stages = stages
        self.work_root = Path(work_root)
        self.config = config or RunnerConfig()
        self.limiter = limiter
        self._sleep = sleep
        self._clock = clock
        #: Last time the control flags were read, so a stage that reports progress 500 times does not make
        #: 500 round trips.
        self._control_checked_at = 0.0
        self._control = ControlFlag(None)

    # ---------------------------------------------------------------- control
    def _refresh_control(self, job_id: str, *, force: bool = False) -> ControlFlag:
        now = self._clock()
        if force or now - self._control_checked_at >= self.config.control_poll_seconds:
            snapshot = self.store.job(job_id)
            self._control = ControlFlag(snapshot)
            self._control_checked_at = now
        return self._control

    def _check_control(self, job_id: str) -> None:
        flags = self._refresh_control(job_id)
        if flags.cancel_requested:
            raise StageCancelled("cancel requested")
        if flags.pause_requested:
            raise StagePaused("pause requested")

    def _heartbeat(self, job_id: str, worker_id: str, *, stage: str, progress: int) -> None:
        """Renew the lease and read the control flags in one statement's worth of work."""
        self.store.job_progress(
            job_id=job_id,
            worker_id=worker_id,
            stage=stage,
            progress=progress,
            lease_seconds=self.config.lease_seconds,
        )
        self._refresh_control(job_id, force=True)

    # ---------------------------------------------------------------- resume
    def _checkpoint(self, job_id: str) -> tuple[dict[str, dict], set[str]]:
        outputs: dict[str, dict] = {}
        done: set[str] = set()
        for row in self.store.stages(job_id):
            if row.get("status") == "succeeded":
                done.add(str(row["stage"]))
                outputs[str(row["stage"])] = dict(row.get("output") or {})
        return outputs, done

    # ---------------------------------------------------------------- run
    def run(self, job: dict, *, worker_id: str) -> RunOutcome:
        job_id = str(job["id"])
        payload = job.get("payload") or {}
        if isinstance(payload, str):  # psycopg returns jsonb as dict, but a fake may not
            import json

            payload = json.loads(payload)
        payload = dict(payload)
        work_dir = self.work_root / job_id
        work_dir.mkdir(parents=True, exist_ok=True)
        outputs, done = self._checkpoint(job_id)
        outcome = RunOutcome(job_id=job_id, status="running", stage=None)
        stage_metrics: list[dict] = []
        progress = 0

        try:
            for stage in STAGES:
                outcome.stage = stage.name
                progress = progress_after(stage.name) if stage.name in done else progress
                if stage.name in done:
                    outcome.stages_skipped.append(stage.name)
                    self.store.event(
                        job_id=job_id,
                        correlation_id=str(job.get("correlation_id") or ""),
                        stage=stage.name,
                        level="info",
                        message="stage already checkpointed; resuming past it",
                        data={"resumed": True},
                    )
                    continue

                function = self.stages.get(stage.name)
                if function is None:
                    raise StageUnavailable(
                        stage.name, "this worker has no implementation for the stage", needs=list(stage.needs)
                    )

                self._check_control(job_id)
                self.store.stage_start(
                    job_id=job_id, stage=stage.name, position=stage.position, attempt=int(job.get("attempts") or 1)
                )
                self._heartbeat(job_id, worker_id, stage=stage.name, progress=progress)
                tracked = metrics_module.StageMetrics(stage.name)
                base_progress = progress_after(STAGES[max(stage.position - 1, 0)].name) if stage.position else 0
                ceiling = progress_after(stage.name)

                def report(percent: int, *, stage_name=stage.name, low=base_progress, high=ceiling) -> None:
                    fraction = max(0, min(100, int(percent))) / 100.0
                    shown = int(round(low + (high - low) * fraction))
                    self.store.stage_progress(job_id=job_id, stage=stage_name, progress=percent)
                    self._heartbeat(job_id, worker_id, stage=stage_name, progress=shown)
                    self._check_control(job_id)

                provider_acquire = (
                    (lambda name=stage.provider: self.limiter.acquire(name))
                    if (self.limiter and stage.provider)
                    else None
                )
                context = StageContext(
                    job_id=job_id,
                    project_id=int(job.get("project_id") or 0),
                    workspace_id=str(job.get("workspace_id") or ""),
                    payload=payload,
                    work_dir=work_dir,
                    outputs=outputs,
                    report_progress=report,
                    check_control=lambda: self._check_control(job_id),
                    acquire_provider=provider_acquire,
                    logger=lambda level, message, data, stage_name=stage.name: self.store.event(
                        job_id=job_id,
                        correlation_id=str(job.get("correlation_id") or ""),
                        stage=stage_name,
                        level=level,
                        message=message,
                        data=data,
                    ),
                )

                try:
                    if context.acquire_provider is not None:
                        with context.acquire_provider():
                            output = function(context)
                        tracked.provider_calls += 1
                    else:
                        output = function(context)
                except StageUnavailable as unavailable:
                    tracked.finish()
                    self.store.stage_finish(
                        job_id=job_id,
                        stage=stage.name,
                        status="unavailable",
                        progress=0,
                        output=None,
                        metrics=tracked.finish(),
                        error_code=StageUnavailable.code,
                        error_message=unavailable.reason,
                    )
                    self._release(
                        job,
                        stage=stage.name,
                        code=StageUnavailable.code,
                        message=unavailable.reason,
                        outcome=outcome,
                    )
                    return outcome
                except (StageCancelled, StagePaused):
                    raise
                except Exception as error:
                    tracked.finish()
                    code = getattr(error, "code", StageFailed.code)
                    self.store.stage_finish(
                        job_id=job_id,
                        stage=stage.name,
                        status="failed",
                        progress=0,
                        output=None,
                        metrics=tracked.finish(),
                        error_code=str(code),
                        error_message=str(error)[:1000],
                    )
                    self._fail(job, stage=stage.name, code=str(code), message=str(error), outcome=outcome)
                    return outcome

                stage_json = tracked.finish()
                stage_metrics.append(stage_json)
                outputs[stage.name] = dict(output or {})
                self.store.stage_finish(
                    job_id=job_id,
                    stage=stage.name,
                    status="succeeded",
                    progress=100,
                    output=output or {},
                    metrics=stage_json,
                    error_code=None,
                    error_message=None,
                )
                outcome.stages_run.append(stage.name)
                progress = progress_after(stage.name)
                self._heartbeat(job_id, worker_id, stage=stage.name, progress=progress)

            summary = metrics_module.summarise_stage_metrics(stage_metrics)
            summary["skipped_stages"] = sorted(outcome.stages_skipped)
            summary["attempts"] = int(job.get("attempts") or 1)
            self._check_control(job_id)
            publish = getattr(self.store, "complete_delivery", None)
            if publish is not None:
                publish(job=job, outputs=outputs, metrics=summary, worker_id=worker_id)
            else:
                self.store.complete(job_id=job_id, metrics=summary)
                self.store.settle_charge(
                    workspace_id=str(job.get("workspace_id") or ""),
                    job_id=job_id,
                    minutes=float(payload.get("reserved_minutes") or 0.0),
                    note="dub delivered",
                )
            outcome.status = "succeeded"
            outcome.progress = 100
            outcome.metrics = summary
            outcome.cleaned = self.cleanup(job_id, work_dir)
            return outcome

        except StageCancelled:
            return self._cancel(job, work_dir=work_dir, outcome=outcome, stage=outcome.stage)
        except StagePaused:
            return self._pause(job, outcome=outcome, stage=outcome.stage)
        except Exception as error:
            self._fail(job, stage=outcome.stage or "upload", code=str(getattr(error, "code", "FINALISE_FAILED")),
                       message=str(error), outcome=outcome)
            return outcome

    # ---------------------------------------------------------------- terminal transitions
    def _release(self, job: dict, *, stage: str, code: str, message: str, outcome: RunOutcome) -> None:
        self.store.release(
            job_id=str(job["id"]),
            stage=stage,
            error_code=code,
            error_message=message,
            retry_seconds=self.config.unavailable_retry_seconds,
        )
        self.store.event(
            job_id=str(job["id"]),
            correlation_id=str(job.get("correlation_id") or ""),
            stage=stage,
            level="warn",
            message=f"released without consuming an attempt: {message}",
            data={"code": code},
        )
        outcome.status = "queued"
        outcome.error = {"code": code, "stage": stage, "message": message, "consumes_attempt": False}

    def _fail(self, job: dict, *, stage: str, code: str, message: str, outcome: RunOutcome) -> None:
        result = (
            self.store.fail(
                job_id=str(job["id"]),
                stage=stage,
                error_code=code,
                error_message=message,
                base_seconds=self.config.backoff.base_seconds,
                cap_seconds=self.config.backoff.cap_seconds,
            )
            or {}
        )
        status = str(result.get("status") or "queued")
        if status == "dead_letter":
            self.store.dead_letter(str(job["id"]))
            outcome.status = "dead_letter"
        else:
            outcome.status = "queued"
        outcome.error = {
            "code": code,
            "stage": stage,
            "message": message,
            "attempts": int(result.get("attempts") or 0),
            "next_attempt_at": str(result.get("next_attempt_at")) if result.get("next_attempt_at") else None,
        }
        self.store.event(
            job_id=str(job["id"]),
            correlation_id=str(job.get("correlation_id") or ""),
            stage=stage,
            level="error",
            message=message,
            data={"code": code, "status": status},
        )

    def _cancel(self, job: dict, *, work_dir: Path, outcome: RunOutcome, stage: str | None) -> RunOutcome:
        job_id = str(job["id"])
        for row in self.store.stages(job_id):
            if row.get("status") in ("running", "pending"):
                self.store.stage_finish(
                    job_id=job_id,
                    stage=str(row["stage"]),
                    status="cancelled",
                    progress=int(row.get("progress") or 0),
                    output=None,
                    metrics=None,
                    error_code="CANCELLED",
                    error_message="cancelled by the customer",
                )
        self.store.cancel(job_id)
        # The refund is idempotent: a second cancel of the same job cannot refund twice, because the ledger's
        # unique index refuses the second row.
        refunded = self.store.refund_charge(
            workspace_id=str(job.get("workspace_id") or ""),
            job_id=job_id,
            minutes=float((job.get("payload") or {}).get("reserved_minutes") or 0.0),
        )
        outcome.status = "cancelled"
        outcome.stage = stage
        outcome.metrics = {"refunded": refunded}
        outcome.cleaned = self.cleanup(job_id, work_dir)
        self.store.event(
            job_id=job_id,
            correlation_id=str(job.get("correlation_id") or ""),
            stage=stage or "cancelled",
            level="warn",
            message="job cancelled; working files removed and credits refunded",
            data={"refunded": refunded},
        )
        return outcome

    def _pause(self, job: dict, *, outcome: RunOutcome, stage: str | None) -> RunOutcome:
        job_id = str(job["id"])
        self.store.pause(job_id)
        outcome.status = "paused"
        outcome.stage = stage
        self.store.event(
            job_id=job_id,
            correlation_id=str(job.get("correlation_id") or ""),
            stage=stage or "paused",
            level="info",
            message="job paused; checkpoints kept so it resumes where it stopped",
            data={},
        )
        return outcome

    # ---------------------------------------------------------------- cleanup
    def cleanup(self, job_id: str, work_dir: Path) -> list[str]:
        """Remove the job's working directory unless the job asked to keep it."""
        if self.config.keep_workdir:
            return []
        if not work_dir.exists():
            return []
        shutil.rmtree(work_dir, ignore_errors=True)
        return [] if work_dir.exists() else [str(work_dir)]


__all__ = ["ControlFlag", "JobRunner", "RunOutcome", "RunnerConfig", "StageCancelled", "StagePaused"]
