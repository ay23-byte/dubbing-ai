from __future__ import annotations

from dubverse_worker.readiness import evaluate_readiness


def ok_database() -> str:
    return "reachable"


def ok_ffmpeg() -> str:
    return "ffmpeg version 7.1"


def test_a_fully_configured_worker_is_ready(config):
    report = evaluate_readiness(config, database_probe=ok_database, ffmpeg_probe=ok_ffmpeg)

    assert report.ready is True
    assert report.blocking_failures == []
    payload = report.as_dict()
    assert payload["status"] == "ready"
    assert payload["checks"]["database"] == {"ok": True, "detail": "reachable", "required": True}
    assert payload["checks"]["providers"]["ok"] is True


def test_an_unreachable_database_blocks_readiness(config):
    def broken() -> str:
        raise RuntimeError("connection refused")

    report = evaluate_readiness(config, database_probe=broken, ffmpeg_probe=ok_ffmpeg)

    assert report.ready is False
    assert [check.name for check in report.blocking_failures] == ["database"]
    assert report.as_dict()["checks"]["database"]["detail"] == "connection refused"


def test_missing_binaries_block_readiness(config):
    def missing() -> str:
        raise RuntimeError("ffmpeg is not installed in this image")

    report = evaluate_readiness(config, database_probe=ok_database, ffmpeg_probe=missing)

    assert report.ready is False
    assert report.as_dict()["checks"]["ffmpeg"]["ok"] is False


def test_missing_providers_block_readiness(base_env):
    from dubverse_worker.config import load_config

    unconfigured = load_config(base_env)
    report = evaluate_readiness(unconfigured, database_probe=ok_database, ffmpeg_probe=ok_ffmpeg)

    assert report.ready is False
    detail = report.as_dict()["checks"]["providers"]["detail"]
    assert "no provider configured for: asr, mt, tts" in detail


def test_zero_spend_cap_is_reported_even_with_providers(configured_env, base_env):
    from dubverse_worker.config import load_config

    # Bypass the config-level rejection to prove the readiness check also guards it.
    config = load_config(configured_env)
    object.__setattr__(config, "spend_cap_usd", 0.0)

    report = evaluate_readiness(config, database_probe=ok_database, ffmpeg_probe=ok_ffmpeg)
    assert report.ready is False
    assert "rule R7" in report.as_dict()["checks"]["spend_cap"]["detail"]
