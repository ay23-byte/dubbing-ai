"""The `synthesize` job runner: what it stores, what it refuses, and what it never invents.

The synthesiser here is a deterministic tone generator, not Kokoro. That is deliberate: these tests are about
the *job* — does it refuse an unsupported language before loading a model, does it release rather than fail
when nothing can speak, does it persist attributable clips, and does it fail when QA leaves a segment broken.
The real audio is measured in `docs/phase05/`, not here.
"""

from __future__ import annotations

import numpy as np
import pytest
from dubverse_worker.errors import ProviderNotConfigured
from dubverse_worker.queue import QueuedJob
from dubverse_worker.tts import capabilities as caps
from dubverse_worker.tts.providers.base import SynthesizedAudio
from dubverse_worker.tts.registry import ProviderChain
from dubverse_worker.tts.types import SynthesisOptions, TtsError
from dubverse_worker.tts_job import SynthesizeJobRunner, is_synthesize_job

from fakes import FakeQueue

RATE = 24000


class ToneProvider:
    """Speaks a tone proportional to the text. Deterministic, offline, and obviously not a voice."""

    name = "kokoro"
    model = "tone-v1"
    metered = False
    capability_entry = caps.KOKORO

    def __init__(self, *, silent: bool = False) -> None:
        self.silent = silent

    def available(self) -> tuple[bool, str]:
        return True, "tone provider"

    def synthesize(self, text: str, voice, options: SynthesisOptions, *, phonemes: str | None = None):
        seconds = max(1.2, min(3.5, len(text) / 6))
        count = int(seconds * RATE)
        tone = np.sin(2 * np.pi * 240 * np.arange(count) / RATE).astype(np.float32) * 0.4
        if self.silent:
            tone = np.zeros(count, dtype=np.float32)
        return SynthesizedAudio(
            samples=tone,
            sample_rate=RATE,
            provider=self.name,
            model=self.model,
            phonemes="",
            characters=len(text),
        )


class RecordingStore:
    """A `VoiceRunStore` stand-in: records what would have been written."""

    def __init__(self, rows=None, *, raise_on_load: Exception | None = None) -> None:
        self.rows = rows if rows is not None else [
            {"segment_id": 1, "start_ms": 0, "end_ms": 3000, "speaker_label": "SPK_1", "text": "Good morning."},
            {"segment_id": 2, "start_ms": 3000, "end_ms": 6000, "speaker_label": "SPK_2",
             "text": "Thank you for calling."},
        ]
        self.raise_on_load = raise_on_load
        self.runs: list[dict] = []
        self.failures: list[tuple] = []
        self.pronunciations: list[tuple] = []

    def workspace_id_for_project(self, project_id):
        return "00000000-0000-0000-0000-000000000007"

    def load_speech_segments(self, project_id, language):
        if self.raise_on_load:
            raise self.raise_on_load
        return list(self.rows)

    def load_pronunciations(self, workspace_id, languages):
        self.pronunciations.append((workspace_id, tuple(languages)))
        from dubverse_worker.tts.text import PronunciationDictionary

        return PronunciationDictionary()

    def write_run(self, project_id, report, segments, **kwargs):
        from dubverse_worker.tts_store import WrittenVoiceRun

        self.runs.append({"project_id": project_id, "report": report, "segments": segments, **kwargs})
        return WrittenVoiceRun(run_id=len(self.runs), clips=len(report.segments), status=report.status)

    def record_failure(self, project_id, code, message, *, language):
        self.failures.append((project_id, code, message, language))
        return 1


def _job(payload: dict, *, kind: str = "synthesize") -> QueuedJob:
    return QueuedJob(
        id="job-1",
        project_id=7,
        owner_email="owner@example.com",
        correlation_id="corr-1",
        attempts=1,
        payload=payload,
        kind=kind,
    )


def _runner(store=None, provider=None, **kwargs) -> SynthesizeJobRunner:
    provider = provider or ToneProvider()
    return SynthesizeJobRunner(
        chain=ProviderChain(providers=[provider], report={}),
        store=store or RecordingStore(),
        work_dir=kwargs.pop("work_dir", "/tmp"),
        transcribe=kwargs.pop("transcribe", lambda *_: None),
        **kwargs,
    )


def test_is_synthesize_job_reads_the_kind():
    assert is_synthesize_job(_job({}))
    assert not is_synthesize_job(_job({}, kind="translate"))
    assert is_synthesize_job(_job({"kind": "synthesize"}, kind="dub"))


def test_a_run_writes_clips_and_completes(tmp_path):
    store = RecordingStore()
    queue = FakeQueue()
    written = _runner(store, work_dir=tmp_path).run(_job({"language": "en-US", "tone": "formal"}), queue=queue)

    assert written is not None
    assert written.clips == 2
    run = store.runs[0]
    assert run["language"] == "en-US"
    assert run["tone"] == "formal"
    assert sorted(run["object_keys"]) == [1, 2]
    for key in run["object_keys"].values():
        assert (tmp_path / key).exists()
    assert queue.named("complete")


def test_hinglish_is_spoken_as_hindi_but_recorded_as_hinglish(tmp_path):
    store = RecordingStore()
    _runner(store, work_dir=tmp_path).run(_job({"language": "hi-Latn"}), queue=FakeQueue())
    run = store.runs[0]
    assert run["language"] == "hi-Latn"
    assert run["spoken_language"] == "hi"


def test_a_language_the_voice_cannot_speak_fails_before_synthesis(tmp_path):
    provider = ToneProvider()
    queue = FakeQueue()
    with pytest.raises(TtsError) as error:
        _runner(RecordingStore(), provider, work_dir=tmp_path).run(_job({"language": "ta"}), queue=queue)
    assert error.value.code == "TTS_UNSUPPORTED_LANGUAGE"
    # Nothing was spoken, and the queue was told why.
    assert queue.named("fail")


def test_a_job_with_no_language_fails_with_a_code(tmp_path):
    queue = FakeQueue()
    with pytest.raises(TtsError):
        _runner(work_dir=tmp_path).run(_job({}), queue=queue)
    assert queue.named("fail")[0]["code"] == "TTS_UNSUPPORTED_LANGUAGE"


def test_nothing_to_speak_completes_without_a_run_row(tmp_path):
    store = RecordingStore(rows=[])
    queue = FakeQueue()
    assert _runner(store, work_dir=tmp_path).run(_job({"language": "en-US"}), queue=queue) is None
    assert queue.named("complete")
    assert store.runs == []


def test_unavailable_provider_releases_the_job_instead_of_failing_it(tmp_path):
    class DeadProvider(ToneProvider):
        def synthesize(self, *args, **kwargs):
            raise ProviderNotConfigured("tts", "no voice provider can run")

    with pytest.raises(ProviderNotConfigured):
        _runner(RecordingStore(), DeadProvider(), work_dir=tmp_path).run(
            _job({"language": "en-US"}), queue=FakeQueue()
        )


def test_a_silent_provider_fails_the_job_and_names_the_segments(tmp_path):
    queue = FakeQueue()
    with pytest.raises(Exception) as error:
        _runner(RecordingStore(), ToneProvider(silent=True), work_dir=tmp_path).run(
            _job({"language": "en-US", "max_attempts": 1}), queue=queue
        )
    assert getattr(error.value, "code", "") in {"TTS_SEGMENTS_UNRESOLVED", "TTS_JOB_FAILED"}
    failure = queue.named("fail")[0]
    assert failure["code"] == "TTS_SEGMENTS_UNRESOLVED"
    assert "1" in failure["message"]


def test_segment_ids_limit_the_work(tmp_path):
    store = RecordingStore()
    _runner(store, work_dir=tmp_path).run(_job({"language": "en-US", "segment_ids": [2]}), queue=FakeQueue())
    written = store.runs[0]["segments"]
    assert [segment.segment_id for segment in written] == [2]


def test_pronunciations_are_loaded_for_the_spoken_language(tmp_path):
    store = RecordingStore()
    _runner(store, work_dir=tmp_path).run(
        _job({"language": "hi-Latn", "pronunciations": True}), queue=FakeQueue()
    )
    assert store.pronunciations == [("00000000-0000-0000-0000-000000000007", ("hi",))]
