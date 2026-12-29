"""Centralised, validated worker configuration (FND-004).

The API and the worker must agree about what "configured" means; both fail closed and both refuse
client-visible names for secrets (`VITE_*` / `NEXT_PUBLIC_*`), so a mis-prefixed key cannot leak.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from .errors import ConfigError

PUBLIC_PREFIXES = ("VITE_", "NEXT_PUBLIC_")

# Variables that must never be client-visible.
SECRET_ENV_NAMES = (
    "SUPABASE_SERVICE_ROLE_KEY",
    "DATABASE_URL",
    "SUPABASE_DB_URL",
    "STRIPE_SECRET_KEY",
    "STRIPE_WEBHOOK_SECRET",
    "PROVIDER_API_KEY_ASR",
    "PROVIDER_API_KEY_MT",
    "PROVIDER_API_KEY_TTS",
    "HF_TOKEN",
)

STAGES = ("asr", "mt", "tts", "separation")

#: ASR engines that run on our own hardware at no per-call cost. Everything else — and every MT/TTS
#: provider — is treated as metered, so naming one requires a hard spend cap (rule R7).
UNMETERED_ASR_PROVIDERS = frozenset({"pocketsphinx", "faster_whisper"})


def _int(env: dict, key: str, default: int, problems: list[str], *, minimum: int, maximum: int) -> int:
    raw = env.get(key)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        value = int(str(raw).strip())
    except ValueError:
        problems.append(f"{key} must be an integer, got {raw!r}")
        return default
    if not minimum <= value <= maximum:
        problems.append(f"{key} must be between {minimum} and {maximum}, got {value}")
        return default
    return value


def _float(env: dict, key: str, default: float, problems: list[str], *, minimum: float, maximum: float) -> float:
    raw = env.get(key)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        value = float(str(raw).strip())
    except ValueError:
        problems.append(f"{key} must be a number, got {raw!r}")
        return default
    if not minimum <= value <= maximum:
        problems.append(f"{key} must be between {minimum} and {maximum}, got {value}")
        return default
    return value


@dataclass(frozen=True)
class WorkerConfig:
    database_url: str
    providers: dict[str, str]
    provider_keys: dict[str, str]
    spend_cap_usd: float
    worker_id: str
    port: int
    host: str
    log_level: str
    lease_seconds: int
    max_attempts: int
    poll_interval_seconds: float
    work_dir: str
    ffmpeg_bin: str
    ffprobe_bin: str
    run_loop: bool
    extra: dict = field(default_factory=dict)

    @property
    def database_configured(self) -> bool:
        return bool(self.database_url)

    @property
    def pipeline_configured(self) -> bool:
        """A job may only be accepted when every metered stage has a provider."""
        return all(bool(self.providers.get(stage)) for stage in ("asr", "mt", "tts"))

    def provider_status(self) -> dict[str, str]:
        return {stage: (self.providers.get(stage) or "unconfigured") for stage in STAGES}


#: Translation providers that cost nothing per call: local checkpoints (MADLAD, OPUS-MT via CTranslate2) and
#: the in-repo transliterator. Naming one of these must not demand a spend cap — an operator who set
#: MONTHLY_SPEND_CAP_USD=0 has said "no vendor spend", not "no translation".
UNMETERED_MT_PROVIDERS = frozenset({"madlad", "nmt", "script_variant", "none", "disabled"})

#: Voice engines that run on our own hardware at no per-call cost. Kokoro is an ONNX graph executed by
#: onnxruntime in this process and Piper is a local binary; naming either of them does not create spend, so
#: demanding a budget cap for them would only teach operators to set a fake one. Everything else — including an
#: unrecognised name — stays metered, because "I have never heard of it" must not mean "it is free".
UNMETERED_TTS_PROVIDERS = frozenset({"kokoro", "piper", "espeak-ng", "espeak_ng"})


def metered_stages(providers: dict[str, str]) -> list[str]:
    """Which named stages bill per call. Local ASR engines do not; anything unrecognised does."""
    stages: list[str] = []
    asr = (providers.get("asr") or "").strip()
    if asr and asr not in UNMETERED_ASR_PROVIDERS:
        stages.append("asr")
    mt = (providers.get("mt") or "").strip()
    if mt and mt not in UNMETERED_MT_PROVIDERS:
        stages.append("mt")
    tts = (providers.get("tts") or "").strip()
    if tts and tts not in UNMETERED_TTS_PROVIDERS:
        stages.append("tts")
    return stages


def load_config(env: dict | None = None) -> WorkerConfig:
    """Validate the environment once, at startup. Raises `ConfigError` listing every problem."""
    source = dict(os.environ if env is None else env)
    problems: list[str] = []

    for secret in SECRET_ENV_NAMES:
        for prefix in PUBLIC_PREFIXES:
            if source.get(prefix + secret):
                problems.append(
                    f"{prefix}{secret} is client-visible but contains a server secret; rename it to {secret}"
                )

    database_url = (source.get("DATABASE_URL") or source.get("SUPABASE_DB_URL") or "").strip()
    if database_url and not database_url.startswith(("postgres://", "postgresql://")):
        problems.append("DATABASE_URL must be a postgres:// or postgresql:// connection string")

    providers = {stage: (source.get(f"{stage.upper()}_PROVIDER") or "").strip() for stage in STAGES}
    provider_keys = {
        stage: (source.get(f"PROVIDER_API_KEY_{stage.upper()}") or "").strip() for stage in STAGES
    }

    log_level = (source.get("LOG_LEVEL") or "info").strip().lower()
    if log_level not in {"debug", "info", "warn", "warning", "error"}:
        problems.append(f"LOG_LEVEL must be one of debug/info/warn/error, got {log_level!r}")
    if log_level == "warning":
        log_level = "warn"

    spend_cap = _float(source, "MONTHLY_SPEND_CAP_USD", 0.0, problems, minimum=0.0, maximum=1_000_000.0)
    metered = metered_stages(providers)
    if spend_cap == 0.0 and metered:
        problems.append(
            "MONTHLY_SPEND_CAP_USD is 0 while metered providers are named ("
            + ", ".join(metered)
            + ") — set a hard cap before enabling them (rule R7, docs/DEPLOYMENT.md §5)"
        )

    config = WorkerConfig(
        database_url=database_url,
        providers=providers,
        provider_keys=provider_keys,
        spend_cap_usd=spend_cap,
        worker_id=(source.get("WORKER_ID") or f"worker-{os.getpid()}").strip(),
        port=_int(source, "WORKER_PORT", 8081, problems, minimum=1, maximum=65535),
        host=(source.get("WORKER_HOST") or "0.0.0.0").strip(),
        log_level=log_level,
        lease_seconds=_int(source, "JOB_LEASE_SECONDS", 900, problems, minimum=30, maximum=86_400),
        max_attempts=_int(source, "JOB_MAX_ATTEMPTS", 3, problems, minimum=1, maximum=10),
        poll_interval_seconds=_float(source, "WORKER_POLL_SECONDS", 2.0, problems, minimum=0.1, maximum=300.0),
        work_dir=(source.get("WORK_DIR") or "/tmp/dubverse-worker").strip(),
        ffmpeg_bin=(source.get("FFMPEG_BIN") or "ffmpeg").strip(),
        ffprobe_bin=(source.get("FFPROBE_BIN") or "ffprobe").strip(),
        run_loop=(source.get("WORKER_RUN_LOOP") or "true").strip().lower() not in {"0", "false", "no"},
    )

    if problems:
        raise ConfigError(problems)
    return config


def describe_capabilities(config: WorkerConfig) -> dict:
    """Machine-readable summary surfaced by `/ready` and by the API's capability report."""
    return {
        "database": config.database_configured,
        "pipeline": config.pipeline_configured,
        "providers": config.provider_status(),
        "spendCapUsd": config.spend_cap_usd,
        "workerId": config.worker_id,
    }
