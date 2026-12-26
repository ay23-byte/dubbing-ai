from __future__ import annotations

import io
import json

from dubverse_worker.adapters import AdapterSet, MissingAdapter
from dubverse_worker.log import configure_logging
from dubverse_worker.pipeline import Pipeline
from dubverse_worker.readiness import Check, ReadinessReport
from dubverse_worker.worker import WorkerLoop

from fakes import FakeAsr, FakeFfmpeg, FakeMt, FakeQueue, FakeTts, make_job

READY = ReadinessReport(checks=(Check("database", True, True, "reachable"),))
NOT_READY = ReadinessReport(checks=(Check("database", True, False, "connection refused"),))


def build_loop(config, queue, readiness=READY, adapters=None, tmp_path=None, logger=None):
    adapters = adapters or AdapterSet(FakeAsr(), FakeMt(), FakeTts(), MissingAdapter("separation", ""))
    logger = logger or configure_logging("debug", stream=io.StringIO())
    slept: list[float] = []
    loop = WorkerLoop(
        config=config,
        queue=queue,
        pipeline_factory=lambda: Pipeline(ffmpeg=FakeFfmpeg(), adapters=adapters, work_dir=tmp_path),
        readiness=lambda: readiness,
        logger=logger,
        sleep=slept.append,
    )
    return loop, slept


def test_an_unready_worker_claims_nothing(config, tmp_path):
    queue = FakeQueue([make_job()])
    loop, _ = build_loop(config, queue, readiness=NOT_READY, tmp_path=tmp_path)

    assert loop.run_once() is False
    assert loop.state.skipped_unready == 1
    assert queue.calls == []
    assert loop.state.claimed == 0


def test_a_ready_worker_processes_a_job(config, tmp_path):
    queue = FakeQueue([make_job()])
    loop, _ = build_loop(config, queue, tmp_path=tmp_path)

    assert loop.run_once() is True
    assert loop.state.claimed == 1
    assert loop.state.completed == 1
    assert queue.named("complete") != []


def test_a_failing_job_is_counted_and_recorded(config, tmp_path):
    queue = FakeQueue([make_job(payload={"video_url": "ftp://nope"})])
    loop, _ = build_loop(config, queue, tmp_path=tmp_path)

    assert loop.run_once() is True
    assert loop.state.failed == 1
    assert queue.named("fail")[0]["code"] == "MEDIA_INVALID"


def test_an_empty_queue_returns_false_and_does_not_spin(config, tmp_path):
    queue = FakeQueue([])
    loop, _ = build_loop(config, queue, tmp_path=tmp_path)

    assert loop.run_once() is False
    assert queue.named("claim") != []  # it did ask


def test_the_loop_stops_on_request_without_finishing_a_job(config, tmp_path):
    queue = FakeQueue([])
    loop, slept = build_loop(config, queue, tmp_path=tmp_path)
    loop._sleep = lambda seconds: (slept.append(seconds), loop.request_stop())

    state = loop.run_forever()

    assert state.stopping is True
    assert slept and slept[-1] == config.poll_interval_seconds


def test_job_records_carry_the_correlation_id(config, tmp_path):
    import io

    stream = io.StringIO()
    logger = configure_logging("debug", stream=stream)
    queue = FakeQueue([make_job(correlation_id="req-42")])
    loop, _ = build_loop(config, queue, tmp_path=tmp_path, logger=logger)

    loop.run_once()

    records = [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]
    claimed = next(record for record in records if record["event"] == "job.claimed")
    completed = next(record for record in records if record["event"] == "job.completed")
    assert claimed["correlationId"] == "req-42"
    assert completed["correlationId"] == "req-42"
    assert completed["jobId"] == claimed["jobId"]


def test_logs_never_contain_secrets(config, tmp_path):
    import io

    stream = io.StringIO()
    logger = configure_logging("debug", stream=stream)
    loop, _ = build_loop(config, FakeQueue([]), readiness=NOT_READY, tmp_path=tmp_path, logger=logger)
    loop.run_once()

    assert "test-key" not in stream.getvalue()


def test_signal_handlers_can_be_installed_off_the_main_thread(config, tmp_path):
    loop, _ = build_loop(config, FakeQueue([]), tmp_path=tmp_path)
    loop.install_signal_handlers()  # must not raise outside the main thread
    loop.request_stop()
    assert loop.state.stopping is True


def test_a_transcription_job_runs_without_translation_or_tts(config, tmp_path):
    """Transcription must work on a worker whose only stage is ASR (Phase 03)."""
    from fakes import make_job as make

    class Runner:
        def __init__(self) -> None:
            self.ran: list[str] = []

        def run(self, job, *, queue):
            self.ran.append(job.id)
            queue.complete(job)
            return None

    runner = Runner()
    queue = FakeQueue([make(payload={"kind": "transcribe", "video_url": "https://example.com/a.wav"})])
    adapters = AdapterSet(
        MissingAdapter("transcription", ""),
        MissingAdapter("translation", ""),
        MissingAdapter("tts", ""),
        MissingAdapter("separation", ""),
    )
    logger = configure_logging("debug", stream=io.StringIO())
    loop = WorkerLoop(
        config=config,
        queue=queue,
        pipeline_factory=lambda: Pipeline(ffmpeg=FakeFfmpeg(), adapters=adapters, work_dir=tmp_path),
        readiness=lambda: READY,
        logger=logger,
        sleep=lambda _seconds: None,
        transcribe_factory=lambda: runner,
        can_dub=lambda: False,
    )

    assert loop.run_once() is True
    assert runner.ran == ["11111111-1111-1111-1111-111111111111"]
    assert loop.state.completed == 1
    assert queue.named("complete") != []


def test_a_dubbing_job_is_released_not_failed_when_the_worker_cannot_dub(config, tmp_path):
    class ReleasingQueue(FakeQueue):
        def release(self, job, *, stage, code, message):
            self.calls.append(("release", {"stage": stage, "code": code, "message": message}))
            return "queued"

    queue = ReleasingQueue([make_job()])
    logger = configure_logging("debug", stream=io.StringIO())
    loop = WorkerLoop(
        config=config,
        queue=queue,
        pipeline_factory=lambda: Pipeline(
            ffmpeg=FakeFfmpeg(),
            adapters=AdapterSet(
                FakeAsr(),
                MissingAdapter("translation", ""),
                MissingAdapter("tts", ""),
                MissingAdapter("separation", ""),
            ),
            work_dir=tmp_path,
        ),
        readiness=lambda: READY,
        logger=logger,
        sleep=lambda _seconds: None,
        can_dub=lambda: False,
    )

    assert loop.run_once() is True
    assert queue.named("release")[0]["code"] == "PROVIDER_NOT_CONFIGURED"
    assert queue.named("fail") == []
    assert loop.state.skipped_unready == 1


# ---------------------------------------------------------------- translate jobs (Phase 04)


class TranslateRunner:
    """Records the job it ran; the real runner is covered in `test_translate_job.py`."""

    def __init__(self, *, raises: Exception | None = None) -> None:
        self.ran: list[str] = []
        self.raises = raises

    def run(self, job, *, queue):
        if self.raises is not None:
            raise self.raises
        self.ran.append(job.id)
        queue.complete(job)
        return None


def _translate_job(**overrides):
    return make_job(kind="translate", payload={"target_languages": ["hi"]}, **overrides)


def test_a_translate_job_runs_on_its_own_runner(config, tmp_path):
    runner = TranslateRunner()
    queue = FakeQueue([_translate_job()])
    loop = WorkerLoop(
        config=config,
        queue=queue,
        pipeline_factory=lambda: Pipeline(ffmpeg=FakeFfmpeg(), adapters=AdapterSet(
            MissingAdapter("transcription", ""),
            MissingAdapter("translation", ""),
            MissingAdapter("tts", ""),
            MissingAdapter("separation", ""),
        ), work_dir=tmp_path),
        readiness=lambda: READY,
        logger=configure_logging("debug", stream=io.StringIO()),
        sleep=lambda _seconds: None,
        translate_factory=lambda: runner,
        can_dub=lambda: False,
    )

    assert loop.run_once() is True
    assert runner.ran == ["11111111-1111-1111-1111-111111111111"]
    assert loop.state.completed == 1
    assert queue.named("fail") == []


def test_a_translate_job_on_a_worker_without_a_translation_runner_fails_with_a_code(config, tmp_path):
    queue = FakeQueue([_translate_job()])
    loop, _ = build_loop(config, queue, tmp_path=tmp_path)

    assert loop.run_once() is True
    assert queue.named("fail")[0]["code"] == "TRANSLATE_RUNNER_MISSING"
    assert loop.state.failed == 1


def test_a_translate_job_whose_provider_is_unconfigured_is_counted_as_unready_not_failed(config, tmp_path):
    from dubverse_worker.errors import ProviderNotConfigured

    queue = FakeQueue([_translate_job()])
    loop = WorkerLoop(
        config=config,
        queue=queue,
        pipeline_factory=lambda: Pipeline(ffmpeg=FakeFfmpeg(), adapters=AdapterSet(
            FakeAsr(),
            MissingAdapter("translation", ""),
            MissingAdapter("tts", ""),
            MissingAdapter("separation", ""),
        ), work_dir=tmp_path),
        readiness=lambda: READY,
        logger=configure_logging("debug", stream=io.StringIO()),
        sleep=lambda _seconds: None,
        translate_factory=lambda: TranslateRunner(raises=ProviderNotConfigured("mt", "no key")),
        can_dub=lambda: False,
    )

    assert loop.run_once() is True
    assert loop.state.skipped_unready == 1
    assert loop.state.failed == 0
    assert queue.named("fail") == []


TRANSLATE_ONLY = ReadinessReport(
    checks=(
        Check("database", True, True, "reachable"),
        Check("asr", True, False, "ASR_PROVIDER is not set — no transcript can be produced"),
        Check("mt", False, True, "gemini (gemini-2.5-flash)"),
    )
)


def test_a_worker_that_cannot_transcribe_still_translates_and_claims_only_translate_jobs(config, tmp_path):
    runner = TranslateRunner()
    queue = FakeQueue([_translate_job()])
    loop = WorkerLoop(
        config=config,
        queue=queue,
        pipeline_factory=lambda: Pipeline(ffmpeg=FakeFfmpeg(), adapters=AdapterSet(
            MissingAdapter("transcription", ""),
            MissingAdapter("translation", ""),
            MissingAdapter("tts", ""),
            MissingAdapter("separation", ""),
        ), work_dir=tmp_path),
        readiness=lambda: TRANSLATE_ONLY,
        logger=configure_logging("debug", stream=io.StringIO()),
        sleep=lambda _seconds: None,
        translate_factory=lambda: runner,
        can_dub=lambda: False,
    )

    assert loop.run_once() is True
    assert queue.named("claim")[0]["kind"] == "translate"
    assert runner.ran != []


def test_a_worker_with_neither_asr_nor_translation_claims_nothing(config, tmp_path):
    neither = ReadinessReport(
        checks=(
            Check("database", True, True, "reachable"),
            Check("asr", True, False, "ASR_PROVIDER is not set"),
            Check("mt", False, False, "MT_PROVIDER is not set"),
        )
    )
    queue = FakeQueue([_translate_job()])
    loop = WorkerLoop(
        config=config,
        queue=queue,
        pipeline_factory=lambda: Pipeline(ffmpeg=FakeFfmpeg(), adapters=AdapterSet(
            MissingAdapter("transcription", ""),
            MissingAdapter("translation", ""),
            MissingAdapter("tts", ""),
            MissingAdapter("separation", ""),
        ), work_dir=tmp_path),
        readiness=lambda: neither,
        logger=configure_logging("debug", stream=io.StringIO()),
        sleep=lambda _seconds: None,
        translate_factory=lambda: TranslateRunner(),
        can_dub=lambda: False,
    )

    assert loop.run_once() is False
    assert loop.state.skipped_unready == 1
    assert queue.calls == []
