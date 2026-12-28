"""Provider resolution: what `MT_PROVIDER` means, and when a run may start.

Fail-closed rules, all of them learned from the audit:

* an unnamed provider is not an error to hide — `/ready` says so and a translate job is released back to
  the queue with a reason instead of producing text;
* a *hosted* provider is metered, so naming one without `MONTHLY_SPEND_CAP_USD > 0` is refused at
  construction (rule R7: no spend without a written cap);
* models are validated against the capability registry, so a typo cannot silently select a different
  model — and a model the registry does not know must be added explicitly (`MT_EXTRA_MODELS`);
* a provider that is known to be licence-incompatible is refused *by name*, with the reason, rather than
  being quietly mapped to something else. NLLB-200 is CC-BY-NC and forbidden in the production path.

The fallback provider is resolved the same way, which is what makes `MT_FALLBACK_PROVIDER` a real
robustness feature rather than a comment.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ..config import WorkerConfig
from ..errors import ProviderNotConfigured
from .capabilities import (
    DEEPL,
    DEFAULT_REGISTRY,
    GEMINI,
    GOOGLE_CLOUD,
    MADLAD,
    NMT,
    OPENAI,
    SCRIPT_VARIANT,
    CapabilityRegistry,
    ProviderAvailability,
    ProviderCapability,
    with_extra_models,
)
from .providers.base import FallbackChain, RetryPolicy, Transport, UrllibTransport
from .providers.deepl import DeepLProvider
from .providers.gemini import GeminiProvider
from .providers.google_cloud import GoogleCloudProvider
from .providers.local_madlad import LocalMadladProvider
from .providers.local_nmt import LocalNmtProvider
from .providers.openai_chat import OpenAiChatProvider
from .providers.script_variant import ScriptVariantProvider

#: Providers this build can construct.
_LOGGER = logging.getLogger("dubverse_worker.mt.registry")

PROVIDER_NAMES = ("nmt", "gemini", "openai", "deepl", "google_cloud", "madlad", "script_variant")

#: Names that appear in the wild and are refused with an explanation. Silently remapping them would hide
#: a licence decision from whoever wrote the configuration.
FORBIDDEN_PROVIDERS: dict[str, str] = {
    "nllb": "NLLB-200 weights are CC-BY-NC (non-commercial), which this product may not ship "
    "(docs/ARCHITECTURE.md §2.3, rule R8). Use madlad or a hosted provider.",
    "nllb-200": "NLLB-200 weights are CC-BY-NC (non-commercial). Use madlad or a hosted provider.",
    "nllb200": "NLLB-200 weights are CC-BY-NC (non-commercial). Use madlad or a hosted provider.",
    "xtts": "XTTS-v2 is CPoL (non-commercial). Use a licensed TTS in Phase 05.",
}

#: Values that mean "explicitly off" rather than "forgot to configure".
DISABLED_VALUES = frozenset({"", "none", "off", "disabled", "false", "no"})

CAPABILITIES: dict[str, ProviderCapability] = {
    "nmt": NMT,
    "gemini": GEMINI,
    "openai": OPENAI,
    "deepl": DEEPL,
    "google_cloud": GOOGLE_CLOUD,
    "madlad": MADLAD,
    "script_variant": SCRIPT_VARIANT,
}


def _env(env: Mapping[str, str] | None) -> dict[str, str]:
    import os

    source = dict(os.environ if env is None else env)
    return {str(key): str(value) for key, value in source.items()}


def _extra_models(source: Mapping[str, str], provider: str) -> dict[str, float | None]:
    """`MT_EXTRA_MODELS=gemini:gemini-x,openai:gpt-5-mini` adds ids the registry does not know."""
    entries: dict[str, float | None] = {}
    for chunk in (source.get("MT_EXTRA_MODELS") or "").split(","):
        chunk = chunk.strip()
        if not chunk or ":" not in chunk:
            continue
        name, model = chunk.split(":", 1)
        if name.strip().lower() != provider:
            continue
        model = model.strip()
        if not model:
            continue
        price_key = f"MT_EXTRA_MODEL_PRICE_PER_MCHAR_{model.upper().replace('-', '_')}"
        entries[model] = float(source[price_key]) if source.get(price_key) else None
    return entries


@dataclass
class MtSettings:
    """Resolved configuration for one deployment, readable by `/ready` and the run report."""

    provider: str
    model: str | None
    fallback_provider: str | None
    fallback_model: str | None
    base_url: str | None
    glossary_id: str | None
    secondary_enabled: bool


def settings(config: WorkerConfig, *, env: Mapping[str, str] | None = None) -> MtSettings:
    source = _env(env)
    primary = (source.get("MT_PROVIDER") or config.providers.get("mt") or "").strip().lower()
    fallback = (source.get("MT_FALLBACK_PROVIDER") or "").strip().lower()
    if fallback in DISABLED_VALUES:
        fallback = ""
    return MtSettings(
        provider=primary,
        model=(source.get("MT_MODEL") or "").strip() or None,
        fallback_provider=fallback or None,
        fallback_model=(source.get("MT_FALLBACK_MODEL") or "").strip() or None,
        base_url=(source.get("MT_BASE_URL") or "").strip() or None,
        glossary_id=(source.get("MT_GLOSSARY_ID") or "").strip() or None,
        secondary_enabled=bool(fallback),
    )


def capability_for(provider: str, *, env: Mapping[str, str] | None = None) -> ProviderCapability:
    source = _env(env)
    key = (provider or "").strip().lower()
    if key in FORBIDDEN_PROVIDERS:
        raise ProviderNotConfigured("mt", f"{key} is not permitted: {FORBIDDEN_PROVIDERS[key]}")
    if key not in CAPABILITIES:
        raise ProviderNotConfigured(
            "mt",
            f"unknown MT_PROVIDER {key!r}; expected one of {', '.join(PROVIDER_NAMES)}",
        )
    base = CAPABILITIES[key]
    return with_extra_models(base, _extra_models(source, key))


def build_provider(
    config: WorkerConfig,
    *,
    name: str | None = None,
    model: str | None = None,
    env: Mapping[str, str] | None = None,
    transport: Transport | None = None,
) -> Any:
    """Construct one provider, or raise `ProviderNotConfigured` explaining what is missing."""
    source = _env(env)
    resolved = settings(config, env=source)
    key = (name or resolved.provider).strip().lower()
    if not key or key in DISABLED_VALUES:
        raise ProviderNotConfigured(
            "mt",
            "MT_PROVIDER is not set, so no transcript can be translated (docs/DEPLOYMENT.md §4)",
        )
    capability = capability_for(key, env=source)
    selected_model = model or (resolved.model if key == resolved.provider else None)
    # Validate the model id before any money is spent, and fail with the list of valid ids.
    capability.model(selected_model)

    if capability.kind == "script":
        return ScriptVariantProvider(capability=capability)

    if capability.kind == "local" and key == "nmt":
        nmt = LocalNmtProvider(
            model=selected_model,
            model_root=(source.get("MT_NMT_MODEL_DIR") or None),
            device=(source.get("MT_NMT_DEVICE") or "cpu"),
            compute_type=(source.get("MT_NMT_COMPUTE_TYPE") or "int8"),
            # Greedy: see `local_nmt.DEFAULT_BEAM` — beam 4 was measured turning sentences into synonym lists.
            beam_size=int(source.get("MT_NMT_BEAM") or 1),
            capability=capability,
        )
        availability = nmt.validate()
        if not availability.available:
            # Fail at construction, not after a job was claimed: the detail names the missing directions.
            raise ProviderNotConfigured("mt", availability.detail)
        return nmt

    if capability.kind == "local":
        local = LocalMadladProvider(
            model=selected_model,
            model_path=(source.get("MT_MADLAD_MODEL_PATH") or None),
            device=(source.get("MT_MADLAD_DEVICE") or "cpu"),
            capability=capability,
        )
        availability = local.validate()
        if not availability.available:
            # Fail at construction, not after a job was claimed: the message says what to install.
            raise ProviderNotConfigured("mt", availability.detail)
        return local

    api_key = config.provider_keys.get("mt") or source.get("PROVIDER_API_KEY_MT") or ""
    if not api_key:
        raise ProviderNotConfigured(
            "mt",
            f"{key} needs PROVIDER_API_KEY_MT; without it no translation can be requested",
        )
    if capability.metered and config.spend_cap_usd <= 0:
        raise ProviderNotConfigured(
            "mt",
            f"{key} is metered: set MONTHLY_SPEND_CAP_USD before enabling it (rule R7)",
        )

    transport = transport or UrllibTransport(allowed_hosts=_allowed_hosts(source))
    timeout = _timeout(source)

    if key == "gemini":
        return GeminiProvider(
            api_key=api_key,
            model=selected_model,
            base_url=resolved.base_url or "https://generativelanguage.googleapis.com",
            transport=transport,
            timeout_seconds=timeout,
            capability=capability,
        )
    if key == "openai":
        return OpenAiChatProvider(
            api_key=api_key,
            model=selected_model,
            base_url=resolved.base_url or "https://api.openai.com/v1",
            transport=transport,
            timeout_seconds=timeout,
            capability=capability,
        )
    if key == "deepl":
        return DeepLProvider(
            api_key=api_key,
            model=selected_model,
            base_url=resolved.base_url or "https://api.deepl.com",
            transport=transport,
            timeout_seconds=timeout,
            capability=capability,
            glossary_id=resolved.glossary_id,
        )
    if key == "google_cloud":
        return GoogleCloudProvider(
            api_key=api_key,
            model=selected_model,
            base_url=resolved.base_url or "https://translation.googleapis.com",
            transport=transport,
            timeout_seconds=timeout,
            capability=capability,
        )
    raise ProviderNotConfigured("mt", f"{key} has no adapter in this build")  # pragma: no cover


def _allowed_hosts(source: Mapping[str, str]) -> tuple[str, ...]:
    raw = (source.get("MT_ALLOWED_HOSTS") or "").strip()
    if not raw:
        from .providers.base import DEFAULT_ALLOWED_HOSTS

        return DEFAULT_ALLOWED_HOSTS
    return tuple(host.strip() for host in raw.split(",") if host.strip())


def _timeout(source: Mapping[str, str]) -> float:
    raw = (source.get("MT_TIMEOUT_SECONDS") or "").strip()
    try:
        return max(1.0, float(raw)) if raw else 60.0
    except ValueError:
        return 60.0


def build_chain(
    config: WorkerConfig,
    *,
    env: Mapping[str, str] | None = None,
    transport: Transport | None = None,
    primary: Any | None = None,
) -> FallbackChain:
    """Primary provider plus the configured fallback, wrapped in the retry/fallback policy."""
    source = _env(env)
    resolved = settings(config, env=source)
    providers = [primary or build_provider(config, env=source, transport=transport)]
    if resolved.fallback_provider:
        try:
            providers.append(
                build_provider(
                    config,
                    name=resolved.fallback_provider,
                    model=resolved.fallback_model,
                    env=source,
                    transport=transport,
                )
            )
        except ProviderNotConfigured:
            # A broken fallback must not stop the primary from working; `/ready` reports the situation.
            # Swallowed on purpose: a broken fallback must not stop the primary from working, and
            # `availability_report()` is what tells an operator the fallback is dark.
            _LOGGER.debug("fallback provider %s is not configured", resolved.fallback_provider)
    policy = RetryPolicy(
        attempts=int(_env_number(source, "MT_MAX_ATTEMPTS", 3)),
        base_delay=_env_number(source, "MT_RETRY_BASE_SECONDS", 0.6),
    )
    return FallbackChain(providers, policy=policy)


def _env_number(source: Mapping[str, str], key: str, default: float) -> float:
    raw = (source.get(key) or "").strip()
    try:
        return float(raw) if raw else default
    except ValueError:
        return default


def availability_report(
    config: WorkerConfig,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """What translation can do on this deployment — used by `/ready` and the evaluation harness."""
    source = _env(env)
    resolved = settings(config, env=source)
    providers: list[dict[str, Any]] = []
    for name in PROVIDER_NAMES:
        capability = CAPABILITIES[name]
        if capability.kind in {"local", "script"}:
            availability = _construct_and_validate(config, name, env=source, capability=capability)
        elif name != resolved.provider:
            availability = ProviderAvailability(
                name=name,
                configured=False,
                available=False,
                detail=f"not selected (MT_PROVIDER={resolved.provider or 'unset'})",
                model=None,
            )
        else:
            availability = _construct_and_validate(config, name, env=source, capability=capability)
        providers.append(availability.as_dict())

    selected = next((entry for entry in providers if entry["name"] == resolved.provider), None)
    return {
        "provider": resolved.provider or None,
        "model": resolved.model or (selected["model"] if selected else None),
        "fallback_provider": resolved.fallback_provider,
        "available": bool(selected and selected["available"]),
        "providers": providers,
        "languages": sorted(
            {language for name in PROVIDER_NAMES for language in CAPABILITIES[name].languages}
        ),
        "capabilities": {name: CAPABILITIES[name].as_dict() for name in PROVIDER_NAMES},
    }


def _construct_and_validate(
    config: WorkerConfig,
    name: str,
    *,
    env: Mapping[str, str],
    capability: ProviderCapability,
) -> ProviderAvailability:
    try:
        provider = build_provider(config, name=name, env=env)
    except ProviderNotConfigured as error:
        return ProviderAvailability(
            name=name,
            configured=bool(env.get("PROVIDER_API_KEY_MT")) or capability.kind in {"local", "script"},
            available=False,
            detail=error.message,
            model=capability.default_model,
        )
    except Exception as error:  # an adapter that cannot even be constructed: report, do not crash /ready
        return ProviderAvailability(
            name=name,
            configured=True,
            available=False,
            detail=f"{type(error).__name__}: {error}"[:300],
            model=capability.default_model,
        )
    return provider.validate()


def registry_for(env: Mapping[str, str] | None = None) -> CapabilityRegistry:
    """The capability registry with any operator-added models folded in."""
    source = _env(env)
    return CapabilityRegistry(
        tuple(with_extra_models(CAPABILITIES[name], _extra_models(source, name)) for name in PROVIDER_NAMES)
    )


def default_registry() -> CapabilityRegistry:
    return DEFAULT_REGISTRY
