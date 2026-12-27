"""A worker process: slots, pools, heartbeats and the reaper.

Design decisions worth stating, because each is a choice a reviewer will question:

* **Slots are threads, not processes.** The work is I/O- and C-library-bound (FFmpeg, providers), the GIL is
  released by both, and threads keep one heartbeat and one registry row per worker. A pool's concurrency is
  therefore a real number the scheduler can rely on.
* **Pools are advertised, not assumed.** A worker registers its pool (`cpu` or `gpu`) and its capabilities,
  and the claim query only takes jobs whose `pool` and `required_capabilities` it satisfies. A CPU-only box
  never claims a render job that asked for a GPU, so the job waits instead of failing slowly.
* **Resource-aware means refusing politely.** A worker whose `max_concurrency` is already busy does not claim;
  it does not queue the work in memory, because a claim is a lease and a held lease on a job that is not
  running is exactly how work is lost.
* **The reaper runs on the same loop.** Lease expiry is only half the story: a job is reclaimed when its lease
  *and* its heartbeat are stale, so a worker that is alive but slow keeps its job.
"""

from __future__ import annotations

import logging
import os
import socket
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from ..log import log_event
from .runner import JobRunner, RunnerConfig, RunOutcome
from .stages import StageRegistry


@dataclass
class WorkerIdentity:
    """What this process tells the database about itself."""

    pool: str = "cpu"
    capabilities: tuple[str, ...] = ()
    concurrency: int = 1
    worker_id: str = field(default_factory=lambda: f"wk-{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}")
    hostname: str = field(default_factory=socket.gethostname)
    pid: int = field(default_factory=os.getpid)
    version: str = "phase08"

    def as_dict(self) -> dict:
        return {
            "worker_id": self.worker_id,
            "pool": self.pool,
            "capabilities": list(self.capabilities),
            "concurrency": self.concurrency,
            "hostname": self.hostname,
            "pid": self.pid,
            "version": self.version,
        }


@dataclass
class WorkerStats:
    claimed: int = 0
    succeeded: int = 0
    failed: int = 0
    released: int = 0
    cancelled: int = 0
    paused: int = 0
    reaped: int = 0
    empty_polls: int = 0
    cpu_seconds: float = 0.0

    def as_dict(self) -> dict:
        return {
            "claimed": self.claimed,
            "succeeded": self.succeeded,
            "failed": self.failed,
            "released": self.released,
            "cancelled": self.cancelled,
            "paused": self.paused,
            "reaped": self.reaped,
            "empty_polls": self.empty_polls,
            "cpu_seconds": round(self.cpu_seconds, 3),
        }


class PoolWorker:
    """Claims jobs matching this worker's pool and capabilities, and runs them in slots."""

    def __init__(
        self,
        *,
        store,
        stages: StageRegistry,
        work_root: Path,
        identity: WorkerIdentity | None = None,
        config: RunnerConfig | None = None,
        limiter=None,
        poll_seconds: float = 0.25,
        reap_seconds: float = 30.0,
        stale_seconds: int = 120,
        sleep=time.sleep,
        clock=time.monotonic,
    ) -> None:
        self.store = store
        self.stages = stages
        self.work_root = Path(work_root)
        self.identity = identity or WorkerIdentity()
        self.config = config or RunnerConfig()
        self.limiter = limiter
        self.poll_seconds = poll_seconds
        self.reap_seconds = reap_seconds
        self.stale_seconds = stale_seconds
        self._sleep = sleep
        self._clock = clock
        self.stats = WorkerStats()
        self._stop = threading.Event()
        self.outcomes: list[RunOutcome] = []

    # ---------------------------------------------------------------- lifecycle
    def register(self) -> dict:
        self.work_root.mkdir(parents=True, exist_ok=True)
        return self.store.register_worker(
            worker_id=self.identity.worker_id,
            pool=self.identity.pool,
            hostname=self.identity.hostname,
            pid=self.identity.pid,
            version=self.identity.version,
            capabilities=list(self.identity.capabilities),
            concurrency=self.identity.concurrency,
        )

    def stop(self, *, status: str = "draining") -> dict | None:
        self._stop.set()
        return self.store.worker_stop(
            self.identity.worker_id,
            status=status,
            completed=self.stats.succeeded,
            failed=self.stats.failed,
            cpu_seconds=self.stats.cpu_seconds,
        )

    @property
    def stopping(self) -> bool:
        return self._stop.is_set()

    def request_stop(self) -> None:
        self._stop.set()

    # ---------------------------------------------------------------- one pass
    def heartbeat(self) -> list[dict]:
        """Prove liveness and renew every lease this worker holds."""
        self.store.worker_heartbeat(self.identity.worker_id)
        return self.store.heartbeat_jobs(self.identity.worker_id, lease_seconds=self.config.lease_seconds)

    def reap(self) -> int:
        """Reclaim jobs whose worker stopped heartbeating; mark those workers dead."""
        self.store.mark_dead_workers(stale_seconds=self.stale_seconds)
        reclaimed = self.store.reap_expired(
            stale_seconds=self.stale_seconds, base_seconds=self.config.backoff.base_seconds
        )
        self.stats.reaped += len(reclaimed)
        return len(reclaimed)

    def claim(self) -> dict | None:
        return self.store.claim(
            worker_id=self.identity.worker_id,
            pools=[self.identity.pool, "any"],
            capabilities=list(self.identity.capabilities),
            lease_seconds=self.config.lease_seconds,
        )

    def run_once(self) -> RunOutcome | None:
        """Claim one job and run it to a terminal (or released) state."""
        job = self.claim()
        if job is None:
            self.stats.empty_polls += 1
            return None
        self.stats.claimed += 1
        runner = JobRunner(
            store=self.store,
            stages=self.stages,
            work_root=self.work_root,
            config=self.config,
            limiter=self.limiter,
        )
        outcome = runner.run(job, worker_id=self.identity.worker_id)
        self.outcomes.append(outcome)
        {
            "succeeded": lambda: setattr(self.stats, "succeeded", self.stats.succeeded + 1),
            "cancelled": lambda: setattr(self.stats, "cancelled", self.stats.cancelled + 1),
            "paused": lambda: setattr(self.stats, "paused", self.stats.paused + 1),
            "queued": lambda: setattr(self.stats, "released", self.stats.released + 1),
        }.get(outcome.status, lambda: setattr(self.stats, "failed", self.stats.failed + 1))()
        if outcome.metrics:
            self.stats.cpu_seconds += float(outcome.metrics.get("cpu_seconds") or 0.0)
        log_event(
            logging.getLogger("dubverse.worker"),
            "info",
            f"job.{outcome.status}",
            jobId=outcome.job_id,
            stage=outcome.stage,
            stagesRun=len(outcome.stages_run),
        )
        return outcome

    def serve(self, *, max_jobs: int | None = None, max_seconds: float | None = None) -> WorkerStats:
        """Loop until stopped, `max_jobs` are processed, or `max_seconds` elapse."""
        self.register()
        started = self._clock()
        last_reap = 0.0
        processed = 0
        try:
            while not self.stopping:
                if max_seconds is not None and self._clock() - started >= max_seconds:
                    break
                if self._clock() - last_reap >= self.reap_seconds:
                    self.reap()
                    last_reap = self._clock()
                outcome = self.run_once()
                if outcome is None:
                    self._sleep(self.poll_seconds)
                    continue
                processed += 1
                if max_jobs is not None and processed >= max_jobs:
                    break
        finally:
            self.stop(status="draining" if self.stopping else "dead")
        return self.stats

    def spawn_threads(self, *, max_jobs: int | None = None) -> list[threading.Thread]:
        """Start one thread per slot. Each thread serves jobs until stopped."""
        threads = []
        for _ in range(max(1, self.identity.concurrency)):
            thread = threading.Thread(target=self.serve, kwargs={"max_jobs": max_jobs}, daemon=True)
            thread.start()
            threads.append(thread)
        return threads


__all__ = ["PoolWorker", "WorkerIdentity", "WorkerStats"]
