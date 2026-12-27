"""Retry timing: exponential backoff with jitter, and a ceiling that is a promise rather than a hope.

The rules encoded here are the ones an operator will be asked about after an outage:

* **Exponential, from a small base.** `base * 2 ** (attempt - 1)`, so the first retry is quick and later
  ones leave the provider alone: 1 s, 2 s, 4 s, 8 s by default.
* **Jitter, but not a lottery.** Full jitter (`random.uniform(0, delay)`) is the usual advice, but it makes
  the sleep unbounded below — a retry can fire immediately after the failure that caused it. Half jitter
  (`delay/2 … delay`) keeps the herd spread while guaranteeing a real wait.
* **A ceiling.** `cap` bounds the wait so a job with `max_attempts=10` does not sleep for 8 minutes.
* **Deterministic when asked.** Tests and the reliability harness pass `random=Random(seed)` so a measured
  schedule can be asserted exactly.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from random import Random

#: Default schedule: 1 s, 2 s, 4 s, 8 s, capped at 30 s.
DEFAULT_BASE_SECONDS = 1.0
DEFAULT_CAP_SECONDS = 30.0
DEFAULT_MAX_ATTEMPTS = 3


@dataclass(frozen=True)
class Backoff:
    """One deployment's retry policy."""

    base_seconds: float = DEFAULT_BASE_SECONDS
    cap_seconds: float = DEFAULT_CAP_SECONDS
    max_attempts: int = DEFAULT_MAX_ATTEMPTS
    jitter: float = 0.5

    def __post_init__(self) -> None:
        if self.base_seconds <= 0:
            raise ValueError("base_seconds must be positive")
        if self.cap_seconds < self.base_seconds:
            raise ValueError("cap_seconds must be at least base_seconds")
        if not 1 <= self.max_attempts <= 10:
            raise ValueError("max_attempts must be between 1 and 10")
        if not 0.0 <= self.jitter <= 1.0:
            raise ValueError("jitter must be between 0 and 1")

    def delay_seconds(self, attempt: int, *, random: Random | None = None) -> float:
        """How long to wait before retry number `attempt` (1-based: the wait after the first failure)."""
        if attempt < 1:
            raise ValueError("attempt is 1-based")
        raw = self.base_seconds * math.pow(2, attempt - 1)
        bounded = min(self.cap_seconds, raw)
        if self.jitter == 0.0:
            return round(bounded, 3)
        generator = random or Random()
        low = bounded * (1.0 - self.jitter)
        return round(generator.uniform(low, bounded), 3)

    def exhausted(self, attempts: int) -> bool:
        """Whether `attempts` failures mean the job belongs on the dead-letter shelf."""
        return attempts >= self.max_attempts

    def next_attempt_interval_sql(self) -> str:
        """The SQL fragment the queue uses, so the database and this module agree on the schedule."""
        return (
            "now() + make_interval(secs => least("
            f"{self.cap_seconds}, {self.base_seconds} * power(2, greatest(attempts - 1, 0)))"
            " * (0.5 + random() * 0.5))"
        )

    def as_dict(self) -> dict:
        return {
            "base_seconds": self.base_seconds,
            "cap_seconds": self.cap_seconds,
            "max_attempts": self.max_attempts,
            "jitter": self.jitter,
            "schedule_seconds": [self.delay_seconds(n, random=Random(0)) for n in range(1, self.max_attempts + 1)],
            "sql": self.next_attempt_interval_sql(),
        }


__all__ = ["DEFAULT_BASE_SECONDS", "DEFAULT_CAP_SECONDS", "DEFAULT_MAX_ATTEMPTS", "Backoff"]
