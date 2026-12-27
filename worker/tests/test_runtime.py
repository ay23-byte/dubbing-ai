from __future__ import annotations

import pytest
from dubverse_worker.errors import ConfigError, WorkerError


def test_build_runtime_refuses_an_invalid_environment():
    from dubverse_worker.__main__ import build_runtime

    with pytest.raises(ConfigError):
        build_runtime({"DATABASE_URL": "mysql://nope"})


def test_build_runtime_reports_readiness_and_never_claims_to_be_ready_when_unconfigured(base_env):
    from dubverse_worker.__main__ import build_runtime

    runtime = build_runtime(base_env)
    config, logger, readiness, pipeline_factory, queue = runtime[:5]
    transcribe_factory, can_dub, translate_factory, synthesize_factory = runtime[5], runtime[6], runtime[7], runtime[8]
    report = readiness()

    assert config.database_url.startswith("postgresql://")
    assert queue is not None
    assert callable(pipeline_factory)
    # No providers, no ffmpeg in this environment: not ready, with reasons.
    assert report.ready is False
    names = set(report.as_dict()["checks"])
    # Phase 13 added `models` (are the configured weights the bytes we pinned?) and `accelerator` (CPU or GPU,
    # and whether GPU inference has ever been verified here). Both are informational unless a pinned file's
    # digest actually disagrees.
    assert names == {
        "database",
        "ffmpeg",
        "asr",
        "mt",
        "tts",
        "models",
        "accelerator",
        "spend_cap",
        "pipeline",
    }
    assert report.as_dict()["checks"]["models"]["required"] is False
    assert report.as_dict()["checks"]["accelerator"]["required"] is False
    # Transcription is required and missing; the full pipeline is reported but not blocking.
    assert report.as_dict()["checks"]["asr"]["ok"] is False
    assert report.as_dict()["checks"]["pipeline"]["required"] is False
    # Translation is informational: reported unavailable, but it does not make the worker unready.
    assert report.as_dict()["checks"]["mt"]["ok"] is False
    assert report.as_dict()["checks"]["mt"]["required"] is False
    # Synthesis is informational in the same way, and says why it cannot run instead of pretending.
    assert report.as_dict()["checks"]["tts"]["required"] is False
    tts_check = report.as_dict()["checks"]["tts"]
    if not tts_check["ok"]:
        # When no voice model is installed the check must say what is missing, not merely be false.
        assert "no TTS provider can run" in tts_check["detail"]
    # No ASR engine and no translation/synthesis: transcription cannot run and dubbing must not start.
    assert can_dub() is False
    with pytest.raises(WorkerError, match="ASR is not configured"):
        transcribe_factory()
    with pytest.raises(WorkerError, match="MT_PROVIDER|no transcript can be translated"):
        translate_factory()
    # A synthesis runner needs the translated segments it speaks, so without a database it refuses too.
    with pytest.raises(WorkerError, match="voice provider can run|DATABASE_URL"):
        synthesize_factory()


def test_main_exits_non_zero_with_the_problem_list(monkeypatch, capsys):
    from dubverse_worker import __main__ as entrypoint

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("WORKER_PORT", "70000")

    code = entrypoint.main([])

    captured = capsys.readouterr()
    assert code == 2
    assert "WORKER_PORT" in captured.err


def test_a_transcribe_capable_worker_reports_ready_without_translation(base_env):
    """ASR alone is enough to be ready: the readiness report says so, and says dubbing is not possible."""
    from dubverse_worker.__main__ import build_runtime

    runtime = build_runtime({**base_env, "ASR_PROVIDER": "pocketsphinx", "WORKER_RUN_LOOP": "false"})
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
    ) = runtime

    report = readiness()
    checks = report.as_dict()["checks"]

    assert checks["asr"]["ok"] is True
    assert "pocketsphinx" in checks["asr"]["detail"]
    assert checks["pipeline"]["ok"] is False
    assert can_dub() is False
    # The runner is constructible even though no translation provider exists.
    assert transcribe_factory() is not None
    # ... and the translation runner refuses, by name, instead of translating with nothing.
    with pytest.raises(WorkerError, match="MT_PROVIDER|no transcript can be translated"):
        translate_factory()
    # Synthesis is always reported, and never silently absent: either it can speak, or it names the gap.
    assert checks["tts"]["required"] is False
    assert checks["tts"]["ok"] or "no TTS provider can run" in checks["tts"]["detail"]
