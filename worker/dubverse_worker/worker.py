"""The worker's event loop.

Behaviour that matters:

  * a job is claimed **only** when readiness says the process can actually process it, so an
    unconfigured deployment never takes work it cannot finish (rule R3);
  * an idle loop logs at debug and sleeps for `WORKER_POLL_SECONDS` — no busy-wait;
  * `SIGTERM`/`SIGINT` stop the loop after the current job rather than mid-mux.
"""

from __future__ import annotations

import contextlib
import signal
import threading
from collections.abc import Callable
from dataclasses import dataclass

from .config import WorkerConfig
from .log import log_event
from .pipeline import Pipeline, run_job
from .queue import JobQueue
from .readiness import ReadinessReport


@dataclass
class LoopState:
    claimed: int = 0
    completed: int = 0
    failed: int = 0
    skipped_unready: int = 0
    stopping: bool = False


class WorkerLoop:
    def __init__(
        self,
        *,
        config: WorkerConfig,
        queue: JobQueue,
        pipeline_factory: Callable[[], Pipeline],
        readiness: Callable[[], ReadinessReport],
        logger,
        sleep: Callable[[float], None] | None = None,
        transcribe_factory: Callable[[], object] | None = None,
        can_dub: Callable[[], bool] | None = None,
        translate_factory: Callable[[], object] | None = None,
        synthesize_factory: Callable[[], object] | None = None,
        dub_factory: Callable[[], object] | None = None,
    ) -> None:
        self.config = config
        self.queue = queue
        self.pipeline_factory = pipeline_factory
        self.readiness = readiness
        self.log = logger
        # Phase 03: transcription jobs run on a worker that only has ASR. Anything that needs the full
        # pipeline is released (not failed) when this deployment cannot dub (rule R3).
        self.transcribe_factory = transcribe_factory
        self.can_dub = can_dub or (lambda: True)
        # Phase 04: translation jobs run on their own runner so a worker with MT but no ASR/TTS can
        # still translate an existing transcript.
        self.translate_factory = translate_factory
        # Phase 05: the same for synthesis — a worker with a voice model and no MT can speak a transcript
        # that is already translated.
        self.synthesize_factory = synthesize_factory
        self.dub_factory = dub_factory
        # Which single-stage kind this worker claims when the full pipeline is unavailable alternates, so a
        # deployment that can translate *and* speak does not starve one queue behind the other.
        self._single_stage_cursor = 0
        self.state = LoopState()
        self._sleep = sleep
        self._stop = threading.Event()

    def request_stop(self, *_args) -> None:
        self.state.stopping = True
        self._stop.set()

    def _sleep_for(self, seconds: float) -> None:
        if self._sleep is not None:
            self._sleep(seconds)
            return
        self._stop.wait(seconds)

    def run_once(self) -> bool:
        """One iteration. Returns True when a job was claimed."""
        report = self.readiness()
        claim_kind: str | None = None
        if not report.ready:
            # Only ASR is missing. Translation and synthesis do not need ASR for the work itself (QA
            # lexical checking degrades honestly), so this worker claims one of those kinds — and the
            # typed claim is what keeps it from stealing a job it cannot finish.
            only_asr_missing = bool(report.blocking_failures) and all(
                failure.name == "asr" for failure in report.blocking_failures
            )
            claim_kind = self._single_stage_kind(report) if only_asr_missing else None
            if claim_kind is None:
                self.state.skipped_unready += 1
                log_event(
                    self.log,
                    "warn",
                    "worker.not_ready",
                    failures=[check.name for check in report.blocking_failures],
                    details=[check.detail for check in report.blocking_failures],
                )
                return False

        job = self.queue.claim(claim_kind)
        if job is None:
            return False

        self.state.claimed += 1
        log_event(
            self.log,
            "info",
            "job.claimed",
            jobId=job.id,
            correlationId=job.correlation_id,
            projectId=job.project_id,
            attempts=job.attempts,
        )

        from .transcribe_job import is_transcribe_job
        from .translate_job import is_translate_job
        from .tts_job import is_synthesize_job

        if is_synthesize_job(job):
            if self.synthesize_factory is None:
                self.queue.fail(
                    job,
                    stage="synthesize",
                    code="SYNTHESIZE_RUNNER_MISSING",
                    message="this worker has no synthesis runner configured",
                )
                self.state.failed += 1
                return True
            from .errors import ProviderNotConfigured

            try:
                runner = self.synthesize_factory()
                runner.run(job, queue=self.queue)
            except ProviderNotConfigured:
                # The job was released by the runner; nothing was attempted and no retry was burned.
                self.state.skipped_unready += 1
            except Exception:
                self.state.failed += 1
            else:
                self.state.completed += 1
            return True

        if is_translate_job(job):
            if self.translate_factory is None:
                self.queue.fail(
                    job,
                    stage="translate",
                    code="TRANSLATE_RUNNER_MISSING",
                    message="this worker has no translation runner configured",
                )
                self.state.failed += 1
                return True
            from .errors import ProviderNotConfigured

            try:
                runner = self.translate_factory()
                runner.run(job, queue=self.queue)
            except ProviderNotConfigured:
                # The job was released by the runner; nothing was attempted and no retry was burned.
                self.state.skipped_unready += 1
            except Exception:
                self.state.failed += 1
            else:
                self.state.completed += 1
            return True

        if is_transcribe_job(job) or not self.can_dub():
            if is_transcribe_job(job) and self.transcribe_factory is None:
                self.queue.fail(
                    job,
                    stage="transcribe",
                    code="TRANSCRIBE_RUNNER_MISSING",
                    message="this worker has no transcription runner configured",
                )
                self.state.failed += 1
                return True

            if not is_transcribe_job(job):
                # A dubbing job on a worker that cannot translate/synthesize: put it back, queue intact.
                release = getattr(self.queue, "release", None)
                if callable(release):
                    release(
                        job,
                        stage="pipeline",
                        code="PROVIDER_NOT_CONFIGURED",
                        message="this worker has no translation/synthesis provider; the job stays queued",
                    )
                self.state.skipped_unready += 1
                return True

            runner = self.transcribe_factory()
            try:
                runner.run(job, queue=self.queue)
            except Exception:
                self.state.failed += 1
            else:
                self.state.completed += 1
            return True

        if self.dub_factory is not None:
            outcome = self.dub_factory().run(job, queue=self.queue)
            if outcome is not None and outcome.status == "succeeded":
                self.state.completed += 1
            elif outcome is not None and outcome.status == "dead_letter":
                self.state.failed += 1
            else:
                self.state.skipped_unready += 1
            return True

        pipeline = self.pipeline_factory()
        result = run_job(job, queue=self.queue, pipeline=pipeline, log=self.log)
        if result is None:
            self.state.failed += 1
        else:
            self.state.completed += 1
        return True

    def _single_stage_kind(self, report: ReadinessReport) -> str | None:
        """Pick the single-stage job kind this deployment can finish without ASR.

        Both translation and synthesis qualify, so the choice alternates per claim: a worker configured for
        both serves both queues instead of living on whichever branch was written first.
        """
        options: list[str] = []
        mt_check = report.check("mt")
        tts_check = report.check("tts")
        if self.translate_factory is not None and mt_check is not None and mt_check.ok:
            options.append("translate")
        if self.synthesize_factory is not None and tts_check is not None and tts_check.ok:
            options.append("synthesize")
        if not options:
            return None
        kind = options[self._single_stage_cursor % len(options)]
        self._single_stage_cursor += 1
        return kind

    def run_forever(self) -> LoopState:
        log_event(
            self.log,
            "info",
            "worker.started",
            workerId=self.config.worker_id,
            pollSeconds=self.config.poll_interval_seconds,
        )
        while not self.state.stopping:
            claimed = self.run_once()
            if not claimed:
                self._sleep_for(self.config.poll_interval_seconds)
        log_event(self.log, "info", "worker.stopped", **vars(self.state))
        return self.state

    def install_signal_handlers(self) -> None:
        for sig in (signal.SIGTERM, signal.SIGINT):
            # Not in the main thread (tests / embedded use): the caller stops the loop itself.
            with contextlib.suppress(ValueError):
                signal.signal(sig, self.request_stop)
