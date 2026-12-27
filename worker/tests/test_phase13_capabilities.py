"""Phase 13: the capability matrix and the readiness probes it feeds.

The matrix is what an operator reads before trusting a deployment, so these tests are about *honesty* as much as
about behaviour: an engine that is absent must be reported absent, a GPU that has never been exercised must be
reported unverified, and a corrupted model must block readiness rather than be averaged away.
"""

from __future__ import annotations

import json

import pytest
from dubverse_worker import capabilities
from dubverse_worker.render.bin import Toolchain


@pytest.fixture(autouse=True)
def _clear_toolchain_cache():
    from dubverse_worker.render import bin as bin_mod

    bin_mod.reset_cache()
    yield
    bin_mod.reset_cache()


def _fake_toolchain(**overrides) -> Toolchain:
    base = dict(
        ffmpeg="/usr/bin/ffmpeg",
        ffprobe="/usr/bin/ffprobe",
        ffmpeg_version="ffmpeg version 5.1.6",
        ffprobe_version="ffprobe version 5.1.6",
        source="path",
        encoders=("aac", "libx264", "libmp3lame", "mov_text"),
        filters=("ass", "subtitles"),
        notes=(),
    )
    base.update(overrides)
    return Toolchain(**base)


def test_ffmpeg_report_is_green_only_when_the_binaries_and_encoders_exist(monkeypatch):
    from dubverse_worker.render import bin as bin_mod

    monkeypatch.setattr(bin_mod, "resolve", lambda: _fake_toolchain())
    report = capabilities.ffmpeg_report({})
    assert report.available is True
    assert report.extra["can_burn_subtitles"] is True
    assert "ffprobe" in report.extra["ffprobe"]


def test_missing_ffmpeg_is_reported_with_the_reason(monkeypatch):
    from dubverse_worker.render import bin as bin_mod

    monkeypatch.setattr(
        bin_mod,
        "resolve",
        lambda: Toolchain(ffmpeg=None, ffprobe=None, ffmpeg_version=None, ffprobe_version=None, source="none"),
    )
    report = capabilities.ffmpeg_report({})
    assert report.available is False
    assert report.missing == ("ffmpeg binary",)


def test_a_build_without_libx264_cannot_claim_to_render(monkeypatch):
    from dubverse_worker.render import bin as bin_mod

    monkeypatch.setattr(bin_mod, "resolve", lambda: _fake_toolchain(encoders=("aac",), filters=()))
    report = capabilities.ffmpeg_report({})
    assert report.available is False
    assert "libx264 encoder" in report.missing


def test_gpu_inference_is_unverified_without_hardware(monkeypatch):
    ctranslate2 = pytest.importorskip("ctranslate2")  # an image dependency, not a development-lock one

    monkeypatch.setattr(ctranslate2, "get_cuda_device_count", lambda: 0)
    monkeypatch.setenv("GPU_INFERENCE_VERIFIED", "1")  # even a hopeful variable cannot make it verified
    report = capabilities.accelerator_report()
    assert report.available is True  # CPU is available
    assert report.provider == "cpu"
    assert report.extra["inference_verified"] is False
    assert "UNVERIFIED" in report.detail


def test_gpu_verification_requires_both_a_device_and_a_passing_run(monkeypatch):
    ctranslate2 = pytest.importorskip("ctranslate2")

    monkeypatch.setattr(ctranslate2, "get_cuda_device_count", lambda: 2)
    monkeypatch.delenv("GPU_INFERENCE_VERIFIED", raising=False)
    unclaimed = capabilities.accelerator_report({})
    assert unclaimed.extra["cuda_devices"] == 2
    assert unclaimed.extra["inference_verified"] is False

    verified = capabilities.accelerator_report({"GPU_INFERENCE_VERIFIED": "1"})
    assert verified.extra["inference_verified"] is True


def test_espeak_is_reported_as_a_phonemiser_with_its_licence():
    report = capabilities.espeak_report({})
    if not report.available:  # pragma: no cover - only when the wheel is absent
        pytest.skip("espeakng-loader is not installed in this environment")
    assert report.extra["licence"] == "GPL-3.0-or-later"
    assert report.detail == "library and data present"


def test_the_matrix_reports_every_stage_and_never_raises(base_env):
    payload = capabilities.matrix({**base_env})
    assert set(payload["stages"]) == {"asr", "mt", "tts", "render"}
    for stage in payload["stages"]:
        assert "available" in payload["stages"][stage]
        assert "engines" in payload["stages"][stage]
    assert payload["accelerator"]["provider"] in {"cpu", "cuda"}
    assert payload["summary"]["gpu_inference"] in {"verified", "unverified"}
    # A JSON round-trip: the CLI writes this and the report quotes it.
    assert json.loads(json.dumps(payload))["summary"] == payload["summary"]


def test_the_matrix_says_what_it_cannot_do_instead_of_omitting_it(base_env):
    payload = capabilities.matrix(base_env)  # no providers configured at all
    assert payload["summary"]["can_transcribe"] is False
    assert payload["summary"]["can_synthesise"] is False
    reasons = [engine["detail"] for engine in payload["stages"]["asr"]["engines"]]
    assert any("ASR_PROVIDER" in reason for reason in reasons), reasons


def test_readiness_check_passes_when_no_model_is_configured():
    ok, detail = capabilities.readiness_check({})
    assert ok is True
    assert "no model configured" in detail


def test_readiness_check_blocks_on_a_corrupted_model(tmp_path, monkeypatch):
    from dubverse_worker import models

    target = tmp_path / "kokoro-v1.0-q8.onnx"
    target.write_bytes(b"not the real weights")
    ok, detail = capabilities.readiness_check(
        {"TTS_KOKORO_MODEL": str(target), "TTS_KOKORO_VOICES": str(tmp_path / "voices-v1.0.npz")}
    )
    assert ok is False
    assert "digest mismatch" in detail
    # And the manifest identifies which entry failed, rather than blaming "the environment".
    checks = models.verify({"TTS_KOKORO_MODEL": str(target)}, fresh=True)
    assert any(check.corrupt for check in checks)


def test_the_cli_exits_zero_and_prints_json(capsys):
    code = capabilities.main(["--json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["verified_on"] == capabilities.VERIFIED_ON


def test_the_cli_fails_when_a_required_stage_cannot_run(capsys):
    code = capabilities.main(["--json", "--require", "tts"])
    payload = json.loads(capsys.readouterr().out)
    if payload["summary"]["can_synthesise"]:
        assert code == 0
    else:
        assert code == 1


def test_the_asr_coverage_string_counts_the_engines_own_table():
    """`/ready` said "99 languages" while the tokenizer defines 100 — a literal cannot stay true.

    13.06: the number a customer-facing readiness probe reports has to come from the engine that will do the work.
    """
    pytest.importorskip("faster_whisper")
    from dubverse_worker.asr.registry import _faster_whisper_coverage
    from faster_whisper.tokenizer import _LANGUAGE_CODES

    text = _faster_whisper_coverage()
    assert str(len(_LANGUAGE_CODES)) in text, text
    assert "auto-detect" in text


def test_no_module_hard_codes_a_language_count_for_whisper():
    """The stale literal, kept out. If it comes back, the readiness detail and the docs disagree again."""
    from pathlib import Path

    source = Path(__file__).resolve().parents[1] / "dubverse_worker"
    offenders = []
    for path in source.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for line in text.splitlines():
            # the claim form, not the historical note in the docstring that explains it
            if "multilingual (99" in line:
                offenders.append(f"{path.name}: {line.strip()}")
    assert not offenders, offenders
