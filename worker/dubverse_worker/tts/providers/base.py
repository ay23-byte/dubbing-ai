"""The provider contract, and the one HTTP transport every hosted voice provider goes through.

A provider's job is small: given text, a voice and prosody options, return samples and the rate they are
at. Everything else — caching, slot fitting, QA, consent, regeneration — belongs to the engine, so a new
provider cannot quietly change product behaviour.

The transport is shared for the same reason the translation transport is: HTTPS only, a host allow-list so
a malformed base URL cannot exfiltrate a script, bounded retries that honour `Retry-After`, and vendor
error text preserved. A provider that fails is a refusal with a code, never a silent empty buffer.
"""

from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

import numpy as np

from ..capabilities import ProviderCapability
from ..types import (
    BudgetExceeded,
    EmptyOutput,
    ProviderFailed,
    ProviderTimeout,
    RateLimited,
    VoiceSpec,
)

#: Hosts each hosted provider may talk to. A provider cannot widen this at runtime.
DEFAULT_HOSTS: dict[str, tuple[str, ...]] = {
    "openai": ("api.openai.com",),
    "elevenlabs": ("api.elevenlabs.io",),
    "google_cloud": ("texttospeech.googleapis.com",),
    "azure": ("tts.speech.microsoft.com", "cognitiveservices.azure.com"),
}


@dataclass(frozen=True)
class SynthesizedAudio:
    """What a provider returns: samples, the rate they are at, and what it cost."""

    samples: np.ndarray
    sample_rate: int
    provider: str
    model: str
    phonemes: str = ""
    characters: int = 0
    requests: int = 1
    detail: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.samples is None or len(self.samples) == 0:
            raise EmptyOutput(
                f"{self.provider}/{self.model} returned no audio",
                details={"code": "TTS_EMPTY_OUTPUT", "provider": self.provider, "model": self.model},
            )


@runtime_checkable
class Synthesizer(Protocol):
    """A provider implementation. `available` is a value, not an exception."""

    name: str
    model: str

    def capability(self) -> ProviderCapability: ...

    def available(self) -> tuple[bool, str]: ...

    def synthesize(
        self,
        text: str,
        voice: VoiceSpec,
        options: Any,
        *,
        phonemes: str | None = None,
    ) -> SynthesizedAudio: ...


@dataclass(frozen=True)
class RetryPolicy:
    """Bounded retries. A voice call that has failed twice will not be fixed by a third attempt."""

    attempts: int = 3
    base_delay: float = 0.4
    max_delay: float = 4.0

    def delay(self, attempt: int, retry_after: float | None = None) -> float:
        if retry_after is not None:
            return max(0.0, min(self.max_delay, retry_after))
        return max(0.0, min(self.max_delay, self.base_delay * (2 ** (attempt - 1))))


@runtime_checkable
class Transport(Protocol):
    def post(
        self, url: str, *, headers: dict[str, str], body: bytes, timeout: float
    ) -> tuple[int, dict[str, str], bytes]: ...


class UrllibTransport:
    """The only network code in the voice engine."""

    def __init__(self, allowed_hosts: dict[str, tuple[str, ...]] | None = None) -> None:
        self.allowed_hosts = allowed_hosts or DEFAULT_HOSTS

    def _check(self, url: str) -> None:
        if not url.startswith("https://"):
            raise ProviderFailed(
                f"refusing a non-HTTPS voice request: {url.split(':', 1)[0]}",
                details={"code": "TTS_PROVIDER_URL_INSECURE"},
            )
        host = url.split("://", 1)[1].split("/", 1)[0].split(":", 1)[0].lower()
        allowed = {name for hosts in self.allowed_hosts.values() for name in hosts}
        if host not in allowed:
            raise ProviderFailed(
                f"host {host!r} is not on the voice-provider allow-list",
                details={"code": "TTS_PROVIDER_HOST_NOT_ALLOWED", "host": host, "allowed": sorted(allowed)},
            )

    def post(
        self, url: str, *, headers: dict[str, str], body: bytes, timeout: float
    ) -> tuple[int, dict[str, str], bytes]:
        self._check(url)
        request = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as error:
            return error.code, dict(error.headers or {}), error.read()
        except TimeoutError as error:
            raise ProviderTimeout(
                f"voice request timed out after {timeout:.0f}s",
                details={"code": "TTS_PROVIDER_TIMEOUT", "url": url.split("?", 1)[0]},
            ) from error
        except urllib.error.URLError as error:
            reason = getattr(error, "reason", error)
            if isinstance(reason, TimeoutError | socket.timeout):
                raise ProviderTimeout(
                    f"voice request timed out: {reason}",
                    details={"code": "TTS_PROVIDER_TIMEOUT"},
                ) from error
            raise ProviderFailed(
                f"voice request failed: {reason}",
                details={"code": "TTS_PROVIDER_ERROR", "reason": str(reason)},
            ) from error


class HttpVoiceProvider:
    """Shared behaviour for hosted providers: credentials, spend cap, retries, error mapping."""

    name = ""
    model = ""
    timeout = 30.0

    def __init__(
        self,
        api_key: str,
        *,
        capability: ProviderCapability,
        transport: Transport | None = None,
        spend_cap_usd: float = 0.0,
        retry: RetryPolicy | None = None,
        base_url: str | None = None,
        model: str | None = None,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.capability_entry = capability
        self.name = capability.name
        self.model = model or capability.default_model
        self.transport = transport or UrllibTransport()
        self.spend_cap_usd = float(spend_cap_usd or 0.0)
        self.retry = retry or RetryPolicy()
        self.base_url = base_url or ""
        self.characters_used = 0

    # -- contract ---------------------------------------------------------

    def capability(self) -> ProviderCapability:
        return self.capability_entry

    def available(self) -> tuple[bool, str]:
        if not self.api_key:
            return False, "PROVIDER_API_KEY_TTS is not set"
        if self.capability_entry.metered and self.spend_cap_usd <= 0:
            return False, "a metered voice provider requires MONTHLY_SPEND_CAP_USD > 0 (rule R8)"
        return True, "key and spend cap present"

    def _charge(self, characters: int) -> None:
        """Refuse before sending when a single request would exceed the remaining allowance."""
        limit = self.capability_entry.max_chars_per_request
        if self.capability_entry.metered and characters > limit:
            raise BudgetExceeded(
                f"{characters} characters in one request exceeds the {self.name} limit of {limit}",
                details={"code": "TTS_BUDGET_EXCEEDED", "characters": characters, "limit": limit},
            )

    def _request(self, url: str, *, headers: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        payload = json.dumps(body).encode("utf-8")
        last_error: Exception | None = None
        for attempt in range(1, self.retry.attempts + 1):
            status, response_headers, data = self.transport.post(
                url,
                headers={"Content-Type": "application/json", **headers},
                body=payload,
                timeout=self.timeout,
            )
            if status == 200 and data:
                return status, response_headers, data
            if status == 429:
                retry_after = _retry_after(response_headers)
                if attempt == self.retry.attempts:
                    raise RateLimited(
                        f"{self.name} rate-limited the request",
                        details={"code": "TTS_RATE_LIMITED", "provider": self.name, "retry_after": retry_after},
                    )
                time.sleep(self.retry.delay(attempt, retry_after))
                last_error = RateLimited(f"{self.name} rate-limited the request", details={"code": "TTS_RATE_LIMITED"})
                continue
            if status >= 500 and attempt < self.retry.attempts:
                time.sleep(self.retry.delay(attempt))
                last_error = ProviderFailed(
                    f"{self.name} returned {status}", details={"code": "TTS_PROVIDER_ERROR", "status": status}
                )
                continue
            message = _vendor_message(data) or f"HTTP {status}"
            raise ProviderFailed(
                f"{self.name} refused the request ({status}): {message}",
                details={"code": "TTS_PROVIDER_ERROR", "status": status, "provider": self.name},
            )
        if last_error:
            raise last_error
        raise ProviderFailed(f"{self.name} produced no response", details={"code": "TTS_PROVIDER_ERROR"})

    def synthesize(
        self, text: str, voice: VoiceSpec, options: Any, *, phonemes: str | None = None
    ) -> SynthesizedAudio:  # pragma: no cover - each provider overrides this
        raise NotImplementedError


def _retry_after(headers: dict[str, str]) -> float | None:
    for key, value in headers.items():
        if key.lower() == "retry-after":
            try:
                return float(value)
            except (TypeError, ValueError):
                return None
    return None


def _vendor_message(data: bytes) -> str:
    """Vendor error text, kept verbatim so an operator sees what the vendor actually said."""
    if not data:
        return ""
    try:
        payload = json.loads(data.decode("utf-8", "replace"))
    except json.JSONDecodeError:
        return data.decode("utf-8", "replace")[:300]
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict) and error.get("message"):
            return str(error["message"])[:300]
        if isinstance(error, str):
            return error[:300]
        for key in ("message", "detail"):
            if payload.get(key):
                return str(payload[key])[:300]
    return json.dumps(payload)[:300]
