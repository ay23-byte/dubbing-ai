"""Readiness evaluation (FND-004).

Liveness and readiness answer different questions and must not be conflated:

  * liveness  — "is this process able to run its event loop?" (always true if we respond);
  * readiness — "can it actually do work?" A worker that cannot reach the queue or has no provider
    must report **not ready** and must claim no jobs. That is how "no simulated processing" is
    enforced structurally rather than by discipline.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from .config import WorkerConfig


@dataclass(frozen=True)
class Check:
    name: str
    required: bool
    ok: bool
    detail: str

    def as_dict(self) -> dict:
        return {"ok": self.ok, "detail": self.detail, "required": self.required}


@dataclass(frozen=True)
class ReadinessReport:
    checks: tuple[Check, ...] = field(default_factory=tuple)

    @property
    def ready(self) -> bool:
        return all(check.ok for check in self.checks if check.required)

    @property
    def blocking_failures(self) -> list[Check]:
        return [check for check in self.checks if check.required and not check.ok]

    def as_dict(self) -> dict:
        return {
            "status": "ready" if self.ready else "not_ready",
            "checks": {check.name: check.as_dict() for check in self.checks},
        }


def _evaluate(name: str, required: bool, probe: Callable[[], str]) -> Check:
    try:
        return Check(name=name, required=required, ok=True, detail=probe())
    except Exception as error:
        return Check(name=name, required=required, ok=False, detail=str(error) or type(error).__name__)


def evaluate_readiness(
    config: WorkerConfig,
    *,
    database_probe: Callable[[], str],
    ffmpeg_probe: Callable[[], str],
) -> ReadinessReport:
    """Run the dependency probes. `database_probe` and `ffmpeg_probe` are injected so this stays
    testable without a database or the binaries; production passes the real ones."""

    def providers() -> str:
        missing = [stage for stage in ("asr", "mt", "tts") if not config.providers.get(stage)]
        if missing:
            raise RuntimeError(
                "no provider configured for: " + ", ".join(missing) + " — jobs cannot be processed"
            )
        configured = ", ".join(f"{stage}={config.providers[stage]}" for stage in ("asr", "mt", "tts"))
        return "all stages configured: " + configured

    def spend_cap() -> str:
        if config.spend_cap_usd <= 0:
            raise RuntimeError("MONTHLY_SPEND_CAP_USD is 0 — metered providers must stay disabled (rule R7)")
        return f"hard cap ${config.spend_cap_usd:.2f}/month"

    return ReadinessReport(
        checks=(
            _evaluate("database", True, database_probe),
            _evaluate("ffmpeg", True, ffmpeg_probe),
            _evaluate("providers", True, providers),
            _evaluate("spend_cap", True, spend_cap),
        )
    )
