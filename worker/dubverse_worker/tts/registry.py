"""Provider construction and the fallback chain.

One place decides which provider runs. The rules, in order:

  1. the provider named in `TTS_PROVIDER` is tried first;
  2. otherwise every locally-available provider, cheapest first (Kokoro before a hosted call);
  3. a provider that reports itself unavailable is skipped *with its reason recorded*, not silently dropped;
  4. a voice that names a provider (`kokoro:hf_alpha`) is only ever rendered by that provider;
  5. if nothing can run, `build_provider` raises `ProviderNotConfigured` — the same fail-closed behaviour the
     transcription and translation stages have, so a job is released rather than producing silence.

The chain records every attempt, so a run row can show "kokoro failed on this segment, piper produced it"
instead of a single opaque provider name.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from ..errors import ProviderNotConfigured
from .capabilities import (
    DEFAULT_REGISTRY,
    FORBIDDEN_PROVIDERS,
    NON_PRODUCT_PROVIDERS,
    ProviderAvailability,
    availability,
)
from .providers.base import Synthesizer
from .providers.chatterbox import ChatterboxProvider
from .providers.kokoro_onnx import KokoroOnnxProvider
from .providers.piper import PiperProvider

#: Local providers, cheapest first. Kokoro is ~0.5x realtime on two cores; Piper is faster but has no
#: Japanese. Hosted providers are only used when explicitly configured.
LOCAL_ORDER = ("kokoro", "piper", "chatterbox")

#: Every provider this module can build. A name outside this map is a configuration error, not a fallback.
BUILDERS: dict[str, Callable[..., Synthesizer]] = {
    "kokoro": KokoroOnnxProvider,
    "piper": PiperProvider,
    "chatterbox": ChatterboxProvider,
}


@dataclass
class Attempt:
    """One provider's try at one segment."""

    provider: str
    model: str
    ok: bool
    detail: str = ""
    error_code: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"provider": self.provider, "model": self.model, "ok": self.ok, "detail": self.detail,
                "error_code": self.error_code}


@dataclass
class ProviderChain:
    """An ordered set of providers, with the availability record that explains what is missing."""

    providers: list[Synthesizer] = field(default_factory=list)
    report: dict[str, ProviderAvailability] = field(default_factory=dict)
    attempts: list[Attempt] = field(default_factory=list)
    hosted_builder: Callable[[str], Synthesizer | None] | None = None

    @property
    def names(self) -> list[str]:
        return [provider.name for provider in self.providers]

    def available_names(self) -> list[str]:
        return [name for name, entry in self.report.items() if entry.available]

    def primary(self) -> Synthesizer:
        if not self.providers:
            raise ProviderNotConfigured("tts", "no voice provider can run: " + self.reasons())
        return self.providers[0]

    def reasons(self) -> str:
        if not self.report:
            return "no provider was configured"
        return "; ".join(f"{name}: {entry.detail}" for name, entry in self.report.items() if not entry.available)

    def for_voice(self, voice_id: str) -> list[Synthesizer]:
        """Providers that may render a voice id (`kokoro:hf_alpha` → only Kokoro)."""
        if ":" not in voice_id:
            return list(self.providers)
        wanted = voice_id.split(":", 1)[0]
        return [provider for provider in self.providers if provider.name == wanted]

    def synthesize(self, text: str, voice: Any, options: Any, *, phonemes: str | None = None):
        """Try each candidate provider in order; raise the last refusal if none works."""
        candidates = self.for_voice(voice.id)
        if not candidates and self.hosted_builder is not None and ":" in voice.id:
            hosted = self.hosted_builder(voice.id.split(":", 1)[0])
            if hosted is not None:
                candidates = [hosted]
        if not candidates:
            raise ProviderNotConfigured(
                "tts", f"no available provider can render voice {voice.id!r}: {self.reasons()}"
            )
        last_error: Exception | None = None
        for provider in candidates:
            try:
                return provider, provider.synthesize(text, voice, options, phonemes=phonemes)
            except Exception as error:
                self.attempts.append(
                    Attempt(
                        provider=getattr(provider, "name", "unknown"),
                        model=getattr(provider, "model", ""),
                        ok=False,
                        detail=getattr(error, "message", str(error))[:300],
                        error_code=getattr(error, "code", None),
                    )
                )
                last_error = error
        assert last_error is not None
        raise last_error


def build_provider(
    env: dict[str, str] | None = None,
    *,
    hosted_builder: Callable[[str], Synthesizer | None] | None = None,
    only: Iterable[str] | None = None,
) -> ProviderChain:
    """Build the chain for this deployment. Raises when nothing at all can run."""
    env = dict(env or {})
    report = availability(env)
    selected = (env.get("TTS_PROVIDER") or "").strip().lower()
    wanted = [name.strip().lower() for name in (only or []) if name.strip()]

    order: list[str] = []
    if wanted:
        order.extend(wanted)
    elif selected:
        order.append(selected)
    order.extend(name for name in LOCAL_ORDER if name not in order)

    providers: list[Synthesizer] = []
    for name in order:
        builder = BUILDERS.get(name)
        if builder is None:
            continue
        instance = builder()
        ready, _reason = instance.available()
        if ready:
            providers.append(instance)

    chain = ProviderChain(providers=providers, report=report, hosted_builder=hosted_builder)
    if not providers:
        raise ProviderNotConfigured("tts", "no voice provider can run: " + chain.reasons())
    return chain


def describe(env: dict[str, str] | None = None) -> dict[str, Any]:
    """The capability report `/ready` and the API expose, without instantiating any model."""
    report = availability(env)
    return {
        "providers": [DEFAULT_REGISTRY[name].to_dict() for name in sorted(DEFAULT_REGISTRY)],
        "availability": {name: entry.to_dict() for name, entry in report.items()},
        "languages": sorted({language for entry in DEFAULT_REGISTRY.values() for language in entry.languages}),
        "forbidden": dict(FORBIDDEN_PROVIDERS),
        "not_product_voices": dict(NON_PRODUCT_PROVIDERS),
    }
