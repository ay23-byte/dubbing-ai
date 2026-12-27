"""Tests appended to the Phase 13 suites for the defects the container job found.

Each one is a defect that a green `docker build` could not have caught:

* a local voice engine was treated as metered, so a local-only worker could not boot without a fake budget — and
  the evidence job set `MONTHLY_SPEND_CAP_USD=0`, the configuration was rejected, the capability probe fell back
  to an empty config and `/ready` blamed `ASR_PROVIDER` instead of the real fault;
* the capability matrix had no way to say "your configuration was rejected";
* the renderer's duration gate read the *container* duration, which subtitle and audio padding inflate by 0.6 s,
  so the same evidence passed with PyAV and failed with ffprobe;
* the synthetic source clip was cut to the length of the voice take (`-shortest`), so the gate compared a 7.0 s
  plan with a 6.4 s fixture.
"""

from __future__ import annotations

import pytest
from dubverse_worker import capabilities
from dubverse_worker.config import load_config, metered_stages


@pytest.fixture(autouse=True)
def _clear_toolchain_cache():
    from dubverse_worker.render import bin as bin_mod

    bin_mod.reset_cache()
    yield
    bin_mod.reset_cache()


def test_local_voice_engines_do_not_require_a_budget_cap():
    """Kokoro is an ONNX graph in this process; naming it cannot spend money."""
    assert metered_stages({"asr": "faster_whisper", "mt": "madlad", "tts": "kokoro"}) == []
    assert metered_stages({"tts": "piper"}) == []
    # …and an unknown voice engine is still treated as metered, because "unheard of" must not mean "free".
    assert metered_stages({"tts": "some-hosted-voice"}) == ["tts"]
    assert metered_stages({"tts": "chatterbox"}) == ["tts"]


def test_a_local_only_worker_boots_without_a_budget(base_env):
    config = load_config(
        {
            **base_env,
            "ASR_PROVIDER": "faster_whisper",
            "MT_PROVIDER": "madlad",
            "TTS_PROVIDER": "kokoro",
            "MONTHLY_SPEND_CAP_USD": "0",
        }
    )
    assert config.providers["tts"] == "kokoro"
    assert config.spend_cap_usd == 0.0


def test_a_rejected_configuration_is_reported_instead_of_blaming_the_provider():
    """`MONTHLY_SPEND_CAP_USD=0` with a metered provider must read as a configuration fault, not "ASR not set"."""
    matrix = capabilities.matrix(
        {"ASR_PROVIDER": "whisper", "TTS_PROVIDER": "kokoro", "MONTHLY_SPEND_CAP_USD": "0"}
    )
    assert matrix["configuration"]["ok"] is False
    assert "MONTHLY_SPEND_CAP_USD" in matrix["configuration"]["detail"]

    asr_engine = matrix["stages"]["asr"]["engines"][0]
    assert asr_engine["available"] is False
    assert "configuration was rejected" in asr_engine["detail"]
    assert "ASR_PROVIDER is not set" not in asr_engine["detail"]


def test_a_valid_configuration_is_reported_as_valid():
    matrix = capabilities.matrix({"ASR_PROVIDER": "faster_whisper", "MONTHLY_SPEND_CAP_USD": "0"})
    assert matrix["configuration"]["ok"] is True


def _ffprobe_like(format_seconds: float, video_seconds: float) -> dict:
    return {
        "streams": [
            {
                "codec_type": "video",
                "codec_name": "h264",
                "width": 640,
                "height": 360,
                "pix_fmt": "yuv420p",
                "avg_frame_rate": "25/1",
                "duration": str(video_seconds),
                "nb_frames": "160",
            },
            {"codec_type": "audio", "codec_name": "aac", "channels": 1, "sample_rate": "24000",
             "duration": str(video_seconds)},
        ],
        "format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": str(format_seconds), "size": "498317"},
    }


def test_the_duration_gate_measures_the_picture_not_the_subtitle_padding(tmp_path):
    """The render is as long as its source; a subtitle track that runs to the plan is not a duration defect."""
    from dubverse_worker.render.verify import _normalise_probe

    payload = _normalise_probe(_ffprobe_like(format_seconds=7.0, video_seconds=6.4), reader="ffprobe")
    assert payload["duration_seconds"] == 7.0
    assert payload["video"]["duration_seconds"] == 6.4
    # what the gate will now compare against the source
    measured = float(payload["video"]["duration_seconds"] or payload["duration_seconds"])
    assert measured == pytest.approx(6.4)
    # …while the reader still exposes the container duration for the A/V consistency check
    assert abs(payload["duration_seconds"] - measured) <= 1.0


def test_the_synthetic_source_is_padded_to_the_plan_instead_of_cut_to_the_take(tmp_path):
    from dubverse_worker.render.commands import synthetic_video_command

    padded = synthetic_video_command(
        "ffmpeg", out=tmp_path / "src.mp4", width=640, height=360, fps=25, seconds=7.0,
        audio_in=tmp_path / "dub.wav", pad_to_seconds=7.0,
    )
    assert "-shortest" not in padded
    assert "apad" in padded
    assert padded[padded.index("-t") + 1] == "7.000"

    unpadded = synthetic_video_command(
        "ffmpeg", out=tmp_path / "src.mp4", width=640, height=360, fps=25, seconds=7.0,
        audio_in=tmp_path / "dub.wav",
    )
    assert "-shortest" in unpadded
    assert "apad" not in unpadded


def test_the_evidence_builds_its_fixture_with_the_padding():
    """A test can only fail if it looks at the call that matters: the source clip's own construction."""
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "dubverse_worker" / "evidence.py").read_text(encoding="utf-8")
    assert "pad_to_seconds=seconds" in source, "the evidence fixture would be cut to the take again"
