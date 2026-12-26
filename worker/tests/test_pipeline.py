from __future__ import annotations

import pytest
from dubverse_worker.adapters import AdapterSet, MissingAdapter, resolve_adapters
from dubverse_worker.errors import MediaError, ProviderNotConfigured
from dubverse_worker.ffmpeg import MediaInfo
from dubverse_worker.pipeline import Pipeline, assert_can_process, required_stages, run_job

from fakes import FakeAsr, FakeFfmpeg, FakeMt, FakeQueue, FakeTts, make_job


def complete_adapters() -> AdapterSet:
    return AdapterSet(asr=FakeAsr(), mt=FakeMt(), tts=FakeTts(), separation=MissingAdapter("separation", ""))


def test_unconfigured_deployment_exposes_no_usable_adapter(config):
    adapters = resolve_adapters(config)

    assert adapters.is_complete() is False
    assert adapters.missing() == ["asr", "mt", "tts", "separation"]
    with pytest.raises(ProviderNotConfigured) as error:
        assert_can_process(adapters)
    assert "asr, mt, tts" in str(error.value)


def test_a_named_but_unimplemented_provider_still_fails_closed(base_env):
    from dubverse_worker.config import load_config

    # A named provider requires a spend cap (rule R7); the cap is what lets the config load, and the
    # missing integration is what makes the adapter fail closed.
    config = load_config({**base_env, "ASR_PROVIDER": "some-vendor", "MONTHLY_SPEND_CAP_USD": "5"})
    adapters = resolve_adapters(config)

    with pytest.raises(ProviderNotConfigured) as error:
        adapters.asr.transcribe(None, language="en")  # type: ignore[arg-type]
    assert "some-vendor" in str(error.value)


def test_only_the_stages_the_deployment_can_run_are_required():
    without_separation = AdapterSet(FakeAsr(), FakeMt(), FakeTts(), MissingAdapter("separation", ""))
    assert "separate" not in required_stages(without_separation)

    with_separation = AdapterSet(FakeAsr(), FakeMt(), FakeTts(), object())
    assert "separate" in required_stages(with_separation)


def test_a_job_without_a_usable_adapter_is_failed_with_a_typed_code(tmp_path, logger):
    queue = FakeQueue()
    pipeline = Pipeline(ffmpeg=FakeFfmpeg(), adapters=resolve_adapters(_unconfigured()), work_dir=tmp_path)

    result = run_job(make_job(), queue=queue, pipeline=pipeline, log=logger)

    assert result is None
    assert queue.named("complete") == []
    failures = queue.named("fail")
    assert failures[0]["code"] == "PROVIDER_NOT_CONFIGURED"
    assert "no adapter is available" in failures[0]["message"]


def _unconfigured():
    from dubverse_worker.config import load_config

    return load_config({"DATABASE_URL": "postgresql://x/y"})


def test_a_successful_run_records_every_stage_and_completes(tmp_path, logger):
    queue = FakeQueue()
    ffmpeg = FakeFfmpeg()
    recorded: list[tuple[str, int]] = []
    pipeline = Pipeline(
        ffmpeg=ffmpeg,
        adapters=complete_adapters(),
        work_dir=tmp_path,
        on_stage=lambda stage, percent: recorded.append((stage, percent)),
    )

    result = run_job(make_job(), queue=queue, pipeline=pipeline, log=logger)

    assert result is not None
    assert [stage for stage, _ in recorded] == ["ingest", "transcribe", "translate", "synthesize", "mux"]
    assert [percent for _, percent in recorded] == sorted(percent for _, percent in recorded)
    assert queue.named("complete") != []
    assert queue.named("fail") == []
    # Real media was probed, the audio extracted the same way production does it.
    assert ffmpeg.calls[0] == ("probe", "https://example.com/source.mp4")
    assert any(call[0] == "extract_audio" for call in ffmpeg.calls)
    assert any(call[0] == "mux" for call in ffmpeg.calls)
    # Translations come from the adapter, never from a built-in table.
    assert result.segments[0].translated_text == "[hi] Hello"


def test_media_without_audio_fails_before_any_transcription(tmp_path):
    queue = FakeQueue()
    ffmpeg = FakeFfmpeg(media=MediaInfo(10.0, "mov,mp4", "h264", None, 1280, 720))
    adapters = complete_adapters()
    pipeline = Pipeline(ffmpeg=ffmpeg, adapters=adapters, work_dir=tmp_path)

    result = run_job(make_job(), queue=queue, pipeline=pipeline)

    assert result is None
    assert queue.named("fail")[0]["code"] == "MEDIA_INVALID"
    assert "no audio track" in queue.named("fail")[0]["message"]
    assert adapters.asr.calls == []


def test_a_non_https_source_is_refused(tmp_path):
    queue = FakeQueue()
    pipeline = Pipeline(ffmpeg=FakeFfmpeg(), adapters=complete_adapters(), work_dir=tmp_path)
    job = make_job(payload={"video_url": "file:///etc/passwd"})

    assert run_job(job, queue=queue, pipeline=pipeline) is None
    failure = queue.named("fail")[0]
    assert failure["code"] == "MEDIA_INVALID"
    assert "https" in failure["message"]


def test_an_empty_transcript_is_not_treated_as_success(tmp_path):
    class EmptyAsr(FakeAsr):
        def transcribe(self, audio_path, *, language):
            return []

    adapters = AdapterSet(asr=EmptyAsr(), mt=FakeMt(), tts=FakeTts(), separation=MissingAdapter("separation", ""))
    queue = FakeQueue()
    pipeline = Pipeline(ffmpeg=FakeFfmpeg(), adapters=adapters, work_dir=tmp_path)

    assert run_job(make_job(), queue=queue, pipeline=pipeline) is None
    assert queue.named("fail")[0]["code"] == "MEDIA_INVALID"


def test_probe_failures_are_reported_as_media_errors(tmp_path):
    class BrokenFfmpeg(FakeFfmpeg):
        def probe(self, source):
            raise MediaError("the source media could not be read")

    queue = FakeQueue()
    pipeline = Pipeline(ffmpeg=BrokenFfmpeg(), adapters=complete_adapters(), work_dir=tmp_path)

    assert run_job(make_job(), queue=queue, pipeline=pipeline) is None
    assert queue.named("fail")[0]["code"] == "MEDIA_INVALID"
