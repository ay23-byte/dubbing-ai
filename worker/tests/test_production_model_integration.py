from types import SimpleNamespace

import numpy as np
import pytest
from dubverse_worker.media.extract import write_wav
from dubverse_worker.qa import production_asr
from dubverse_worker.readiness import evaluate_readiness


def test_corrupted_model_blocks_claims(config):
    report = evaluate_readiness(
        config, database_probe=lambda: "ok", ffmpeg_probe=lambda: "ok",
        model_probe=lambda: (False, "digest mismatch"),
    )
    assert not report.ready
    assert report.check("models").required
    assert not report.check("pipeline").ok


def test_configured_but_unavailable_mt_is_not_full_pipeline(config):
    def broken():
        raise RuntimeError("checkpoint missing")
    report = evaluate_readiness(
        config, database_probe=lambda: "ok", ffmpeg_probe=lambda: "ok",
        asr_probe=lambda: "ok", mt_probe=broken, tts_probe=lambda: "ok",
        model_probe=lambda: (True, "ok"),
    )
    assert not report.check("pipeline").ok
    assert report.ready  # still supports transcription-only work


def test_verification_refuses_same_primary_checkpoint(tmp_path):
    with pytest.raises(ValueError, match="separate checkpoint"):
        production_asr.provider({"QA_ASR_MODEL": "small", "QA_ASR_MODEL_PATH": str(tmp_path),
                                 "FASTER_WHISPER_MODEL_PATH": str(tmp_path)})


@pytest.mark.parametrize("hypothesis,expected", [("hello world", True), ("", False), ("wrong words", False)])
def test_lexical_gate_uses_real_clip_and_engine(tmp_path, hypothesis, expected):
    audio = write_wav(tmp_path / "speech.wav", np.ones(16000, dtype=np.float32) * 0.1, 16000)

    class FakeRecognizer:
        model = "test-only-fake"
        def transcribe(self, path, *, language):
            assert path == audio
            assert language == "en"
            return SimpleNamespace(segments=[SimpleNamespace(text=hypothesis)])

    report = production_asr.verify_clips(
        [{"translated_text": "hello world"}], [{"index": 0, "path": str(audio)}], "en", FakeRecognizer()
    )
    assert report["executed"]
    assert report["passed"] is expected


def test_required_qa_without_weights_blocks_readiness(config, monkeypatch):
    monkeypatch.setenv("QA_ASR_REQUIRED", "true")
    monkeypatch.delenv("QA_ASR_MODEL_PATH", raising=False)
    report = evaluate_readiness(
        config, database_probe=lambda: "ok", ffmpeg_probe=lambda: "ok",
        asr_probe=lambda: "ok", mt_probe=lambda: "ok", tts_probe=lambda: "ok",
        model_probe=lambda: (True, "ok"),
    )
    assert not report.ready
    assert not report.check("qa_asr").ok


def test_verification_refuses_unpinned_weights(tmp_path):
    with pytest.raises(ValueError, match="asr-pins.json"):
        production_asr.provider({"QA_ASR_MODEL": "small", "QA_ASR_MODEL_PATH": str(tmp_path)})


def test_manifest_checks_only_selected_whisper_variant(tmp_path):
    from dubverse_worker.models import entry_paths, load_manifest

    entries = {entry.id: entry for entry in load_manifest().models}
    env = {"FASTER_WHISPER_MODEL": "base", "FASTER_WHISPER_MODEL_PATH": str(tmp_path)}
    assert entry_paths(entries["faster-whisper-base"], env)
    assert not entry_paths(entries["faster-whisper-large-v3"], env)


def test_diarizer_refuses_unknown_provider_and_missing_token():
    from dubverse_worker.asr.diarization import DiarizationUnavailable, probe_diarizer

    with pytest.raises(DiarizationUnavailable, match="unknown"):
        probe_diarizer({"DIARIZATION_PROVIDER": "typo"})
    with pytest.raises(DiarizationUnavailable, match="HF_TOKEN"):
        probe_diarizer({"DIARIZATION_PROVIDER": "pyannote"})
    assert probe_diarizer({"DIARIZATION_PROVIDER": "clustered"}) == "clustered"


def test_production_mix_invokes_selected_separator(tmp_path, monkeypatch):
    from dubverse_worker.orchestrator.production import mix
    from dubverse_worker.orchestrator.stages import StageContext

    rate = 16000
    t = np.arange(rate) / rate
    source = write_wav(tmp_path / "source.wav", 0.1 * np.sin(2 * np.pi * 180 * t), rate)
    clip = write_wav(tmp_path / "clip.wav", 0.2 * np.sin(2 * np.pi * 260 * t[:rate // 2]), rate)
    monkeypatch.setenv("SEPARATION_PROVIDER", "spectral-mask-v1")
    context = StageContext(
        job_id="test", project_id=1, workspace_id="test", payload={}, work_dir=tmp_path,
        outputs={"extract": {"audio_path": str(source)}, "align": {"placements": [
            {"segment_id": 0, "path": str(clip), "start_ms": 100, "end_ms": 600}
        ]}},
    )
    output = mix(context)
    assert output["separation"]["provider"] == "spectral-mask-v1"
    assert output["separation"]["artifacts"]["executed"] is True
    assert (tmp_path / "dubbed_master.wav").is_file()
