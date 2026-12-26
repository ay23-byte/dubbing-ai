from __future__ import annotations

import pytest
from dubverse_worker.errors import ConfigError


def test_build_runtime_refuses_an_invalid_environment():
    from dubverse_worker.__main__ import build_runtime

    with pytest.raises(ConfigError):
        build_runtime({"DATABASE_URL": "mysql://nope"})


def test_build_runtime_reports_readiness_and_never_claims_to_be_ready_when_unconfigured(base_env):
    from dubverse_worker.__main__ import build_runtime

    config, logger, readiness, pipeline_factory, queue = build_runtime(base_env)
    report = readiness()

    assert config.database_url.startswith("postgresql://")
    assert queue is not None
    assert callable(pipeline_factory)
    # No providers, no ffmpeg in this environment: not ready, with reasons.
    assert report.ready is False
    names = set(report.as_dict()["checks"])
    assert names == {"database", "ffmpeg", "providers", "spend_cap"}


def test_main_exits_non_zero_with_the_problem_list(monkeypatch, capsys):
    from dubverse_worker import __main__ as entrypoint

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("WORKER_PORT", "70000")

    code = entrypoint.main([])

    captured = capsys.readouterr()
    assert code == 2
    assert "WORKER_PORT" in captured.err
