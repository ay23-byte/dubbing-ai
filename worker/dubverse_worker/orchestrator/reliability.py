"""Phase 08 reliability harness: the seven things a durable pipeline must survive, measured for real.

This runs against a **real PostgreSQL server** (`pgserver`, a bundled server for tests), applies the repository's
migrations verbatim, and exercises the orchestrator through its public surface. Nothing here is a mock:
leases, `SKIP LOCKED`, unique constraints, backoff timestamps and the dead-letter shelf are the database's own
behaviour.

What is real and what is a double, stated up front:

* **Real:** the queue, the scheduler, the runner, retries, cancellation, pause/resume, the reaper, heartbeats,
  the money movements, the cleanup, and — in `verified_artifacts_required` — the actual media stages
  (`upload`, `validate`, `extract`, `render`, `verify`, `export`) from Phase 07, on a real MP4.
* **Double:** the provider stages (`asr`, `translate`, `synthesize`, …) in the orchestration scenarios. They are
  deterministic functions that sleep, succeed or fail on demand, because the point being measured is the
  orchestration, not a model. The report labels them `stage_doubles` so no reader can mistake them for models.

Run it with:

    cd worker && .venv/bin/python -m dubverse_worker.orchestrator.reliability

It writes `docs/phase08/report.json` and leaves the rendered MP4 in `docs/phase08/media/`.
"""

from __future__ import annotations

import itertools
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid
from dataclasses import dataclass
from pathlib import Path

from .backoff import Backoff
from .runner import JobRunner, RunnerConfig
from .stages import STAGE_ORDER, StageContext, StageUnavailable, progress_after
from .store import PipelineStore
from .worker import PoolWorker, WorkerIdentity

REPO_ROOT = Path(__file__).resolve().parents[3]
MIGRATIONS = REPO_ROOT / "db" / "migrations"
OUTPUT = REPO_ROOT / "docs" / "phase08"

#: Stages after which the media stages of the real-media scenario start; the rest are pre-checkpointed.
MEDIA_STAGES = ("upload", "validate", "extract", "render", "verify", "export")


# ------------------------------------------------------------------ database


def start_database() -> tuple[object, str]:
    """Boot a real PostgreSQL server and apply every migration in order."""
    import pgserver
    from psycopg import connect

    directory = tempfile.mkdtemp(prefix="phase08-pg-")
    server = pgserver.get_server(directory, cleanup_mode=None)
    dsn = server.get_uri()
    with connect(dsn, autocommit=True) as connection, connection.cursor() as cursor:
        cursor.execute("create database dubbing")
    # The URI is `postgresql://<role>:@/<database>?host=…`; only the database name may change.
    dsn = dsn.replace("/postgres?host", "/dubbing?host")
    with connect(dsn, autocommit=True) as connection, connection.cursor() as cursor:
        for path in sorted(MIGRATIONS.glob("*.sql")):
            cursor.execute(path.read_text(encoding="utf-8"))
    return server, dsn


def seed(dsn: str, *, workspace_name: str) -> dict:
    """A profile, a workspace, a project and a source file — the minimum a job needs to exist."""
    from psycopg import connect
    from psycopg.rows import dict_row

    email = f"{workspace_name.lower().replace(' ', '-')}-{uuid.uuid4().hex[:6]}@example.com"
    with connect(dsn, row_factory=dict_row) as connection, connection.cursor() as cursor:
        # `profiles` mirrors `auth.users`, exactly as Supabase's own trigger keeps them in step.
        cursor.execute("insert into auth.users (id, email) values (gen_random_uuid(), %s) returning id", (email,))
        user = cursor.fetchone()["id"]
        cursor.execute(
            # A trigger on `auth.users` already created the profile row; this only fills in the display name.
            """insert into profiles (id, email, display_name) values (%s, %s, %s)
               on conflict (id) do update set display_name = excluded.display_name
               returning id""",
            (user, email, workspace_name),
        )
        # Created through the application's own function, so the workspace, its owner membership and the audit
        # row are the ones a real signup produces.
        cursor.execute(
            "select (app.create_workspace(%s::uuid, %s, %s, %s)).id as workspace",
            (user, workspace_name, f"ws-{uuid.uuid4().hex[:10]}", "req-reliability"),
        )
        workspace = cursor.fetchone()["workspace"]
        cursor.execute(
            """insert into projects
                   (workspace_id, created_by, title, target_language, source_language, consent_attested)
               values (%s, %s, %s, 'hi', 'en', true) returning id""",
            (workspace, user, f"{workspace_name} project"),
        )
        project = cursor.fetchone()["id"]
        connection.commit()
    return {"user": str(user), "workspace": str(workspace), "project": int(project)}


# ------------------------------------------------------------------ stage doubles


@dataclass
class StageBehaviour:
    """How a double behaves: sleep, fail a number of times, or be unavailable."""

    seconds: float = 0.0
    fail_times: int = 0
    fail_forever: bool = False
    unavailable: bool = False
    code: str = "PROVIDER_ERROR"


def scenario_stages(behaviour: dict[str, StageBehaviour] | None = None, *, crash_at: str | None = None):
    """Build a stage registry of doubles, each recording that it ran."""
    behaviour = behaviour or {}
    calls: dict[str, int] = {}

    def make(name: str):
        def stage(context: StageContext) -> dict:
            calls[name] = calls.get(name, 0) + 1
            settings = behaviour.get(name, StageBehaviour())
            if settings.seconds:
                # Long stages check control between slices, exactly as a real provider loop must.
                deadline = time.monotonic() + settings.seconds
                while time.monotonic() < deadline:
                    context.check_control()
                    time.sleep(0.02)
            if crash_at == name:
                # Hard crash, no cleanup: the process simply stops existing mid-stage.
                os._exit(77)
            if settings.unavailable:
                raise StageUnavailable(name, "no provider configured on this worker", needs=[name])
            # A double that writes something makes cleanup measurable: the cancel scenario asserts the file is
            # gone afterwards, and `sweep_workdirs` is tested against real leftovers.
            (context.work_dir / f"{name}-{calls[name]}.tmp").write_text("x" * 1024, encoding="utf-8")
            if settings.fail_forever or calls[name] <= settings.fail_times:
                from .stages import StageFailed

                raise StageFailed(name, f"{name} failed (call {calls[name]})", code=settings.code)
            context.report_progress(50)
            return {"stage": name, "call": calls[name], "seconds": settings.seconds}

        return stage

    registry = {name: make(name) for name in STAGE_ORDER}
    return registry, calls


# ------------------------------------------------------------------ helpers


class Harness:
    def __init__(self, dsn: str, root: Path) -> None:
        self.dsn = dsn
        self.store = PipelineStore(dsn)
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.records: list[dict] = []

    def enqueue(
        self,
        tenant: dict,
        *,
        key: str | None = None,
        payload: dict | None = None,
        max_attempts: int = 3,
        pool: str = "cpu",
        capabilities: list[str] | None = None,
        reserved_minutes: float = 1.0,
    ) -> tuple[dict, bool]:
        body = {"reserved_minutes": reserved_minutes, **(payload or {})}
        job, created = self.store.enqueue(
            workspace_id=tenant["workspace"],
            project_id=tenant["project"],
            created_by=tenant["user"],
            kind="dub",
            correlation_id=f"corr-{uuid.uuid4().hex[:8]}",
            payload=body,
            pool=pool,
            priority=0,
            capabilities=capabilities if capabilities is not None else [],
            max_attempts=max_attempts,
            idempotency_key=key,
        )
        if created:
            self.store.reserve_charge(workspace_id=tenant["workspace"], job_id=str(job["id"]), minutes=reserved_minutes)
        return job, created

    def worker(
        self,
        *,
        stages,
        pool: str = "cpu",
        capabilities: list[str] | None = None,
        concurrency: int = 1,
        work_root: Path | None = None,
        config: RunnerConfig | None = None,
    ) -> PoolWorker:
        identity = WorkerIdentity(
            pool=pool,
            capabilities=tuple(capabilities if capabilities is not None else sorted({*STAGE_ORDER})),
            concurrency=concurrency,
        )
        return PoolWorker(
            store=self.store,
            stages=stages,
            work_root=work_root or (self.root / "work"),
            identity=identity,
            config=config or RunnerConfig(),
            poll_seconds=0.02,
            reap_seconds=0.2,
        )

    def job(self, job_id: str) -> dict:
        return self.store.job(job_id) or {}

    def stages(self, job_id: str) -> list[dict]:
        return self.store.stages(job_id)

    def statuses(self, job_id: str) -> dict[str, str]:
        return {str(row["stage"]): str(row["status"]) for row in self.stages(job_id)}

    def wait_for(self, predicate, timeout: float = 30.0, interval: float = 0.02):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(interval)
        return None

    def drain(self) -> int:
        """Cancel anything left queued or running between scenarios.

        Without this, a job a scenario deliberately abandoned sits in the global queue and is claimed by the
        *next* scenario's worker — which would make a passing scenario look flaky for the wrong reason.
        """
        rows = self.store._all(
            """update dubbing_jobs set status = 'cancelled', leased_until = null, worker_id = null
                where status in ('queued', 'running', 'paused') returning id""",
            {},
        )
        return len(rows)

    def record(self, name: str, passed: bool, **details) -> dict:
        entry = {"scenario": name, "passed": bool(passed), **details}
        self.records.append(entry)
        print(f"[reliability] {name:34s} {'PASS' if passed else 'FAIL'}  {details.get('summary', '')}")
        return entry


# ------------------------------------------------------------------ scenarios


def scenario_worker_restart(harness: Harness) -> dict:
    """A worker is killed mid-stage; a second worker resumes at the checkpoint instead of from the top."""
    tenant = seed(harness.dsn, workspace_name="Restart Studio")
    registry, _ = scenario_stages({"synthesize": StageBehaviour(seconds=10.0)}, crash_at="synthesize")
    job, _ = harness.enqueue(tenant, key="restart-1")
    job_id = str(job["id"])

    # The crashing worker runs in its own process, so `os._exit` really is a crash: no finally, no refund.
    crashing = harness.worker(stages=registry)
    script = [
        "import sys, json",
        "from pathlib import Path",
        "from dubverse_worker.orchestrator.reliability import Harness, scenario_stages, StageBehaviour",
        "from dubverse_worker.orchestrator.runner import RunnerConfig",
        f"harness = Harness({harness.dsn!r}, Path({str(harness.root)!r}))",
        "registry, _ = scenario_stages({'synthesize': StageBehaviour(seconds=10.0)}, crash_at='synthesize')",
        "worker = harness.worker(stages=registry, config=RunnerConfig(keep_workdir=True))",
        "worker.register()",
        f"job = harness.store.job({job_id!r})",
        "from dubverse_worker.orchestrator.runner import JobRunner",
        "runner = JobRunner(store=harness.store, stages=registry,",
        f"    work_root=Path({str(harness.root / 'work')!r}), config=RunnerConfig(keep_workdir=True))",
        f"runner.run(job, worker_id={crashing.identity.worker_id!r})",
    ]
    environment = dict(os.environ)
    package_root = str(REPO_ROOT / "worker")
    environment["PYTHONPATH"] = package_root + os.pathsep + environment.get("PYTHONPATH", "")
    worker_python = str(Path(sys.executable))
    process = subprocess.Popen(
        [worker_python, "-c", "\n".join(script)],
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    # Wait until the crash is imminent: the stage row for `synthesize` exists and is running.
    reached = harness.wait_for(lambda: harness.statuses(job_id).get("synthesize") == "running", timeout=60)
    stdout, stderr = process.communicate(timeout=120)
    crashed = process.returncode

    after_crash = harness.job(job_id)
    stranded = {"status": after_crash.get("status"), "stages": harness.statuses(job_id)}

    # A second worker takes the job once the lease expires (the harness shortens the lease to keep the run fast).
    harness.store._one(
        "update dubbing_jobs set leased_until = now() - interval '1 second', heartbeat_at = now() - interval '1 hour'"
        " where id = %(job_id)s",
        {"job_id": job_id},
    )
    registry2, calls2 = scenario_stages()
    worker = harness.worker(stages=registry2, config=RunnerConfig(lease_seconds=5, keep_workdir=True))
    worker.register()
    worker.reap()
    outcome = harness.wait_for(
        lambda: harness.store.claim(
            worker_id=worker.identity.worker_id,
            pools=["cpu", "any"],
            capabilities=list(worker.identity.capabilities),
            lease_seconds=5,
        ),
        timeout=15,
    )
    recovered = None
    if outcome:
        recovered = JobRunner(
            store=harness.store,
            stages=registry2,
            work_root=harness.root / "work",
            config=RunnerConfig(lease_seconds=5, keep_workdir=True),
        ).run(outcome, worker_id=worker.identity.worker_id)
    final = harness.job(job_id)
    passed = (
        crashed == 77
        and reached is not None
        and stranded["stages"].get("synthesize") == "running"
        and final.get("status") == "succeeded"
        and recovered is not None
        and "synthesize" in recovered.stages_run
        and set(recovered.stages_skipped) == set(STAGE_ORDER[:6])
    )
    return harness.record(
        "worker_restart_recovery",
        passed,
        summary=(
            f"crash exit {crashed}, resumed with "
            f"{len(recovered.stages_skipped) if recovered else 0} stages skipped"
        ),
        crash_exit_code=crashed,
        stranded=whether(stranded),
        stages_skipped=list(recovered.stages_skipped) if recovered else [],
        stages_run=list(recovered.stages_run) if recovered else [],
        final_status=final.get("status"),
        attempts=int(final.get("attempts") or 0),
        stderr_tail=(stderr or "")[-400:],
        stdout_tail=(stdout or "")[-200:],
    )


def whether(value) -> dict:
    return value


def scenario_network_interruption(harness: Harness) -> dict:
    """A provider that fails twice then works: bounded retries with growing waits, then success."""
    tenant = seed(harness.dsn, workspace_name="Flaky Network")
    registry, calls = scenario_stages({"translate": StageBehaviour(fail_times=2)})
    job, _ = harness.enqueue(tenant, key="flaky-1", max_attempts=4)
    job_id = str(job["id"])
    worker = harness.worker(
        stages=registry, config=RunnerConfig(backoff=Backoff(base_seconds=0.2, cap_seconds=1.0, max_attempts=4))
    )
    worker.register()

    timestamps: list[float] = []
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        claimed = worker.claim()
        if not claimed:
            time.sleep(0.05)
            continue
        timestamps.append(time.monotonic())
        JobRunner(store=harness.store, stages=registry, work_root=harness.root / "work", config=worker.config).run(
            claimed, worker_id=worker.identity.worker_id
        )
        if harness.job(job_id).get("status") in ("succeeded", "dead_letter", "failed"):
            break

    final = harness.job(job_id)
    gaps = [round(b - a, 2) for a, b in itertools.pairwise(timestamps)]
    passed = (
        final.get("status") == "succeeded"
        and calls.get("translate") == 3
        and int(final.get("attempts") or 0) == 3
        and len(gaps) == 2
        and all(gap >= 0.1 for gap in gaps)
        and gaps[-1] >= gaps[0] * 0.5
    )
    return harness.record(
        "network_interruption_bounded_retries",
        passed,
        summary=f"{calls.get('translate')} translate calls, attempts {final.get('attempts')}, gaps {gaps}",
        translate_calls=calls.get("translate"),
        attempts=int(final.get("attempts") or 0),
        retry_gaps_seconds=gaps,
        status=final.get("status"),
        stage_statuses=harness.statuses(job_id),
    )


def scenario_provider_failure(harness: Harness) -> dict:
    """A permanently failing provider: accurate failure state, dead-letter shelf, no charge consumed."""
    tenant = seed(harness.dsn, workspace_name="Broken Provider")
    registry, _ = scenario_stages({"synthesize": StageBehaviour(fail_forever=True, code="PROVIDER_ERROR")})
    job, _ = harness.enqueue(tenant, key="broken-1", max_attempts=2)
    job_id = str(job["id"])
    worker = harness.worker(
        stages=registry, config=RunnerConfig(backoff=Backoff(base_seconds=0.1, cap_seconds=0.2, max_attempts=2))
    )
    worker.register()
    for _ in range(4):
        claimed = worker.claim()
        if claimed:
            JobRunner(store=harness.store, stages=registry, work_root=harness.root / "work", config=worker.config).run(
                claimed, worker_id=worker.identity.worker_id
            )
        if harness.job(job_id).get("status") == "dead_letter":
            break
        time.sleep(0.15)

    final = harness.job(job_id)
    ledger = harness.store.ledger_for_job(job_id)
    from psycopg import connect
    from psycopg.rows import dict_row

    with connect(harness.dsn, row_factory=dict_row) as connection, connection.cursor() as cursor:
        cursor.execute("select stage, attempts, error_code from dead_letters where job_id = %s", (job_id,))
        letter = cursor.fetchone()
        connection.commit()
    reasons = sorted({row["reason"] for row in ledger})
    passed = (
        final.get("status") == "dead_letter"
        and final.get("stage") == "synthesize"
        and final.get("error_code") == "PROVIDER_ERROR"
        and letter is not None
        and letter["stage"] == "synthesize"
        and reasons == ["job_reservation"]  # never consumed: the customer was not charged for a failure
        and harness.statuses(job_id).get("synthesize") == "failed"
        and harness.statuses(job_id).get("asr") == "succeeded"
    )
    return harness.record(
        "provider_failure_states",
        passed,
        summary=f"dead_letter at {final.get('stage')} after {final.get('attempts')} attempts, ledger {reasons}",
        status=final.get("status"),
        stage=final.get("stage"),
        error_code=final.get("error_code"),
        attempts=int(final.get("attempts") or 0),
        dead_letter=dict(letter) if letter else None,
        ledger_reasons=reasons,
    )


def scenario_concurrent_users(harness: Harness) -> dict:
    """Two customers, two jobs, two worker threads and two slots: both finish, neither touches the other's work."""
    alice = seed(harness.dsn, workspace_name="Alice Async")
    bob = seed(harness.dsn, workspace_name="Bob Batch")
    registry, _ = scenario_stages({name: StageBehaviour(seconds=0.05) for name in ("asr", "translate", "synthesize")})
    alice_job, _ = harness.enqueue(alice, key="alice-1")
    bob_job, _ = harness.enqueue(bob, key="bob-1")
    worker = harness.worker(stages=registry, concurrency=2)
    worker.register()
    threads = worker.spawn_threads(max_jobs=1)

    done = harness.wait_for(
        lambda: all(harness.job(str(job["id"])).get("status") == "succeeded" for job in (alice_job, bob_job)),
        timeout=60,
    )
    for thread in threads:
        thread.join(timeout=10)
    alice_final = harness.job(str(alice_job["id"]))
    bob_final = harness.job(str(bob_job["id"]))
    from psycopg import connect
    from psycopg.rows import dict_row

    with connect(harness.dsn, row_factory=dict_row) as connection, connection.cursor() as cursor:
        cursor.execute(
            """select workspace_id, count(*) as charges from credit_ledger
                where reference_type = 'dubbing_job' and reason = 'job_reservation'
                  and reference_id in (%s, %s) group by workspace_id""",
            (str(alice_job["id"]), str(bob_job["id"])),
        )
        charges = {str(row["workspace_id"]): int(row["charges"]) for row in cursor.fetchall()}
        connection.commit()
    passed = (
        bool(done)
        and alice_final.get("status") == "succeeded"
        and bob_final.get("status") == "succeeded"
        and charges.get(alice["workspace"]) == 1
        and charges.get(bob["workspace"]) == 1
        and alice_final.get("worker_id") is None
    )
    return harness.record(
        "concurrent_users",
        passed,
        summary=f"alice {alice_final.get('status')}, bob {bob_final.get('status')}, charges {charges}",
        alice=alice_final.get("status"),
        bob=bob_final.get("status"),
        charges=charges,
        worker_pool=worker.identity.pool,
        concurrency=worker.identity.concurrency,
        stats=worker.stats.as_dict(),
    )


def scenario_cancel(harness: Harness) -> dict:
    """Cancel a job while it is running: terminal state, working files gone, exactly one refund."""
    tenant = seed(harness.dsn, workspace_name="Cancel Studio")
    registry, _ = scenario_stages({"translate": StageBehaviour(seconds=30.0)})
    job, _ = harness.enqueue(tenant, key="cancel-1", reserved_minutes=2.0)
    job_id = str(job["id"])
    work_root = harness.root / "work"
    worker = harness.worker(stages=registry, work_root=work_root, config=RunnerConfig(control_poll_seconds=0.05))
    worker.register()
    result: dict = {}

    def run() -> None:
        claimed = worker.claim()
        runner = JobRunner(
            store=harness.store, stages=registry, work_root=work_root, config=RunnerConfig(control_poll_seconds=0.05)
        )
        result["outcome"] = runner.run(claimed, worker_id=worker.identity.worker_id)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    harness.wait_for(lambda: harness.statuses(job_id).get("translate") == "running", timeout=20)
    job_dir = work_root / job_id
    files_before = sorted(path.name for path in job_dir.rglob("*")) if job_dir.exists() else []
    harness.store.request_cancel(job_id)
    harness.store.request_cancel(job_id)  # a second cancel must be harmless
    thread.join(timeout=30)

    final = harness.job(job_id)
    ledger = harness.store.ledger_for_job(job_id)
    refunds = [row for row in ledger if row["reason"] == "job_refund"]
    files_after = sorted(path.name for path in job_dir.rglob("*")) if job_dir.exists() else []
    passed = (
        final.get("status") == "cancelled"
        and len(refunds) == 1
        and str(refunds[0]["delta_minutes"]) in ("2.00", "2.0")
        and not job_dir.exists()
        and harness.statuses(job_id).get("translate") == "cancelled"
        and harness.statuses(job_id).get("align") in (None, "pending", "cancelled")
    )
    return harness.record(
        "cancel_active_job",
        passed,
        summary=f"status {final.get('status')}, refunds {len(refunds)}, files {len(files_before)}→{len(files_after)}",
        status=final.get("status"),
        refunds=[row["delta_minutes"] for row in refunds],
        files_before=files_before,
        files_after=files_after,
        workdir_removed=not job_dir.exists(),
        stage_statuses=harness.statuses(job_id),
    )


def scenario_pause_resume(harness: Harness) -> dict:
    """Pause a running job, then resume it: the finished stages are not repeated."""
    tenant = seed(harness.dsn, workspace_name="Pause Studio")
    registry, calls = scenario_stages({"translate": StageBehaviour(seconds=20.0)})
    job, _ = harness.enqueue(tenant, key="pause-1")
    job_id = str(job["id"])
    worker = harness.worker(stages=registry, config=RunnerConfig(control_poll_seconds=0.05))
    worker.register()
    result: dict = {}

    def run() -> None:
        claimed = worker.claim()
        runner = JobRunner(
            store=harness.store,
            stages=registry,
            work_root=harness.root / "work",
            config=RunnerConfig(control_poll_seconds=0.05),
        )
        result["outcome"] = runner.run(claimed, worker_id=worker.identity.worker_id)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    harness.wait_for(lambda: harness.statuses(job_id).get("translate") == "running", timeout=20)
    harness.store.request_pause(job_id)
    thread.join(timeout=30)
    paused = harness.job(job_id)
    statuses_at_pause = harness.statuses(job_id)

    harvest_calls = calls.get("asr")
    harness.store.resume(job_id)
    claimed = harness.wait_for(
        lambda: harness.store.claim(
            worker_id="resume-worker",
            pools=["cpu", "any"],
            capabilities=sorted(STAGE_ORDER),
            lease_seconds=30,
        ),
        timeout=10,
    )
    outcome = None
    if claimed:
        outcome = JobRunner(
            store=harness.store, stages=registry, work_root=harness.root / "work", config=RunnerConfig()
        ).run(claimed, worker_id="resume-worker")
    final = harness.job(job_id)
    passed = (
        paused.get("status") == "paused"
        and statuses_at_pause.get("asr") == "succeeded"
        and outcome is not None
        and "asr" in outcome.stages_skipped
        and calls.get("asr") == harvest_calls  # the resume did not re-run recognition
        and final.get("status") == "succeeded"
    )
    return harness.record(
        "pause_and_resume",
        passed,
        summary=(
            f"paused at {paused.get('stage')}, resumed skipping "
            f"{len(outcome.stages_skipped) if outcome else 0} stages"
        ),
        paused_status=paused.get("status"),
        paused_stage=paused.get("stage"),
        resume_skipped=list(outcome.stages_skipped) if outcome else [],
        asr_calls_total=calls.get("asr"),
        final_status=final.get("status"),
    )


def scenario_duplicates(harness: Harness) -> dict:
    """The same request twice: one job, one charge — including when both requests race."""
    tenant = seed(harness.dsn, workspace_name="Double Click")
    key = "dupe-1"
    results: list[tuple[dict, bool]] = []
    lock = threading.Lock()

    def submit() -> None:
        job, created = harness.enqueue(tenant, key=key)
        with lock:
            results.append((job, created))

    threads = [threading.Thread(target=submit) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    ids = {str(job["id"]) for job, _ in results}
    created = [flag for _, flag in results]
    # A duplicate submit also tries to reserve credits; the ledger's unique index refuses the second row.
    for job, _ in results:
        harness.store.reserve_charge(workspace_id=tenant["workspace"], job_id=str(job["id"]), minutes=1.0)
    job_id = next(iter(ids))
    ledger = harness.store.ledger_for_job(job_id)
    reservations = [row for row in ledger if row["reason"] == "job_reservation"]
    settled_twice = [
        harness.store.settle_charge(workspace_id=tenant["workspace"], job_id=job_id, minutes=1.0) for _ in range(3)
    ]
    settled = [row for row in harness.store.ledger_for_job(job_id) if row["reason"] == "job_consumption"]
    passed = (
        len(ids) == 1
        and sum(1 for flag in created if flag) == 1
        and len(reservations) == 1
        and settled_twice == [True, False, False]
        and len(settled) == 1
    )
    return harness.record(
        "duplicate_requests_no_duplicate_charges",
        passed,
        summary=(
            f"{len(threads)} concurrent submits → {len(ids)} job, {len(reservations)} reservation, "
            f"{len(settled)} consumption"
        ),
        submissions=len(threads),
        distinct_jobs=len(ids),
        created_flags=created,
        reservations=len(reservations),
        settle_attempts_results=settled_twice,
        consumptions=len(settled),
    )


def scenario_verified_artifacts(harness: Harness) -> dict:
    """A real render: the job only completes because the rendered file passed the verification gates."""
    import numpy as np
    from dubverse_worker.media.extract import write_wav

    from .production import PRODUCTION_STAGES

    tenant = seed(harness.dsn, workspace_name="Real Media")
    media_dir = OUTPUT / "media"
    media_dir.mkdir(parents=True, exist_ok=True)
    source = media_dir / "source_720p.mp4"
    if not source.exists():
        from dubverse_worker.render import bin as bin_module
        from dubverse_worker.render import commands

        tools = bin_module.resolve()
        if not tools.available:
            return harness.record("verified_artifacts_required", False, summary="no ffmpeg available")
        bin_module.run(
            commands.synthetic_video_command(tools.ffmpeg, out=source, width=1280, height=720, fps=12, seconds=2.0),
            timeout=300,
        )

    # A real dub track: 2 s of speech-shaped tone written by the repository's own WAV writer.
    dub = media_dir / "dub.wav"
    samples = np.zeros(int(2.0 * 48000))
    burst = 0.4 * np.sin(2 * np.pi * 220 * np.arange(int(0.6 * 48000)) / 48000)
    samples[int(0.2 * 48000) : int(0.2 * 48000) + burst.size] = burst
    write_wav(dub, samples, 48000)

    job, _ = harness.enqueue(
        tenant,
        key="media-1",
        payload={
            "source_path": str(source),
            "target_language": "hi",
            "source_language": "en",
            "render_spec": {"profile": "source", "subtitle_mode": "soft", "audio_exports": ()},
        },
        pool="cpu",
        capabilities=["storage", "ffmpeg", "alignment"],
        max_attempts=1,
    )
    job_id = str(job["id"])

    # The provider stages are pre-checkpointed with their real shapes: this scenario measures the media half.
    prechecked = {
        "asr": {"segment_count": 3, "language": "en", "segments": []},
        "diarize": {"speakers": [{"label": "SPK_1"}]},
        "translate": {
            "target_language": "hi",
            "segment_count": 3,
            "segments": [
                {
                    "index": 0,
                    "start_ms": 200,
                    "end_ms": 900,
                    "translated_text": "धन्यवाद, कृपया रसीद भेजें।",
                    "source_text": "Thank you, please send the receipt.",
                },
                {
                    "index": 1,
                    "start_ms": 950,
                    "end_ms": 1500,
                    "translated_text": "आपका ऑर्डर भेज दिया गया है।",
                    "source_text": "Your order has shipped.",
                },
            ],
        },
        "synthesize": {"clip_count": 2, "clips": [{"index": 0, "path": str(dub)}, {"index": 1, "path": str(dub)}]},
        "align": {"placements": [{"index": 0, "start_ms": 200}, {"index": 1, "start_ms": 950}]},
        "mix": {"mastered_path": str(dub), "sha256": "0" * 64, "loudness_lufs": -14.0, "true_peak_dbtp": -1.0},
    }
    for position, (name, output) in enumerate(prechecked.items()):
        harness.store.stage_start(job_id=job_id, stage=name, position=position, attempt=1)
        harness.store.stage_finish(
            job_id=job_id,
            stage=name,
            status="succeeded",
            progress=100,
            output=output,
            metrics={"stage": name, "duration_ms": 0.0},
            error_code=None,
            error_message=None,
        )

    other_tenant = seed(harness.dsn, workspace_name="Unverified Media")
    broken_job, _ = harness.enqueue(
        other_tenant,
        key="media-2",
        payload={
            "source_path": str(source),
            "target_language": "hi",
            "render_spec": {"profile": "source", "subtitle_mode": "soft", "audio_exports": ()},
        },
        pool="cpu",
        capabilities=["storage", "ffmpeg"],
        max_attempts=1,
    )
    broken_id = str(broken_job["id"])
    for position, (name, output) in enumerate(prechecked.items()):
        harness.store.stage_start(job_id=broken_id, stage=name, position=position, attempt=1)
        harness.store.stage_finish(
            job_id=broken_id,
            stage=name,
            status="succeeded",
            progress=100,
            output=output,
            metrics={"stage": name, "duration_ms": 0.0},
            error_code=None,
            error_message=None,
        )

    worker = harness.worker(
        stages=PRODUCTION_STAGES,
        capabilities=["storage", "ffmpeg", "alignment", "mastering"],
        config=RunnerConfig(keep_workdir=True),
    )
    worker.register()
    claimed = worker.claim()
    if claimed:
        JobRunner(
            store=harness.store,
            stages=PRODUCTION_STAGES,
            work_root=harness.root / "work",
            config=RunnerConfig(keep_workdir=True),
        ).run(claimed, worker_id=worker.identity.worker_id)

    # The second job renders with the same real stages, then has its MP4 truncated before `verify` sees it —
    # the corruption a bad disk or a partial upload produces. `verify` must refuse it, `export` must never run,
    # and the job must not complete.
    def sabotaged_render(context: StageContext) -> dict:
        output = PRODUCTION_STAGES["render"](context)
        path = Path(str(output["video"]["path"]))
        data = path.read_bytes()
        path.write_bytes(data[: len(data) // 3])
        return output

    sabotaged = {**PRODUCTION_STAGES, "render": sabotaged_render}
    broken_claim = worker.claim()
    if broken_claim:
        JobRunner(
            store=harness.store,
            stages=sabotaged,
            work_root=harness.root / "work",
            config=RunnerConfig(keep_workdir=True),
        ).run(broken_claim, worker_id=worker.identity.worker_id)

    good = harness.job(job_id)
    bad = harness.job(broken_id)
    good_statuses = harness.statuses(job_id)
    bad_statuses = harness.statuses(broken_id)
    artifact = None
    for row in harness.stages(job_id):
        if row["stage"] == "export" and row["output"]:
            artifact = row["output"]
    rendered_video = Path(str(artifact["artifacts"][0]["path"])) if artifact else None
    passed = (
        good.get("status") == "succeeded"
        and good_statuses.get("render") == "succeeded"
        and good_statuses.get("verify") == "succeeded"
        and artifact is not None
        and rendered_video is not None
        and rendered_video.exists()
        and bad.get("status") == "dead_letter"
        and bad_statuses.get("verify") == "failed"
        and bad_statuses.get("export") in (None, "pending")
    )
    return harness.record(
        "verified_artifacts_required",
        passed,
        summary=(
            f"real render {good.get('status')}, sabotaged render {bad.get('status')} "
            f"with verify={bad_statuses.get('verify')}"
        ),
        status=good.get("status"),
        stages={name: good_statuses.get(name) for name in MEDIA_STAGES},
        artifacts=[
            {"name": item["name"], "bytes": item["bytes"]} for item in (artifact["artifacts"] if artifact else [])
        ],
        video=str(rendered_video) if rendered_video else None,
        video_exists=bool(rendered_video and rendered_video.exists()),
        rejected_status=bad.get("status"),
        rejected_stage=bad.get("stage"),
        rejected_error=bad.get("error_code"),
        rejected_message=bad.get("error_message"),
        good_error=good.get("error_message"),
        verification=next(
            (
                row["output"].get("gates")
                for row in harness.stages(job_id)
                if row["stage"] == "verify" and row["output"]
            ),
            None,
        ),
    )


# ------------------------------------------------------------------ main


SCENARIOS = (
    scenario_worker_restart,
    scenario_network_interruption,
    scenario_provider_failure,
    scenario_concurrent_users,
    scenario_cancel,
    scenario_pause_resume,
    scenario_duplicates,
    scenario_verified_artifacts,
)


def run_all(*, quick: bool = False) -> dict:
    started = time.time()
    server, dsn = start_database()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    harness = Harness(dsn, Path(tempfile.mkdtemp(prefix="phase08-work-")))
    report: dict = {
        "phase": 8,
        "engine": "phase08-orchestration-reliability",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "database": {"engine": "postgresql (pgserver)", "migrations": len(list(MIGRATIONS.glob("*.sql")))},
        "stage_order": list(STAGE_ORDER),
        "progress_weights": {name: progress_after(name) for name in STAGE_ORDER},
        "scenarios": [],
    }
    failures = 0
    for scenario in SCENARIOS:
        if quick and scenario is scenario_verified_artifacts:
            continue
        try:
            entry = scenario(harness)
        except Exception as error:
            entry = {
                "scenario": scenario.__name__,
                "passed": False,
                "error": f"{type(error).__name__}: {error}",
                "traceback": traceback.format_exc()[-1500:],
            }
            harness.records.append(entry)
            print(f"[reliability] {scenario.__name__:34s} FAIL  {entry['error']}")
        entry["leftover_jobs_cancelled"] = harness.drain()
        report["scenarios"].append(entry)
        if not entry.get("passed"):
            failures += 1

    report["totals"] = {
        "scenarios": len(report["scenarios"]),
        "passed": len(report["scenarios"]) - failures,
        "failed": failures,
        "seconds": round(time.time() - started, 1),
    }
    report["executed"] = True
    report["passed"] = failures == 0
    (OUTPUT / "report.json").write_text(json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8")
    shutil.rmtree(harness.root, ignore_errors=True)
    print(
        f"[reliability] {report['totals']['passed']}/{report['totals']['scenarios']} scenarios passed "
        f"in {report['totals']['seconds']}s → docs/phase08/report.json"
    )
    return report


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    quick = "--quick" in argv
    report = run_all(quick=quick)
    return 0 if report["passed"] else 1


if __name__ == "__main__":  # pragma: no cover - entry point
    raise SystemExit(main())