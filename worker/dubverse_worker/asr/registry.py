"""Provider selection: one place that decides what ASR actually runs, and refuses when nothing can.

`ASR_PROVIDER` names the engine; everything else is engine configuration. An unknown name, a missing
key, a missing model or a metered provider without a spend cap is a **configuration** failure with a
specific code — the job remains queued (rule R3) instead of producing a transcript nobody can trust.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from ..config import WorkerConfig
from ..errors import ProviderNotConfigured
from .providers import (
    FasterWhisperProvider,
    HostedAsrNotConfigured,
    HostedWhisperProvider,
    PocketsphinxProvider,
    PocketsphinxUnavailable,
)

#: Provider names accepted by `ASR_PROVIDER`.
KNOWN_PROVIDERS = ("faster_whisper", "hosted_whisper", "pocketsphinx")


@dataclass(frozen=True)
class AsrCapability:
    provider: str
    configured: bool
    available: bool
    reason: str
    languages: str
    engine: str | None = None

    def as_record(self) -> dict:
        return {
            "provider": self.provider,
            "configured": self.configured,
            "available": self.available,
            "reason": self.reason,
            "languages": self.languages,
            "engine": self.engine,
        }


def _env(env: dict | None) -> dict:
    return dict(os.environ if env is None else env)


def create_asr_provider(config: WorkerConfig, *, env: dict | None = None):
    """Instantiate the configured provider, or raise `ProviderNotConfigured`."""
    source = _env(env)
    name = (config.providers.get("asr") or "").strip()

    if not name:
        raise ProviderNotConfigured("asr", "ASR_PROVIDER is not set (docs/DEPLOYMENT.md §4)")

    if name == "pocketsphinx":
        try:
            return PocketsphinxProvider(model_dir=source.get("ASR_MODEL_DIR") or None)
        except PocketsphinxUnavailable as error:
            raise ProviderNotConfigured("asr", error.message) from error

    if name == "faster_whisper":
        provider = FasterWhisperProvider(
            model_size=source.get("FASTER_WHISPER_MODEL") or "small",
            model_path=source.get("FASTER_WHISPER_MODEL_PATH") or None,
            device=source.get("FASTER_WHISPER_DEVICE") or "cpu",
            compute_type=source.get("FASTER_WHISPER_COMPUTE_TYPE") or "int8",
        )
        if source.get("ASR_REQUIRE_PINNED", "").lower() in {"true", "1", "yes"}:
            from ..models import verify_whisper_pins

            if not provider.model_path:
                raise ProviderNotConfigured("asr", "pinned production ASR requires FASTER_WHISPER_MODEL_PATH")
            try:
                verify_whisper_pins(Path(provider.model_path), provider.model_size)
            except ValueError as error:
                raise ProviderNotConfigured("asr", str(error)) from error
        ok, reason = provider.available()
        if not ok:
            raise ProviderNotConfigured("asr", f"faster-whisper is not usable: {reason}")
        return provider

    if name == "hosted_whisper":
        try:
            return HostedWhisperProvider(
                base_url=source.get("ASR_BASE_URL") or "",
                api_key=config.provider_keys.get("asr") or "",
                model=source.get("ASR_MODEL") or "whisper-1",
                allowed_hosts=tuple(
                    host.strip()
                    for host in (source.get("ASR_ALLOWED_HOSTS") or "api.openai.com,api.groq.com").split(",")
                    if host.strip()
                ),
                spend_cap_usd=config.spend_cap_usd,
            )
        except HostedAsrNotConfigured as error:
            raise ProviderNotConfigured("asr", error.message) from error

    raise ProviderNotConfigured(
        "asr",
        f"unknown ASR_PROVIDER {name!r}; expected one of {', '.join(KNOWN_PROVIDERS)}",
    )


@lru_cache(maxsize=1)
def _faster_whisper_coverage() -> str:
    """Describe faster-whisper's language coverage from the engine's own table.

    This used to be the literal "99 languages", which contradicted the 100 codes the tokenizer actually defines and
    had no way of going stale gracefully. Counting the table means the number in `/ready`, in the capability matrix
    and in the documentation cannot drift from the engine that will do the work.
    """
    try:
        from faster_whisper.tokenizer import _LANGUAGE_CODES
    except Exception:
        return "multilingual (auto-detect)"
    return f"multilingual ({len(_LANGUAGE_CODES)} languages, auto-detect)"


def asr_capability(config: WorkerConfig, *, env: dict | None = None) -> AsrCapability:
    """Describe what ASR can do here, without raising — used by `/ready` and the capability report."""
    source = _env(env)
    name = (config.providers.get("asr") or "").strip()
    if not name:
        return AsrCapability("unconfigured", False, False, "ASR_PROVIDER is not set", "none")

    try:
        provider = create_asr_provider(config, env=source)
    except ProviderNotConfigured as error:
        return AsrCapability(
            name,
            bool(config.provider_keys.get("asr")) or name == "pocketsphinx",
            False,
            error.message,
            "none",
        )

    engine = getattr(provider, "model", None)
    if name == "faster_whisper":
        languages = _faster_whisper_coverage()
    elif name == "hosted_whisper":
        languages = "multilingual (provider-dependent, auto-detect)"
    else:
        languages = "English (en-US only)"
    return AsrCapability(name, True, True, "ready", languages, engine)


def describe_asr(config: WorkerConfig, *, env: dict | None = None) -> dict:
    """The `/ready` payload fragment for ASR."""
    capability = asr_capability(config, env=env)
    return capability.as_record()
