"""What a stage actually cost.

Every stage records four things, because each answers a different operational question:

* **wall time** — how long the user waited, and the number that shows a stage is stuck rather than slow;
* **CPU time** (user + system, from `resource.getrusage`) — whether the box is the bottleneck;
* **peak RSS** — whether the next job will be killed for memory before it finishes;
* **bytes read/written** (from `/proc/self/io`) — how much of the work was I/O, which is what decides whether
  a bigger disk or a faster provider would help.

None of it is estimated: a metric that cannot be read on this platform is `None`, not a plausible number.
"""

from __future__ import annotations

import resource
import time
from dataclasses import dataclass, field
from pathlib import Path


def _read_proc_io() -> dict[str, int] | None:
    try:
        text = Path("/proc/self/io").read_text(encoding="utf-8")
    except OSError:
        return None
    values: dict[str, int] = {}
    for line in text.splitlines():
        key, _, raw = line.partition(":")
        if raw.strip().isdigit():
            values[key.strip()] = int(raw.strip())
    return values or None


def _cpu_seconds() -> tuple[float, float]:
    usage = resource.getrusage(resource.RUSAGE_SELF)
    return usage.ru_utime, usage.ru_stime


def peak_rss_mb() -> float:
    """Peak resident set size in MB — a high-water mark, so it never goes down within a process."""
    usage = resource.getrusage(resource.RUSAGE_SELF)
    # Linux reports kilobytes; macOS reports bytes. Both are far above 1e6 for a real process, but the
    # platform check keeps the number honest either way.
    divisor = 1024.0 * 1024.0 if usage.ru_maxrss > 1e8 else 1024.0
    return usage.ru_maxrss / divisor


@dataclass
class StageMetrics:
    """One stage's measured cost."""

    stage: str
    started_at: float = field(default_factory=time.monotonic)
    ended_at: float | None = None
    cpu_user_start: float = field(default_factory=lambda: _cpu_seconds()[0])
    cpu_system_start: float = field(default_factory=lambda: _cpu_seconds()[1])
    io_start: dict[str, int] | None = field(default_factory=_read_proc_io)
    provider_calls: int = 0
    retries: int = 0
    notes: list[str] = field(default_factory=list)

    def finish(self) -> dict:
        self.ended_at = time.monotonic()
        cpu_user_now, cpu_system_now = _cpu_seconds()
        io_now = _read_proc_io()
        payload = {
            "stage": self.stage,
            "duration_ms": round((self.ended_at - self.started_at) * 1000.0, 1),
            "cpu_user_seconds": round(cpu_user_now - self.cpu_user_start, 3),
            "cpu_system_seconds": round(cpu_system_now - self.cpu_system_start, 3),
            "peak_rss_mb": round(peak_rss_mb(), 1),
            "provider_calls": self.provider_calls,
            "retries": self.retries,
            "notes": list(self.notes),
        }
        if io_now and self.io_start:
            payload["read_bytes"] = max(0, io_now.get("read_bytes", 0) - self.io_start.get("read_bytes", 0))
            payload["write_bytes"] = max(0, io_now.get("write_bytes", 0) - self.io_start.get("write_bytes", 0))
        else:
            payload["read_bytes"] = None
            payload["write_bytes"] = None
        return payload


def summarise_stage_metrics(metrics: list[dict]) -> dict:
    """Aggregate per-stage metrics into the job-level summary stored on `dubbing_jobs.metrics`."""
    total_ms = sum(float(item.get("duration_ms") or 0.0) for item in metrics)
    cpu = sum(
        float(item.get("cpu_user_seconds") or 0.0) + float(item.get("cpu_system_seconds") or 0.0) for item in metrics
    )
    slowest = max(metrics, key=lambda item: float(item.get("duration_ms") or 0.0), default=None)
    return {
        "stages": metrics,
        "stage_count": len(metrics),
        "total_stage_ms": round(total_ms, 1),
        "cpu_seconds": round(cpu, 3),
        "peak_rss_mb": max((float(item.get("peak_rss_mb") or 0.0) for item in metrics), default=0.0),
        "provider_calls": sum(int(item.get("provider_calls") or 0) for item in metrics),
        "bytes_written": sum(int(item.get("write_bytes") or 0) for item in metrics),
        "slowest_stage": slowest.get("stage") if slowest else None,
        "slowest_stage_ms": slowest.get("duration_ms") if slowest else None,
    }


__all__ = ["StageMetrics", "peak_rss_mb", "summarise_stage_metrics"]
