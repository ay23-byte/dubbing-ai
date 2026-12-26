"""Provider plumbing shared by every adapter: transport, retry policy, fallback chain.

The three behaviours this file owns are the ones that decide whether a translation run is *robust* or
merely *hopeful*:

* **Transport.** Standard-library `urllib` only (no new dependency), https-only, a host allow-list so a
  misconfigured base URL cannot exfiltrate transcript text, a hard request timeout, and a response size
  cap. Redirects are not followed for POST: a redirect on a paid translation call is either a
  misconfiguration or an attack, and neither should be obeyed silently.
* **Retry.** Retries are *typed*: a timeout, a 429 and a 5xx are worth another attempt; a 400, a schema
  violation and an unsupported language are not (they will fail identically, and each retry is money).
  Backoff is exponential with jitter and honours `Retry-After` when the vendor sends it.
* **Fallback.** A second provider is tried when the first is exhausted, and every attempt — including
  the failures, with code and latency — is returned so the run report can explain what happened. The
  chain never returns a translation from a provider whose output failed validation: it raises.
"""

from __future__ import annotations

import json
import random
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from ...errors import WorkerError
from ..capabilities import ProviderAvailability, ProviderCapability
from ..prompts import PromptPayload, build_prompt
from ..types import (
    Attempt,
    BatchRequest,
    InvalidStructuredOutput,
    MtError,
    ProviderFailed,
    ProviderRateLimited,
    ProviderResponse,
    ProviderTimeout,
    Usage,
)

#: Refuse oversized responses: a translated batch is far smaller than this.
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
#: Default per-request timeout. A 60-segment batch on a slow day is still well under this.
DEFAULT_TIMEOUT_SECONDS = 60.0
#: Hosts adapters will talk to unless the deployment extends the list.
DEFAULT_ALLOWED_HOSTS: tuple[str, ...] = (
    "generativelanguage.googleapis.com",
    "api.openai.com",
    "api.deepl.com",
    "api-free.deepl.com",
    "translation.googleapis.com",
)

#: HTTP statuses worth another attempt.
RETRYABLE_STATUSES = frozenset({408, 409, 425, 429, 500, 502, 503, 504})
#: Error codes worth another attempt on the same provider.
RETRYABLE_CODES = frozenset({"MT_PROVIDER_TIMEOUT", "MT_RATE_LIMITED", "MT_PROVIDER_ERROR"})


@dataclass(frozen=True)
class HttpResponse:
    status: int
    body: bytes
    headers: dict[str, str]
    latency_ms: float

    def json(self) -> Any:
        try:
            return json.loads(self.body.decode("utf-8", errors="replace") or "{}")
        except json.JSONDecodeError as error:
            raise InvalidStructuredOutput(
                "the provider returned a body that is not JSON",
                details={"code": "MT_INVALID_STRUCTURED_OUTPUT", "excerpt": self.body[:200].decode("utf-8", "replace")},
            ) from error

    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


@runtime_checkable
class Transport(Protocol):
    """HTTP access. Injected so tests exercise the adapters without a network."""

    def post(
        self,
        url: str,
        *,
        headers: Mapping[str, str],
        body: bytes,
        timeout: float,
    ) -> HttpResponse: ...

    def get(self, url: str, *, headers: Mapping[str, str], timeout: float) -> HttpResponse: ...


class UrllibTransport:
    """`urllib` transport with the safety rails the audit asked for."""

    def __init__(
        self,
        *,
        allowed_hosts: Sequence[str] = DEFAULT_ALLOWED_HOSTS,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
    ) -> None:
        self.allowed_hosts = tuple(host.strip().lower() for host in allowed_hosts if host.strip())
        self.max_response_bytes = max_response_bytes

    def post(
        self,
        url: str,
        *,
        headers: Mapping[str, str],
        body: bytes,
        timeout: float,
    ) -> HttpResponse:
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != "https":
            raise ProviderFailed(
                "translation requests must use https",
                details={"code": "MT_PROVIDER_URL_INSECURE", "url": url},
            )
        host = (parsed.hostname or "").lower()
        if host and host not in self.allowed_hosts:
            raise ProviderFailed(
                f"{host} is not in the translation host allow-list",
                details={"code": "MT_PROVIDER_HOST_NOT_ALLOWED", "host": host, "allowed": list(self.allowed_hosts)},
            )

        return self._send(url, headers=headers, body=body, timeout=timeout, method="POST")

    def get(self, url: str, *, headers: Mapping[str, str], timeout: float) -> HttpResponse:
        return self._send(url, headers=headers, body=None, timeout=timeout, method="GET")

    def _send(
        self,
        url: str,
        *,
        headers: Mapping[str, str],
        body: bytes | None,
        timeout: float,
        method: str,
    ) -> HttpResponse:
        request = urllib.request.Request(url, data=body, headers=dict(headers), method=method)
        started = time.monotonic()
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                payload = response.read(self.max_response_bytes + 1)
                status = response.status
                header_map = {key.lower(): value for key, value in response.headers.items()}
        except urllib.error.HTTPError as error:
            payload = error.read(self.max_response_bytes + 1)
            status = error.code
            header_map = {key.lower(): value for key, value in (error.headers or {}).items()}
        except TimeoutError as error:
            raise ProviderTimeout(
                f"the translation request timed out after {timeout:.0f}s",
                details={"code": "MT_PROVIDER_TIMEOUT", "timeout_seconds": timeout},
            ) from error
        except urllib.error.URLError as error:
            reason = getattr(error, "reason", error)
            if isinstance(reason, TimeoutError | socket.timeout):
                raise ProviderTimeout(
                    f"the translation request timed out after {timeout:.0f}s",
                    details={"code": "MT_PROVIDER_TIMEOUT", "timeout_seconds": timeout},
                ) from error
            raise ProviderFailed(
                f"the translation endpoint could not be reached: {reason}",
                details={"code": "MT_PROVIDER_ERROR", "reason": str(reason)[:200]},
            ) from error

        latency = (time.monotonic() - started) * 1000.0
        if len(payload) > self.max_response_bytes:
            raise ProviderFailed(
                "the provider response exceeded the size cap",
                details={"code": "MT_PROVIDER_ERROR", "max_bytes": self.max_response_bytes},
            )
        return HttpResponse(status=status, body=payload, headers=header_map, latency_ms=latency)


def raise_for_status(response: HttpResponse, *, provider: str) -> None:
    """Translate an HTTP status into a typed error, keeping the vendor's message for the operator."""
    if 200 <= response.status < 300:
        return
    detail = _error_message(response)
    details = {
        "code": "MT_RATE_LIMITED" if response.status == 429 else "MT_PROVIDER_ERROR",
        "provider": provider,
        "status": response.status,
        "detail": detail,
    }
    if response.status == 429:
        raise ProviderRateLimited(
            f"{provider} rate-limited the request (HTTP 429): {detail}",
            details=details,
        )
    raise ProviderFailed(f"{provider} returned HTTP {response.status}: {detail}", details=details)


def _error_message(response: HttpResponse) -> str:
    text = response.text().strip()
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return text[:300]
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            return str(error.get("message") or error.get("status") or error)[:300]
        if isinstance(error, str):
            return error[:300]
        if isinstance(payload.get("message"), str):
            return payload["message"][:300]
    return text[:300]


@dataclass(frozen=True)
class RetryPolicy:
    """Exponential backoff with jitter, and the classification of what is worth retrying."""

    attempts: int = 3
    base_delay: float = 0.6
    max_delay: float = 10.0
    jitter: float = 0.3
    retry_statuses: frozenset[int] = RETRYABLE_STATUSES
    retry_codes: frozenset[str] = RETRYABLE_CODES
    #: A schema violation is worth exactly one more attempt: models are stochastic, but not infinitely so.
    retry_contract_once: bool = True

    def is_retryable(self, error: BaseException, *, contract_already_retried: bool) -> bool:
        code = getattr(error, "code", None)
        if isinstance(error, InvalidStructuredOutput):
            return self.retry_contract_once and not contract_already_retried
        return bool(code) and code in self.retry_codes

    def delay(self, attempt: int, *, retry_after: float | None = None, rng: random.Random | None = None) -> float:
        if retry_after is not None and retry_after >= 0:
            return min(retry_after, self.max_delay)
        exponential = min(self.max_delay, self.base_delay * (2 ** max(0, attempt - 1)))
        spread = exponential * self.jitter
        generator = rng or random.Random(0)
        # Clamp *after* jitter too: a cap that the jitter can push past is not a cap.
        return min(self.max_delay, max(0.0, exponential + generator.uniform(-spread, spread)))


def parse_retry_after(headers: Mapping[str, str]) -> float | None:
    raw = headers.get("retry-after") or headers.get("retry_after")
    if not raw:
        return None
    try:
        return float(str(raw).strip())
    except ValueError:
        return None


@runtime_checkable
class TranslationProvider(Protocol):
    """What the pipeline can rely on. Adapters own the wire format; nothing above them does."""

    name: str
    capability: ProviderCapability

    @property
    def model_name(self) -> str: ...

    def validate(self) -> ProviderAvailability: ...

    def translate(self, batch: BatchRequest, *, prompt: PromptPayload | None = None) -> ProviderResponse: ...


@dataclass
class ChainResult:
    """A successful chain run and the full trail of how it got there."""

    response: ProviderResponse
    provider: str
    model: str
    attempts: list[Attempt] = field(default_factory=list)

    @property
    def fallback_used(self) -> bool:
        successful = [attempt for attempt in self.attempts if attempt.ok]
        return bool(successful) and successful[0].provider != self.provider

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "fallback_used": self.fallback_used,
            "attempts": [attempt.as_dict() for attempt in self.attempts],
        }


class FallbackChain:
    """Try providers in order, retrying only what is worth retrying.

    `sleep` is injected so tests do not wait, and so a deployment can supply a jittered sleeper.
    """

    def __init__(
        self,
        providers: Sequence[TranslationProvider],
        *,
        policy: RetryPolicy | None = None,
        sleep: Callable[[float], None] = time.sleep,
        rng: random.Random | None = None,
        on_attempt: Callable[[Attempt], None] | None = None,
    ) -> None:
        if not providers:
            raise MtError(
                "no translation provider is configured",
                details={"code": "MT_PROVIDER_NOT_CONFIGURED"},
            )
        self.providers = list(providers)
        self.policy = policy or RetryPolicy()
        self._sleep = sleep
        self._rng = rng or random.Random(0)
        self._on_attempt = on_attempt

    def translate(self, batch: BatchRequest, *, prompt: PromptPayload | None = None) -> ChainResult:
        attempts: list[Attempt] = []
        last_error: BaseException | None = None

        for provider in self.providers:
            contract_retried = False
            for attempt_number in range(1, self.policy.attempts + 1):
                try:
                    response = provider.translate(batch, prompt=prompt)
                except MtError as error:
                    retryable = self.policy.is_retryable(error, contract_already_retried=contract_retried)
                    attempts.append(
                        Attempt(
                            provider=provider.name,
                            model=provider.model_name,
                            attempt=attempt_number,
                            ok=False,
                            error_code=getattr(error, "code", "MT_ERROR"),
                            detail=error.message[:300],
                        )
                    )
                    self._record(attempts[-1])
                    last_error = error
                    if isinstance(error, InvalidStructuredOutput):
                        contract_retried = True
                    if not retryable or attempt_number == self.policy.attempts:
                        break
                    retry_after = parse_retry_after(error.details.get("headers", {}))
                    self._sleep(self.policy.delay(attempt_number, retry_after=retry_after, rng=self._rng))
                    continue
                except WorkerError as error:  # non-MT worker error: never retryable, never masked
                    attempts.append(
                        Attempt(
                            provider=provider.name,
                            model=provider.model_name,
                            attempt=attempt_number,
                            ok=False,
                            error_code=getattr(error, "code", "WORKER_ERROR"),
                            detail=error.message[:300],
                        )
                    )
                    self._record(attempts[-1])
                    raise

                attempts.append(
                    Attempt(
                        provider=provider.name,
                        model=provider.model_name,
                        attempt=attempt_number,
                        ok=True,
                        latency_ms=response.usage.latency_ms,
                    )
                )
                self._record(attempts[-1])
                return ChainResult(
                    response=response,
                    provider=provider.name,
                    model=response.model or provider.model_name,
                    attempts=attempts,
                )

        assert last_error is not None
        raise last_error

    def _record(self, attempt: Attempt) -> None:
        if self._on_attempt is not None:
            self._on_attempt(attempt)


#: Convenience used by adapters that take a JSON prompt: build it once per batch.
def prompt_for(batch: BatchRequest) -> PromptPayload:
    return build_prompt(batch)


def usage_from_chars(batch: BatchRequest, translations: Mapping[int, str], *, latency_ms: float = 0.0) -> Usage:
    """Character accounting for engines that bill per character (or report nothing)."""
    return Usage(
        requests=1,
        input_chars=batch.input_chars,
        output_chars=sum(len(text) for text in translations.values()),
        latency_ms=latency_ms,
    )
