from __future__ import annotations

import pytest
from dubverse_worker.config import describe_capabilities, load_config
from dubverse_worker.errors import ConfigError


def test_defaults_are_conservative(base_env):
    config = load_config(base_env)

    assert config.database_url.startswith("postgresql://")
    assert config.port == 8081
    assert config.host == "0.0.0.0"
    assert config.lease_seconds == 900
    assert config.max_attempts == 3
    assert config.run_loop is True
    # No provider named -> the pipeline is not usable, and that is reported, not guessed.
    assert config.pipeline_configured is False
    assert config.provider_status() == {
        "asr": "unconfigured",
        "mt": "unconfigured",
        "tts": "unconfigured",
        "separation": "unconfigured",
    }


def test_every_metered_stage_and_a_cap_make_the_pipeline_configured(config):
    assert config.pipeline_configured is True
    assert config.spend_cap_usd == 25.0
    assert describe_capabilities(config)["providers"]["asr"] == "whisper"


def test_client_visible_secret_names_are_fatal(base_env):
    with pytest.raises(ConfigError) as error:
        load_config({**base_env, "VITE_SUPABASE_SERVICE_ROLE_KEY": "oops"})

    assert "VITE_SUPABASE_SERVICE_ROLE_KEY" in str(error.value)
    assert "server secret" in str(error.value)


def test_a_named_provider_without_a_spend_cap_is_rejected(base_env):
    # Rule R7: metered providers may not be enabled with the cap left at zero.
    with pytest.raises(ConfigError) as error:
        load_config({**base_env, "ASR_PROVIDER": "whisper", "MT_PROVIDER": "madlad", "TTS_PROVIDER": "chatterbox"})

    assert "MONTHLY_SPEND_CAP_USD is 0" in str(error.value)


def test_a_bad_database_url_is_rejected(base_env):
    with pytest.raises(ConfigError) as error:
        load_config({**base_env, "DATABASE_URL": "mysql://nope"})
    assert "postgres:// or postgresql://" in str(error.value)


def test_all_problems_are_reported_together(base_env):
    with pytest.raises(ConfigError) as error:
        load_config({**base_env, "WORKER_PORT": "0", "JOB_LEASE_SECONDS": "5", "LOG_LEVEL": "chatty"})

    problems = error.value.problems
    assert any("WORKER_PORT" in problem for problem in problems)
    assert any("JOB_LEASE_SECONDS" in problem for problem in problems)
    assert any("LOG_LEVEL" in problem for problem in problems)
    assert len(problems) == 3


def test_numeric_parsing_rejects_garbage(base_env):
    with pytest.raises(ConfigError) as error:
        load_config({**base_env, "WORKER_POLL_SECONDS": "fast"})
    assert "WORKER_POLL_SECONDS must be a number" in str(error.value)


def test_warning_level_is_normalised(base_env):
    assert load_config({**base_env, "LOG_LEVEL": "WARNING"}).log_level == "warn"


def test_loop_can_be_disabled_for_health_only_probes(base_env):
    assert load_config({**base_env, "WORKER_RUN_LOOP": "false"}).run_loop is False
