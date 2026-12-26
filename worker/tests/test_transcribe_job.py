"""The transcription job and the transcript store.

Two things are being proved here:

  * a transcription job either produces persisted, attributed segments or it does not complete — it
    never produces a transcript out of thin air, and a deployment with no ASR engine leaves the job
    *queued* instead of failing it (rule R3);
  * the store writes a run row and replaces segments inside one transaction, and it refuses to write a
    segment with no text or no duration.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import numpy as np
import pytest
from dubverse_worker.asr.adapter import SpeechRecognitionAdapter
from dubverse_worker.asr.providers.audio_io import duration_seconds
from dubverse_worker.asr.types import AsrResult, AsrSegment, AsrWord
from dubverse_worker.errors import MediaError, ProviderNotConfigured
from dubverse_worker.media.extract import write_wav
from dubverse_worker.queue import QueuedJob
from dubverse_worker.transcribe_job import TranscribeJobRunner, is_transcribe_job
from dubverse_worker.transcripts import TranscriptStore, TranscriptStoreError

FIXTURES = Path(__file__).parent / "fixtures" / "audio"
LIBRIVOX = FIXTURES / "librivox-austen-0880.wav"


# ---------------------------------------------------------------- fakes


class RecordingQueue:
    """Minimal queue double: records the calls the job makes, so ordering can be asserted."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def progress(self, job, *, stage: str, percent: int) -> None:
        self.calls.append(("progress", {"stage": stage, "percent": percent}))

    def complete(self, job) -> None:
        self.calls.append(("complete", {}))

    def fail(self, job, *, stage: str, code: str, message: str) -> str:
        self.calls.append(("fail", {"stage": stage, "code": code, "message": message}))
        return "failed"

    def release(self, job, *, stage: str, code: str, message: str) -> str:
        self.calls.append(("release", {"stage": stage, "code": code, "message": message}))
        return "queued"

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]


class FixedProvider:
    """Deterministic recogniser used to test plumbing. **Never** a source of production transcripts.

    It reports words at fixed offsets inside each slice it is given, which is exactly what the chunk
    reconciliation needs to be tested against: if the offsets are not shifted, timings collide.
    """

    name = "fixed"
    model = "fixed/test-only"
    language = "en"

    def __init__(self, words_per_slice: int = 3) -> None:
        self.words_per_slice = words_per_slice
        self.calls = 0

    def transcribe(self, audio_path, *, language=None, language_hint=None) -> AsrResult:
        self.calls += 1
        total = duration_seconds(audio_path)
        words = []
        step = max(0.05, (total - 0.2) / max(1, self.words_per_slice))
        for index in range(self.words_per_slice):
            start = 0.1 + index * step
            words.append(AsrWord(text=f"w{index}", start=start, end=min(total, start + step * 0.8), confidence=0.5))
        text = " ".join(word.text for word in words)
        return AsrResult(
            provider=self.name,
            model=self.model,
            language=language or "en",
            segments=(
                AsrSegment(index=0, start=words[0].start, end=words[-1].end, text=text, words=tuple(words)),
            ),
            duration_seconds=total,
        )


class FakeStore:
    def __init__(self) -> None:
        self.written: list[tuple[int, object]] = []
        self.failures: list[dict] = []

    def write(self, project_id: int, report):
        self.written.append((project_id, report))
        from dubverse_worker.transcripts import WrittenTranscript

        return WrittenTranscript(
            run_id=1,
            segments=len(report.result.segments),
            speakers=0,
            language=report.result.language,
        )

    def record_failure(self, project_id: int, *, code: str, message: str, provider=None) -> int:
        self.failures.append({"project_id": project_id, "code": code, "message": message})
        return 1


def make_job(payload: dict) -> QueuedJob:
    return QueuedJob(
        id="job-1",
        project_id=7,
        owner_email="owner@example.com",
        correlation_id="corr-1",
        attempts=1,
        payload=payload,
    )


def local_copy(monkeypatch, source: Path):
    """Replace the downloader with one that 'downloads' a local fixture — same bytes, no network."""

    def downloader(url, destination, **_kwargs):
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        return destination

    return downloader


# ---------------------------------------------------------------- job behaviour


def test_a_transcribe_job_persists_attributed_segments(tmp_path: Path, monkeypatch) -> None:
    provider = FixedProvider()
    adapter = SpeechRecognitionAdapter(provider=provider)
    store = FakeStore()
    runner = TranscribeJobRunner(adapter=adapter, store=store, work_dir=tmp_path)
    runner.downloader = local_copy(monkeypatch, LIBRIVOX)
    queue = RecordingQueue()

    job = make_job({"kind": "transcribe", "video_url": "https://example.com/a.wav", "source_language": "en"})
    written = runner.run(job, queue=queue)

    assert written.segments == 1
    assert store.written[0][0] == 7
    provenance = adapter.provenance()
    assert provenance["provider"] == "fixed"
    assert provenance["model"] == "fixed/test-only"
    assert provenance["language"] == "en"
    assert queue.names() == ["progress", "progress", "progress", "complete"]
    assert queue.calls[-1] == ("complete", {})


def test_a_missing_provider_leaves_the_job_queued_not_failed(tmp_path: Path, monkeypatch) -> None:
    class Unconfigured:
        name = "unconfigured"
        model = "unconfigured/0"

        def transcribe(self, *_args, **_kwargs):
            raise ProviderNotConfigured("asr", "no engine is installed on this deployment")

    store = FakeStore()
    runner = TranscribeJobRunner(
        adapter=SpeechRecognitionAdapter(provider=Unconfigured()),
        store=store,
        work_dir=tmp_path,
    )
    runner.downloader = local_copy(monkeypatch, LIBRIVOX)
    queue = RecordingQueue()

    with pytest.raises(ProviderNotConfigured):
        runner.run(make_job({"kind": "transcribe", "video_url": "https://example.com/a.wav"}), queue=queue)

    released = [call for call in queue.calls if call[0] == "release"]
    assert released and released[0][1]["code"] == "PROVIDER_NOT_CONFIGURED"
    assert "fail" not in queue.names()
    assert store.written == []


def test_bad_media_fails_the_job_and_records_why(tmp_path: Path, monkeypatch) -> None:
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"PK\x03\x04" + b"\x00" * 128)

    store = FakeStore()
    runner = TranscribeJobRunner(
        adapter=SpeechRecognitionAdapter(provider=FixedProvider()),
        store=store,
        work_dir=tmp_path,
    )
    runner.downloader = local_copy(monkeypatch, broken)
    queue = RecordingQueue()

    with pytest.raises(MediaError):
        runner.run(make_job({"kind": "transcribe", "video_url": "https://example.com/a.mp4"}), queue=queue)

    assert "fail" in queue.names()
    assert store.failures and store.failures[0]["code"] == "MEDIA_UNSUPPORTED_CONTAINER"
    assert queue.calls[-1][0] == "fail"
    assert store.written == []


def test_silence_completes_with_zero_segments(tmp_path: Path, monkeypatch) -> None:
    silent = write_wav(tmp_path / "silence.wav", np.zeros(16_000 * 2, dtype=np.float32))
    provider = FixedProvider()
    adapter = SpeechRecognitionAdapter(provider=provider)
    store = FakeStore()
    runner = TranscribeJobRunner(adapter=adapter, store=store, work_dir=tmp_path / "work")
    runner.downloader = local_copy(monkeypatch, silent)
    queue = RecordingQueue()

    written = runner.run(make_job({"kind": "transcribe", "video_url": "https://example.com/s.wav"}), queue=queue)

    assert provider.calls == 0
    assert written.segments == 0
    assert "complete" in queue.names()


def test_is_transcribe_job_only_accepts_that_kind() -> None:
    assert is_transcribe_job(make_job({"kind": "transcribe"})) is True
    assert is_transcribe_job(make_job({"kind": "dub"})) is False
    assert is_transcribe_job(make_job({})) is False


def test_download_requires_https(tmp_path: Path) -> None:
    from dubverse_worker.transcribe_job import DownloadError, download_source

    with pytest.raises(DownloadError) as caught:
        download_source("http://example.com/a.wav", tmp_path / "a.bin")

    assert caught.value.code == "MEDIA_URL_INSECURE"


# ---------------------------------------------------------------- store


class FakeCursor:
    def __init__(self, log: list[tuple[str, dict | None]]) -> None:
        self.log = log
        self._last: tuple | None = None

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def execute(self, sql: str, params: dict | None = None) -> None:
        self.log.append((sql.strip().split()[0].upper() + " " + sql.strip().split()[1], params))
        if "RETURNING id" in sql:
            self._last = (len(self.log),)

    def fetchone(self):
        return self._last


class FakeConnection:
    def __init__(self) -> None:
        self.log: list[tuple[str, dict | None]] = []
        self.committed = False
        self.rolled_back = False
        self.closed = False

    def cursor(self) -> FakeCursor:
        return FakeCursor(self.log)

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True

    def close(self) -> None:
        self.closed = True


def make_report(segments: tuple[AsrSegment, ...]) -> object:
    from dubverse_worker.asr.transcribe import TranscriptionReport

    return TranscriptionReport(
        result=AsrResult(
            provider="pocketsphinx",
            model="pocketsphinx/en-us",
            language="en",
            segments=segments,
            duration_seconds=3.0,
            chunks=1,
        ),
        chunks=[],
        vad_detector="energy",
        speech_seconds=2.5,
        silent_ratio=0.17,
        realtime_factor=1.2,
    )


def test_store_writes_one_run_and_replaces_segments_in_one_transaction() -> None:
    connection = FakeConnection()
    store = TranscriptStore(lambda: connection)
    segments = (
        AsrSegment(index=0, start=0.2, end=1.4, text="he was not", words=(AsrWord("he", 0.2, 0.4),), speaker="SPK_1"),
        AsrSegment(index=1, start=1.4, end=2.9, text="an ill disposed young man", confidence=0.42),
    )

    written = store.write(7, make_report(segments))

    assert written.segments == 2
    assert written.speakers == 1
    statements = [entry[0] for entry in connection.log]
    assert statements[0].startswith("INSERT INTO")
    assert any(statement.startswith("DELETE FROM") for statement in statements)
    assert statements.count("INSERT INTO") >= 3  # run + speaker + two segments
    assert statements.index(next(s for s in statements if s.startswith("DELETE FROM"))) < max(
        index for index, statement in enumerate(statements) if statement.startswith("INSERT INTO")
    )
    assert connection.committed is True
    assert connection.closed is True
    # The words must travel as JSON, not as a Python repr.
    segment_params = [
        params
        for statement, params in connection.log
        if statement.startswith("INSERT INTO") and params and "words" in params
    ]
    assert segment_params and segment_params[0]["words"].startswith("[")


def test_store_refuses_a_segment_with_no_text() -> None:
    connection = FakeConnection()
    store = TranscriptStore(lambda: connection)

    with pytest.raises(TranscriptStoreError) as caught:
        store.write(7, make_report((AsrSegment(index=0, start=0.0, end=1.0, text="   "),)))

    # Pre-flight validation: nothing is sent to the database at all.
    assert caught.value.code == "TRANSCRIPT_EMPTY_SEGMENT"
    assert connection.log == []
    assert connection.committed is False


def test_store_refuses_a_segment_with_no_duration() -> None:
    connection = FakeConnection()
    store = TranscriptStore(lambda: connection)

    with pytest.raises(TranscriptStoreError) as caught:
        store.write(7, make_report((AsrSegment(index=0, start=1.0, end=1.0, text="hello"),)))

    assert caught.value.code == "TRANSCRIPT_ZERO_LENGTH_SEGMENT"
    assert connection.log == []


def test_store_rolls_back_when_the_database_rejects_the_write() -> None:
    class FailingCursor(FakeCursor):
        def execute(self, sql: str, params: dict | None = None) -> None:
            raise RuntimeError("constraint violation")

    class FailingConnection(FakeConnection):
        def cursor(self) -> FailingCursor:
            return FailingCursor(self.log)

    connection = FailingConnection()
    store = TranscriptStore(lambda: connection)

    with pytest.raises(TranscriptStoreError):
        store.write(7, make_report((AsrSegment(index=0, start=0.0, end=1.0, text="hello"),)))

    assert connection.rolled_back is True
    assert connection.committed is False
