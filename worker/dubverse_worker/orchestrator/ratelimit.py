"""Provider concurrency and rate limits.

Metered providers (ASR, MT, TTS) fail in an expensive way: they are slow, they bill per call, and most of
them rate-limit per key. Two limits therefore have to hold at once:

* **Concurrency** — never more than *n* calls in flight per provider, across the job's stages and across
  the worker's slots. Enforced with a semaphore.
* **Rate** — never more than *r* calls per second, sustained. Enforced with a token bucket that is refilled
  from the clock, not from a timer thread.

Both are measured: every wait is timed and reported, because "we hit the provider's limit" is a fact an
operator should be able to read out of a job's metrics rather than infer from a timeout.

A provider that is not configured is not limited — asking for a limit on an unknown provider raises, so a
typo cannot silently give a stage unlimited concurrency.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field


class ProviderNotConfigured(KeyError):
    """Raised when a limit is requested for a provider this deployment does not know about."""


@dataclass
class ProviderLimit:
    """Static limits for one provider."""

    concurrency: int = 1
    calls_per_second: float = 1.0
    burst: int = 1

    def __post_init__(self) -> None:
        if self.concurrency < 1:
            raise ValueError("concurrency must be at least 1")
        if self.calls_per_second <= 0:
            raise ValueError("calls_per_second must be positive")
        if self.burst < 1:
            raise ValueError("burst must be at least 1")

    def as_dict(self) -> dict:
        return {
            "concurrency": self.concurrency,
            "calls_per_second": self.calls_per_second,
            "burst": self.burst,
        }


@dataclass
class ProviderStats:
    calls: int = 0
    wait_seconds: float = 0.0
    limiter_wait_seconds: float = 0.0
    failures: int = 0

    def as_dict(self) -> dict:
        return {
            "calls": self.calls,
            "wait_seconds": round(self.wait_seconds, 3),
            "rate_limit_wait_seconds": round(self.limiter_wait_seconds, 3),
            "failures": self.failures,
        }


class _Bucket:
    """Token bucket refilled from a monotonic clock."""

    def __init__(self, rate: float, burst: int, clock=time.monotonic) -> None:
        self.rate = rate
        self.capacity = float(burst)
        self.tokens = float(burst)
        self.clock = clock
        self.updated = clock()

    def take(self) -> float:
        """Consume one token, returning the seconds spent waiting."""
        now = self.clock()
        self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
        self.updated = now
        if self.tokens >= 1.0:
            self.tokens -= 1.0
            return 0.0
        deficit = 1.0 - self.tokens
        wait = deficit / self.rate
        self.tokens = 0.0
        self.updated = now + wait
        return wait


class ProviderLimiter:
    """Concurrency + rate enforcement for a set of providers.

    Thread-safe: one worker process may run several job slots, and every slot shares these limits.
    """

    def __init__(self, limits: dict[str, ProviderLimit], *, sleep=time.sleep, clock=time.monotonic) -> None:
        self.limits = dict(limits)
        self._semaphores = {name: threading.BoundedSemaphore(limit.concurrency) for name, limit in self.limits.items()}
        self._buckets = {
            name: _Bucket(limit.calls_per_second, limit.burst, clock=clock) for name, limit in self.limits.items()
        }
        self._stats = {name: ProviderStats() for name in self.limits}
        self._lock = threading.Lock()
        self._sleep = sleep

    def known(self, provider: str) -> bool:
        return provider in self.limits

    def acquire(self, provider: str) -> _Slot:
        if provider not in self.limits:
            raise ProviderNotConfigured(provider)
        return _Slot(self, provider)

    def _wait_and_take(self, provider: str) -> None:
        waited = self._buckets[provider].take()
        if waited > 0:
            self._sleep(waited)
        with self._lock:
            self._stats[provider].limiter_wait_seconds += waited

    def _record(self, provider: str, *, wait_seconds: float) -> None:
        with self._lock:
            stats = self._stats[provider]
            stats.calls += 1
            stats.wait_seconds += wait_seconds

    def record_failure(self, provider: str) -> None:
        with self._lock:
            self._stats[provider].failures += 1

    def stats(self) -> dict[str, dict]:
        with self._lock:
            return {name: value.as_dict() for name, value in self._stats.items()}

    def as_dict(self) -> dict:
        return {"limits": {name: limit.as_dict() for name, limit in self.limits.items()}, "stats": self.stats()}


class _Slot:
    """Context manager returned by `ProviderLimiter.acquire`."""

    def __init__(self, limiter: ProviderLimiter, provider: str) -> None:
        self.limiter = limiter
        self.provider = provider
        self._started = 0.0
        self._acquired_at = 0.0

    def __enter__(self) -> _Slot:
        self._started = time.monotonic()
        self.limiter._semaphores[self.provider].acquire()
        self._acquired_at = time.monotonic()
        self.limiter._wait_and_take(self.provider)
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.limiter._semaphores[self.provider].release()
        self.limiter._record(self.provider, wait_seconds=time.monotonic() - self._started)
        if exc_type is not None:
            self.limiter.record_failure(self.provider)
        return False


#: Limits used when a deployment does not configure its own. Conservative on purpose: a worker that is too
#: slow is a support ticket; a worker that trips a provider's rate limit is an outage.
DEFAULT_LIMITS: dict[str, ProviderLimit] = {
    "asr": ProviderLimit(concurrency=1, calls_per_second=2.0, burst=2),
    "mt": ProviderLimit(concurrency=2, calls_per_second=4.0, burst=4),
    "tts": ProviderLimit(concurrency=2, calls_per_second=4.0, burst=4),
    "diarize": ProviderLimit(concurrency=1, calls_per_second=1.0, burst=1),
}


def limiter_from_config(raw: dict[str, dict] | None = None) -> ProviderLimiter:
    """Build a limiter from `{"asr": {"concurrency": 2, ...}}`, falling back to `DEFAULT_LIMITS`."""
    if not raw:
        return ProviderLimiter(dict(DEFAULT_LIMITS))
    limits = dict(DEFAULT_LIMITS)
    for name, values in raw.items():
        limits[name] = ProviderLimit(**values)
    return ProviderLimiter(limits)


@dataclass
class RateLimitWindow:
    """A measured window of provider calls, used by the reliability harness to prove the limit held."""

    provider: str
    calls: int = 0
    peak_concurrency: int = 0
    started_at: float = field(default_factory=time.monotonic)
    ended_at: float | None = None

    @property
    def seconds(self) -> float:
        return (self.ended_at or time.monotonic()) - self.started_at

    @property
    def calls_per_second(self) -> float:
        elapsed = self.seconds
        return self.calls / elapsed if elapsed > 0 else 0.0

    def as_dict(self) -> dict:
        return {
            "provider": self.provider,
            "calls": self.calls,
            "seconds": round(self.seconds, 3),
            "calls_per_second": round(self.calls_per_second, 3),
            "peak_concurrency": self.peak_concurrency,
        }


__all__ = [
    "DEFAULT_LIMITS",
    "ProviderLimit",
    "ProviderLimiter",
    "ProviderNotConfigured",
    "ProviderStats",
    "RateLimitWindow",
    "limiter_from_config",
]
