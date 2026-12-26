"""The `translate` job runner: what it stores, what it refuses, and what it never invents.

These tests use a deterministic stub provider. That is not a claim that translation works — the live
provider runs are recorded honestly in `docs/PHASE_04_MT_EVALUATION.md` — it is a claim that the *job*
either persists attributed, validated translations or fails with a code, and never completes on nothing.
"""

from __future__ import annotations

import json

import pytest
from dubverse_worker.errors import ProviderNotConfigured
from dubverse_worker.mt.capabilities import GEMINI, ProviderAvailability
from dubverse_worker.mt.providers.base import FallbackChain
from dubverse_worker.mt.types import (
    BatchRequest,
    MtError,
    ProviderResponse,
    TranslationSegment,
    Usage,
)
from dubverse_worker.queue import QueuedJob
from dubverse_worker.translate_job import TranslateJobRunner, is_translate_job
from dubverse_worker.translations import WrittenTranslation

# ---------------------------------------------------------------- fakes


class StubProvider:
    """Translates by prefixing the target code. Deterministic, offline, and obviously not a translation."""

    name = "stub"
    model_name = "stub-v1"
    capability = GEMINI

    def __init__(self, *, table=None, fail_on=None, error=None):
        self.table = table or {}
        self.fail_on = fail_on
        self.error = error
        self.batches: list[BatchRequest] = []

    def validate(self) -> ProviderAvailability:
        return ProviderAvailability(
            name=self.name, configured=True, available=True, detail="stub", model=self.model_name
        )

    def translate(self, batch: BatchRequest, *, prompt=None) -> ProviderResponse:
        self.batches.append(batch)
        if self.fail_on is not None and len(self.batches) >= self.fail_on:
            raise self.error or MtError("the provider failed", details={"code": "MT_PROVIDER_ERROR"})
        translations = {
            segment.segment_id: self.table.get(segment.segment_id, f"[{batch.target_language}] {segment.source_text}")
            for segment in batch.segments
        }
        return ProviderResponse(
            translations=translations,
            usage=Usage(
                requests=1,
                input_chars=batch.input_chars,
                output_chars=sum(len(text) for text in translations.values()),
                input_tokens=10,
                output_tokens=10,
                latency_ms=5.0,
            ),
            model=self.model_name,
        )


class BrokenProvider(StubProvider):
    """A chain member that cannot even be constructed into a working call: `ProviderNotConfigured`."""

    def translate(self, batch, *, prompt=None):
        # Raised *before* any text is produced: the job must be released, not failed.
        raise ProviderNotConfigured("mt", "no key")


class StubStore:
    """In-memory double of `TranslationStore`; records what the job asked it to persist."""

    def __init__(self, segments, existing=None, glossary=None, fails=False):
        self.segments = segments
        self.existing = existing or []
        self.glossary = glossary
        self.fails = fails
        self.calls: list[tuple[str, dict]] = []

    def load_transcript(self, project_id):
        self.calls.append(("load_transcript", {"project_id": project_id}))
        if self.fails:
            raise RuntimeError("relation transcript_segments does not exist")
        return list(self.segments)

    def load_existing(self, project_id, language):
        self.calls.append(("load_existing", {"project_id": project_id, "language": language}))
        return list(self.existing)

    def load_glossary_by_id(self, glossary_id, *, source_language, target_language):
        self.calls.append(("load_glossary_by_id", {"glossary_id": glossary_id}))
        return self.glossary

    def write_run(self, project_id, outcome, *, glossary_id=None):
        self.calls.append(
            (
                "write_run",
                {
                    "project_id": project_id,
                    "language": outcome.target_language,
                    "segments": len(outcome.segments),
                    "glossary_id": glossary_id,
                    "texts": [segment.text for segment in outcome.segments],
                    "status": outcome.report.status,
                },
            )
        )
        return WrittenTranslation(
            run_id=7,
            segments=len(outcome.segments),
            flagged=0,
            status="succeeded",
            language=outcome.target_language,
        )

    def replace_segments(self, project_id, outcome):
        self.calls.append(
            (
                "replace_segments",
                {
                    "project_id": project_id,
                    "language": outcome.target_language,
                    "ids": [segment.segment_id for segment in outcome.segments],
                },
            )
        )
        return WrittenTranslation(
            run_id=8,
            segments=len(outcome.segments),
            flagged=0,
            status="succeeded",
            language=outcome.target_language,
        )

    def record_failure(self, project_id, **kwargs):
        self.calls.append(("record_failure", {"project_id": project_id, **kwargs}))
        return 9

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]

    def args(self, name: str) -> list[dict]:
        return [payload for call, payload in self.calls if call == name]


class RecordingQueue:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def progress(self, job, *, stage, percent):
        self.calls.append(("progress", {"stage": stage, "percent": percent}))

    def complete(self, job):
        self.calls.append(("complete", {}))

    def fail(self, job, *, stage, code, message):
        self.calls.append(("fail", {"stage": stage, "code": code, "message": message}))
        return "failed"

    def release(self, job, *, stage, code, message):
        self.calls.append(("release", {"stage": stage, "code": code, "message": message}))
        return "queued"

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]

    def args(self, name: str) -> list[dict]:
        return [payload for call, payload in self.calls if call == name]


def _job(payload: dict, *, project_id: int = 4, kind: str = "translate") -> QueuedJob:
    return QueuedJob(
        id="11111111-1111-1111-1111-111111111111",
        project_id=project_id,
        owner_email="",
        correlation_id="corr",
        attempts=1,
        payload=payload,
        kind=kind,
    )


def _segments(*texts: str, language: str = "en") -> list[TranslationSegment]:
    return [
        TranslationSegment(
            segment_id=index + 1,
            sequence=index + 1,
            start_ms=index * 2000,
            end_ms=(index + 1) * 2000,
            source_text=text,
            source_language=language,
            speaker_label="SPEAKER_00",
        )
        for index, text in enumerate(texts)
    ]


def _runner(store, provider=None, **kwargs) -> TranslateJobRunner:
    return TranslateJobRunner(
        chain=FallbackChain([provider or StubProvider()]),
        store=store,
        work_dir=".",
        **kwargs,
    )


# ---------------------------------------------------------------- routing


def test_a_translate_job_is_recognised_by_kind_and_by_payload():
    assert is_translate_job(_job({"target_languages": ["hi"]})) is True
    assert is_translate_job(_job({"kind": "translate"}, kind="dub")) is True
    assert is_translate_job(_job({"target_languages": ["hi"]}, kind="dub")) is False


# ---------------------------------------------------------------- happy path


def test_a_translate_job_persists_one_run_per_language_and_completes():
    store = StubStore(_segments("Hello there.", "How are you?"))
    queue = RecordingQueue()

    written = _runner(store).run(_job({"target_languages": ["hi", "ja"]}), queue=queue)

    assert [entry.language for entry in written] == ["hi", "ja"]
    assert store.names().count("write_run") == 2
    assert store.args("write_run")[0]["texts"] == ["[hi] Hello there.", "[hi] How are you?"]
    assert store.args("write_run")[1]["texts"] == ["[ja] Hello there.", "[ja] How are you?"]
    assert queue.names()[-1] == "complete"
    assert "fail" not in queue.names()


def test_a_single_target_language_may_be_given_as_a_string():
    store = StubStore(_segments("Hello."))

    written = _runner(store).run(_job({"target_language": "Hindi"}), queue=RecordingQueue())

    assert [entry.language for entry in written] == ["hi"]


def test_a_duplicate_target_is_translated_once():
    store = StubStore(_segments("Hello."))

    written = _runner(store).run(_job({"target_languages": ["hi", "hi"]}), queue=RecordingQueue())

    assert len(written) == 1
    assert store.names().count("write_run") == 1


def test_a_requested_glossary_is_loaded_through_the_store_and_its_id_recorded():
    from dubverse_worker.mt.glossary import Glossary, GlossaryTerm

    glossary = Glossary(
        name="brand",
        source_language="en",
        target_language="hi",
        terms=(GlossaryTerm(source="Aurora", target="ऑरोरा"),),
        version=2,
        id=31,
    )
    store = StubStore(_segments("Aurora is here."), glossary=glossary)
    runner = _runner(store)  # no injected loader: the job uses the store's own glossary read

    written = runner.run(_job({"target_languages": ["hi"], "glossary_id": 31}), queue=RecordingQueue())

    assert store.names().count("load_glossary_by_id") == 1
    assert store.args("write_run")[0]["glossary_id"] == 31
    assert written[0].status == "succeeded"


# ---------------------------------------------------------------- refusals


def test_an_empty_transcript_completes_with_nothing_rather_than_failing():
    store = StubStore([])
    queue = RecordingQueue()

    assert _runner(store).run(_job({"target_languages": ["hi"]}), queue=queue) == []
    assert queue.names() == ["complete"]
    assert store.names() == ["load_transcript"]


def test_a_job_with_no_target_language_fails_with_a_code():
    store = StubStore(_segments("Hello."))
    queue = RecordingQueue()

    with pytest.raises(MtError) as raised:
        _runner(store).run(_job({"target_languages": []}), queue=queue)

    assert raised.value.code == "MT_UNSUPPORTED_LANGUAGE"
    assert queue.names() == ["fail"]
    assert store.names() == []


def test_a_target_language_outside_the_registry_fails_before_any_call():
    store = StubStore(_segments("Hello."))
    queue = RecordingQueue()

    with pytest.raises(MtError) as raised:
        _runner(store).run(_job({"target_languages": ["klingon"]}), queue=queue)

    assert raised.value.code == "MT_UNSUPPORTED_LANGUAGE"
    assert queue.args("fail")[0]["code"] == "MT_UNSUPPORTED_LANGUAGE"
    assert store.names() == []


def test_an_unknown_transcript_language_is_refused_rather_than_assumed_to_be_english():
    store = StubStore(_segments("Hello.", language="und"))

    with pytest.raises(MtError) as raised:
        _runner(store).run(_job({"target_languages": ["hi"]}), queue=RecordingQueue())

    assert raised.value.code == "MT_LANGUAGE_UNKNOWN"
    assert store.names().count("record_failure") == 1
    assert store.args("record_failure")[0]["target_language"] == "hi"


def test_a_declared_source_language_overrides_an_unknown_transcript_language():
    store = StubStore(_segments("Hello.", language="und"))

    written = _runner(store).run(
        _job({"target_languages": ["hi"], "source_language": "en"}), queue=RecordingQueue()
    )

    assert written[0].language == "hi"
    assert store.args("write_run")[0]["texts"] == ["[hi] Hello."]


def test_a_missing_provider_releases_the_job_instead_of_failing_it(monkeypatch):
    """`ProviderNotConfigured` means "not now", so the job goes back to `queued` with no retry burnt."""
    store = StubStore(_segments("Hello."))
    queue = RecordingQueue()
    runner = _runner(store)

    def refuse(*_args, **_kwargs):
        raise ProviderNotConfigured("mt", "PROVIDER_API_KEY_MT is not set")

    monkeypatch.setattr(runner, "_run_language", refuse)

    with pytest.raises(ProviderNotConfigured):
        runner.run(_job({"target_languages": ["hi"]}), queue=queue)

    assert queue.names() == ["progress", "release"]
    assert queue.args("release")[0]["code"] == "PROVIDER_NOT_CONFIGURED"
    assert store.names() == ["load_transcript"]


def test_a_provider_failure_fails_the_job_and_records_why():
    store = StubStore(_segments("Hello."))
    queue = RecordingQueue()
    provider = StubProvider(
        fail_on=1,
        error=MtError("the model refused", details={"code": "MT_PROVIDER_REFUSED"}),
    )

    with pytest.raises(MtError) as raised:
        _runner(store, provider).run(_job({"target_languages": ["hi"]}), queue=queue)

    assert raised.value.code == "MT_PROVIDER_REFUSED"
    assert queue.names()[-1] == "fail"
    assert queue.args("fail")[0]["code"] == "MT_PROVIDER_REFUSED"
    failure = store.args("record_failure")[0]
    assert failure["error_code"] == "MT_PROVIDER_REFUSED"
    # Nothing was stored as a translation: a failed run never leaves machine-approved text behind.
    assert "write_run" not in store.names()


def test_an_unreadable_transcript_is_a_specific_failure():
    store = StubStore([], fails=True)

    with pytest.raises(Exception) as raised:
        _runner(store).run(_job({"target_languages": ["hi"]}), queue=RecordingQueue())

    assert "TRANSLATION_NO_TRANSCRIPT" in json.dumps(getattr(raised.value, "details", {})) or (
        "transcript could not be read" in str(raised.value)
    )


# ---------------------------------------------------------------- selective regeneration


def _existing_rows(segments: list[TranslationSegment]) -> list[dict]:
    return [
        {
            "id": index + 1,
            "transcript_segment_id": segment.segment_id,
            "language": "hi",
            "text": f"stored {segment.segment_id}",
            "status": "machine" if index else "edited",
            "flags": [] if index else ["name_unverified"],
            "qa": {"detail": {}},
            "provider": "stub",
            "model": "stub-v1",
            "tone": "neutral",
            "prompt_version": "mt-test",
            "source_hash": segment.source_hash,
            "transliteration": None,
            "edit_count": 0 if index else 1,
            "edited_at": None,
            "sequence": segment.sequence,
            "start_ms": segment.start_ms,
            "end_ms": segment.end_ms,
            "source_text": segment.source_text,
            "speaker_label": segment.speaker_label,
            "length": None,
        }
        for index, segment in enumerate(segments)
    ]


def test_selective_regeneration_only_replaces_the_named_segments():
    segments = _segments("One.", "Two.", "Three.")
    store = StubStore(segments, existing=_existing_rows(segments))
    queue = RecordingQueue()

    _runner(store).run(_job({"target_languages": ["hi"], "segment_ids": [2]}), queue=queue)

    assert "replace_segments" in store.names()
    assert "write_run" not in store.names()
    assert store.args("replace_segments")[0]["ids"] == [2]


def test_only_flagged_skips_a_human_edit_and_reports_it_as_skipped():
    segments = _segments("One.", "Two.")
    existing = _existing_rows(segments)
    existing[0]["flags"] = ["low_similarity"]  # edited: must not be regenerated implicitly
    existing[1]["text"] = ""
    existing[1]["status"] = "missing"
    store = StubStore(segments, existing=existing)

    _runner(store).run(_job({"target_languages": ["hi"], "only_flagged": True}), queue=RecordingQueue())

    assert store.args("replace_segments")[0]["ids"] == [2]


def test_selective_regeneration_with_nothing_flagged_stores_nothing():
    segments = _segments("One.")
    store = StubStore(segments, existing=_existing_rows(segments))
    queue = RecordingQueue()

    written = _runner(store).run(_job({"target_languages": ["hi"], "only_flagged": True}), queue=queue)

    assert "replace_segments" not in store.names()
    assert written[0].segments == 0
    assert queue.names()[-1] == "complete"


def test_selective_regeneration_without_prior_rows_translates_everything():
    segments = _segments("One.", "Two.")
    store = StubStore(segments, existing=[])

    _runner(store).run(_job({"target_languages": ["hi"], "segment_ids": [1]}), queue=RecordingQueue())

    assert store.args("write_run")[0]["segments"] == 2


# ---------------------------------------------------------------- payload hygiene


def test_the_prompt_carries_the_requested_tone():
    store = StubStore(_segments("Good morning."))
    provider = StubProvider()

    _runner(store, provider).run(_job({"target_languages": ["hi"], "tone": "formal"}), queue=RecordingQueue())

    assert provider.batches[0].tone == "formal"
