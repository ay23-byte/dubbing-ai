"""Phase 13: model initialisation, caching and warm-up (task 13.09).

Warm-up is where a broken install shows up. These tests pin the three properties the implementation promises:
it is bounded, it is honest about failure, and it never substitutes an engine.
"""

from __future__ import annotations

from dubverse_worker import warmup
from dubverse_worker.config import load_config
from dubverse_worker.warmup import WarmResult, enabled, summarise, warm


def _engines(env: dict) -> dict:
    """Local engines, with a hard spend cap so the config loader does not (correctly) refuse the combination."""
    return {
        **env,
        "ASR_PROVIDER": "faster_whisper",
        "TTS_PROVIDER": "kokoro",
        "MONTHLY_SPEND_CAP_USD": "5",
    }


def test_warmup_can_be_disabled():
    assert enabled({"WORKER_WARMUP": "0"}) is False
    assert enabled({"WORKER_WARMUP": "false"}) is False
    assert enabled({"WORKER_WARMUP": "1"}) is True
    assert enabled({}) is True, "warm-up is on by default: the first job should not pay for the model load"


def test_only_configured_stages_are_warmed(base_env):
    config = load_config(base_env)  # no ASR, no TTS
    assert warmup.targets(config, env=base_env) == []


def test_warm_tts_reports_a_missing_model_instead_of_loading_nothing(tmp_path):
    result = warmup.warm_tts(env={"TTS_KOKORO_MODEL": str(tmp_path / "gone.onnx"), "TTS_KOKORO_VOICES": ""})
    assert result.ok is False
    assert "TTS_KOKORO_MODEL" in result.detail or "does not exist" in result.detail


def test_warm_asr_reports_an_unconfigured_engine(base_env):
    config = load_config(base_env)
    result = warmup.warm_asr(config, env=base_env)
    assert result.ok is False
    assert "ASR_PROVIDER" in result.detail


def test_warm_never_raises_and_respects_its_budget(base_env, monkeypatch):
    config = load_config(_engines(base_env))

    def slow_tts(**_: object) -> WarmResult:
        return WarmResult("tts", "kokoro", True, 5.0, "loaded")

    monkeypatch.setattr(warmup, "warm_tts", slow_tts)
    monkeypatch.setattr(warmup, "warm_asr", lambda *a, **k: WarmResult("asr", "faster_whisper", True, 5.0, "ok"))

    results = warm(config, env={**base_env, "FASTER_WHISPER_MODEL": "tiny"}, budget_seconds=60.0)
    assert [result.stage for result in results] == ["asr", "tts"]
    assert all(result.ok for result in results)

    # A spent budget skips the remaining targets, and says why: boot must not hang on a cold, slow disk.
    results = warm(config, env={**base_env, "FASTER_WHISPER_MODEL": "tiny"}, budget_seconds=0.0)
    assert results, "configured targets are still reported when the budget is exhausted"
    assert all(result.ok is False for result in results)
    assert all("budget" in result.detail for result in results)


def test_a_failing_target_is_reported_and_does_not_stop_the_others(base_env, monkeypatch):
    config = load_config(_engines(base_env))

    def boom(*_args: object, **_kwargs: object) -> WarmResult:
        raise RuntimeError("the checkpoint is corrupt")

    monkeypatch.setattr(warmup, "warm_asr", boom)
    monkeypatch.setattr(warmup, "warm_tts", lambda **_: WarmResult("tts", "kokoro", True, 1.0, "loaded"))

    results = warm(config, env={**base_env, "FASTER_WHISPER_MODEL": "tiny"})
    assert results[0].ok is False and "corrupt" in results[0].detail
    assert results[1].ok is True


def test_a_summary_is_ok_only_when_every_target_loaded():
    good = [WarmResult("tts", "kokoro", True, 1200.0, "loaded")]
    bad = [WarmResult("tts", "kokoro", False, 5.0, "no model")]
    assert summarise(good)["ok"] is True
    assert summarise(bad)["ok"] is False
    assert summarise([])["ok"] is True, "nothing configured is not a failure"
    assert summarise(good)["warmed"][0]["elapsed_ms"] == 1200.0


def test_the_silence_fixture_is_real_16khz_mono_silence(tmp_path):
    import wave

    path = warmup._silence_wav(tmp_path, seconds=0.5)
    with wave.open(str(path), "rb") as handle:
        assert handle.getnchannels() == 1
        assert handle.getframerate() == 16000
        assert handle.getnframes() == 8000
        assert handle.readframes(handle.getnframes()) == b"\x00\x00" * 8000
