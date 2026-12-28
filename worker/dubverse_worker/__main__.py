"""Entrypoint: `python -m dubverse_worker`.

Starts two things in one process:

  1. the HTTP surface (`/health`, `/ready`, `/version`) via uvicorn, so orchestration can probe it;
  2. the job loop in a daemon thread (disable with `WORKER_RUN_LOOP=false` for health-only probes).

Startup is fail-closed: an invalid environment raises `ConfigError` and the process exits non-zero
with the list of problems — it never starts half-configured.
"""

from __future__ import annotations

import os
import sys

from .adapters import resolve_adapters
from .config import load_config
from .errors import ConfigError, WorkerError
from .ffmpeg import Ffmpeg
from .health import create_app
from .log import configure_logging, log_event
from .migrate import apply as apply_migrations
from .pipeline import Pipeline
from .queue import PostgresQueue
from .readiness import ReadinessReport, evaluate_readiness
from .worker import WorkerLoop


def build_runtime(env=None):
    """Wire the process. Exposed for tests: they assert that a bad environment raises ConfigError."""
    config = load_config(env)
    logger = configure_logging(config.log_level)
    ffmpeg = Ffmpeg(ffmpeg_bin=config.ffmpeg_bin, ffprobe_bin=config.ffprobe_bin)
    adapters = resolve_adapters(config)

    queue = (
        PostgresQueue(
            config.database_url,
            worker_id=config.worker_id,
            lease_seconds=config.lease_seconds,
            max_attempts=config.max_attempts,
        )
        if config.database_configured
        else None
    )

    def database_probe() -> str:
        if queue is None:
            raise WorkerError("DATABASE_URL is not set — the worker cannot consume jobs")
        return queue.ready()

    def ffmpeg_probe() -> str:
        """Media tooling: the binaries when installed, otherwise the in-process PyAV decoder."""
        try:
            return ffmpeg.availability()
        except WorkerError:
            from .media.probe import probe_available

            backends = probe_available()
            if backends.get("pyav"):
                return "ffmpeg binary absent; using PyAV (libav*) for probing and extraction"
            raise

    def asr_probe() -> str:
        from .asr.diarization import probe_diarizer
        from .asr.registry import asr_capability

        capability = asr_capability(config)
        if not capability.available:
            raise WorkerError(capability.reason)
        diarizer = probe_diarizer()
        return f"{capability.provider} ({capability.engine}) — {capability.languages}; diarization={diarizer}"

    def mt_probe() -> str:
        """Translation availability, from the capability registry rather than from configuration alone."""
        from .mt.registry import availability_report

        report = availability_report(config)
        if not report["available"]:
            detail = next(
                (entry["detail"] for entry in report["providers"] if entry["name"] == report["provider"]),
                "MT_PROVIDER is not set",
            )
            raise WorkerError(detail)
        return f"{report['provider']} ({report['model']})"

    def tts_probe() -> str:
        """Voice availability from the provider registry, so a missing model is visible before a job runs."""
        from .tts.capabilities import synthesis_availability

        report = synthesis_availability()
        ready = sorted(name for name, entry in report.items() if entry.available)
        if not ready:
            reasons = "; ".join(f"{name}: {entry.detail}" for name, entry in report.items())
            raise WorkerError("no TTS provider can run: " + reasons)
        return "tts=" + ",".join(ready)

    def readiness() -> ReadinessReport:
        return evaluate_readiness(
            config,
            database_probe=database_probe,
            ffmpeg_probe=ffmpeg_probe,
            asr_probe=asr_probe,
            mt_probe=mt_probe,
            tts_probe=tts_probe,
        )

    def pipeline_factory() -> Pipeline:
        from pathlib import Path

        return Pipeline(ffmpeg=ffmpeg, adapters=adapters, work_dir=Path(config.work_dir))

    def transcribe_factory():
        """Build a transcription runner around the already-constructed ASR adapter."""
        from pathlib import Path

        from .asr.adapter import SpeechRecognitionAdapter
        from .transcribe_job import TranscribeJobRunner
        from .transcripts import TranscriptStore, connect_from_dsn

        if not isinstance(adapters.asr, SpeechRecognitionAdapter):
            raise WorkerError(
                "ASR is not configured — set ASR_PROVIDER to an engine that can run here"
            )
        dsn = config.database_url
        return TranscribeJobRunner(
            adapter=adapters.asr,
            store=TranscriptStore(lambda: connect_from_dsn(dsn)),
            work_dir=Path(config.work_dir),
            log=logger,
        )

    def translate_factory():
        """Build a translation runner: provider chain + transcript-backed store."""
        from .mt.registry import build_chain
        from .translate_job import TranslateJobRunner
        from .translations import TranslationStore, connect_from_dsn

        dsn = config.database_url
        if not dsn:
            raise WorkerError(
                "DATABASE_URL is not set — a translation job needs the transcript it is translating"
            )
        chain = build_chain(config)
        fallback_chain = None
        secondary = (os.environ.get("MT_FALLBACK_PROVIDER") or "").strip()
        if secondary and secondary.lower() not in {"none", "off", "disabled", ""}:
            # The fallback chain is also the *independent* checker for back-translation.
            fallback_chain = build_chain(
                config,
                env={**os.environ, "MT_PROVIDER": secondary, "MT_FALLBACK_PROVIDER": ""},
            )
        store = TranslationStore(lambda: connect_from_dsn(dsn))
        return TranslateJobRunner(
            chain=chain,
            store=store,
            work_dir=config.work_dir,
            fallback_chain=fallback_chain,
            log=logger,
        )

    def synthesize_factory():
        """Build a synthesis runner: provider chain, voice store, workspace-scoped cache and QA recogniser."""
        from pathlib import Path

        from .tts.cache import SynthesisCache
        from .tts.registry import build_provider
        from .tts_job import SynthesizeJobRunner
        from .tts_store import SqlCacheStore, VoiceRunStore, connect_from_dsn

        dsn = config.database_url
        if not dsn:
            raise WorkerError(
                "DATABASE_URL is not set — a synthesis job needs the translated segments it is speaking"
            )
        chain = build_provider(os.environ)
        store = VoiceRunStore(lambda: connect_from_dsn(dsn))
        return SynthesizeJobRunner(
            chain=chain,
            store=store,
            work_dir=Path(config.work_dir),
            cache=SynthesisCache(SqlCacheStore(store), root=str(Path(config.work_dir) / "tts-cache")),
            log=logger,
        )

    def can_dub() -> bool:
        return adapters.is_complete()

    return (
        config,
        logger,
        readiness,
        pipeline_factory,
        queue,
        transcribe_factory,
        can_dub,
        translate_factory,
        synthesize_factory,
    )


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)

    try:
        (
            config,
            logger,
            readiness,
            pipeline_factory,
            queue,
            transcribe_factory,
            can_dub,
            translate_factory,
            synthesize_factory,
        ) = build_runtime()
    except ConfigError as error:
        # Structured and human-readable: the operator needs the list, not a stack trace.
        sys.stderr.write(str(error) + "\n")
        return 2
    except WorkerError as error:
        sys.stderr.write(f"{error.code}: {error.message}\n")
        return 2

    if "--migrate" in args:
        if queue is None:
            sys.stderr.write("DATABASE_URL is required to run migrations\n")
            return 2
        applied = apply_migrations(config.database_url, log=logger)
        log_event(logger, "info", "migrations.complete", applied=applied)
        return 0

    import threading

    import uvicorn

    def metrics_provider() -> tuple[str, int]:
        """Scrape handler: a real read of the database, or 503 — never a reassuring zero."""
        from . import __version__
        from .observability import collect, prometheus, snapshot_reader

        if queue is None or not config.database_url:
            return ("# dubverse_metrics_unavailable 1\n", 503)
        try:
            snapshot = collect(snapshot_reader(config.database_url))
        except Exception as error:
            log_event(logger, "warning", "metrics.unavailable", error=str(error))
            return ("# dubverse_metrics_unavailable 1\n", 503)
        return (prometheus(snapshot, readiness().as_dict(), version=__version__), 200)

    def warm_up() -> None:
        """Load the configured engines before the worker claims work (Phase 13, task 13.09).

        A failure here is logged, not fatal: readiness already refuses to claim work when a stage is
        unavailable, and a scale-out replica on a cold page cache should be allowed to serve `/ready` while
        it finishes loading. What must *not* happen is the first customer's job paying the cost silently.
        """
        from .warmup import enabled, summarise, warm

        if not enabled(os.environ):
            log_event(logger, "info", "warmup.skipped", reason="WORKER_WARMUP=0")
            return
        report = summarise(warm(config))
        for row in report["warmed"]:
            log_event(
                logger,
                "info" if row["ok"] else "warning",
                "warmup.engine",
                stage=row["stage"],
                provider=row["provider"],
                ok=row["ok"],
                elapsed_ms=row["elapsed_ms"],
                detail=row["detail"],
            )
        log_event(logger, "info", "warmup.complete", ok=report["ok"], total_ms=report["total_ms"])

    warm_up()
    app = create_app(readiness, metrics_provider=metrics_provider)
    loop = None
    if config.run_loop and queue is not None:
        from .orchestrator.delivery import VerifiedDubRunner

        loop = WorkerLoop(
            config=config,
            queue=queue,
            pipeline_factory=pipeline_factory,
            readiness=readiness,
            logger=logger,
            transcribe_factory=transcribe_factory,
            can_dub=can_dub,
            translate_factory=translate_factory,
            synthesize_factory=synthesize_factory,
            dub_factory=lambda: VerifiedDubRunner(config),
        )
        loop.install_signal_handlers()
        thread = threading.Thread(target=loop.run_forever, name="dubverse-job-loop", daemon=True)
        thread.start()
    else:
        log_event(logger, "warn", "worker.loop_disabled", reason="WORKER_RUN_LOOP=false or no database")

    report = readiness()
    log_event(
        logger,
        "info" if report.ready else "warn",
        "worker.readiness",
        ready=report.ready,
        checks=report.as_dict()["checks"],
    )

    uvicorn.run(app, host=config.host, port=config.port, log_config=None, access_log=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
