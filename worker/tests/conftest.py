from __future__ import annotations

import sys
from pathlib import Path

import pytest

WORKER_ROOT = Path(__file__).resolve().parents[1]
if str(WORKER_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKER_ROOT))

from dubverse_worker.config import WorkerConfig  # noqa: E402
from dubverse_worker.log import configure_logging  # noqa: E402


@pytest.fixture
def base_env() -> dict:
    return {
        "DATABASE_URL": "postgresql://dubverse:dubverse@localhost:5432/dubverse",
        "LOG_LEVEL": "info",
    }


@pytest.fixture
def configured_env(base_env: dict) -> dict:
    """An environment where every metered stage is named *and* a hard cap exists (rule R7)."""
    return {
        **base_env,
        "ASR_PROVIDER": "whisper",
        "MT_PROVIDER": "madlad",
        "TTS_PROVIDER": "chatterbox",
        "PROVIDER_API_KEY_ASR": "test-key-asr",
        "PROVIDER_API_KEY_MT": "test-key-mt",
        "PROVIDER_API_KEY_TTS": "test-key-tts",
        "MONTHLY_SPEND_CAP_USD": "25",
    }


@pytest.fixture
def config(configured_env: dict) -> WorkerConfig:
    from dubverse_worker.config import load_config

    return load_config(configured_env)


@pytest.fixture
def logger():
    import io

    stream = io.StringIO()
    logger = configure_logging("debug", stream=stream)
    logger.stream = stream  # exposed for assertions
    return logger
