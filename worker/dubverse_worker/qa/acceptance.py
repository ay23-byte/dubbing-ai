"""Phase 11 acceptance runner.

    python -m dubverse_worker.qa.acceptance --run-id run-1 \
        --languages en-US,hi,hi-Latn,ja,es --durations 30

It writes, under `--out`:

    <run-id>/<case>.json      one file per executed case: stages, metrics, verdicts, audit
    <run-id>/matrix.json      the 5x5 matrix with every cell marked MEASURED / BLOCKED and why
    <run-id>/MANIFEST.json    fixture digests, threshold digest, environment, fixture construction

A cell that cannot be executed is written with its reason; the matrix is complete even when the
execution is not. That is the difference between "we did not run it" and "it passed".
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from . import fixtures
from .runner import evaluate, evaluate_duration, persist, run_case

REPO_ROOT = fixtures.REPO_ROOT
#: Phase 15 runs write their evidence next to the report, and judge it against the thresholds registered for
#: that phase. `--out`/`--thresholds` still point anywhere, so a Phase 11 set can be re-scored for comparison.
DEFAULT_OUT = REPO_ROOT / "docs" / "phase15" / "acceptance"
THRESHOLDS = REPO_ROOT / "docs" / "phase15" / "thresholds.json"

#: The matrix the phase is judged on, independent of what this environment can execute.
LANGUAGES = ("en-US", "hi", "hi-Latn", "ja", "es")
DURATIONS = (30, 120, 300, 900, 1800)

#: Why a cell is not executed here. These are facts about the environment, not preferences:
#: the two engines installed are local, CPU-only, and the session budget is finite.
BLOCKERS = {
    ("all", 900): (
        "compute budget: the only installed synthesiser runs at RTF 0.92 and the only recogniser at RTF "
        "0.23 on this CPU, so a 15-minute dub needs ~14-28 minutes of wall time per language per run; the "
        "phase's three-run protocol cannot fit that in this environment. Recorded as BLOCKED, not PASS."
    ),
    ("all", 1800): (
        "compute budget, as for 900 s: a 30-minute dub is ~28-56 minutes of CPU per language per run; plus "
        "no authorised 30-minute recording exists in this repository, so the fixture would be a repeated "
        "excerpt and the result would say more about tiling than about 30 minutes of speech."
    ),
    ("other", 300): (
        "compute budget: 5 minutes of non-English synthesis is ~4.6 minutes of CPU per language per run, "
        "and the English 300 s cell already exercises the long-timeline path."
    ),
}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _environment() -> dict:
    import numpy

    from .. import __version__ as worker_version

    return {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "numpy": numpy.__version__,
        "worker_version": worker_version,
        "asr_provider": os.environ.get("ASR_PROVIDER", ""),
        "tts_provider": os.environ.get("TTS_PROVIDER", ""),
        "tts_model": os.environ.get("TTS_KOKORO_MODEL", ""),
        "tts_voices": os.environ.get("TTS_KOKORO_VOICES", ""),
        "git_commit": _git_commit(),
        "git_dirty": _git_dirty(),
        "ffmpeg": _ffmpeg_version(),
        "ffprobe_present": shutil.which("ffprobe") is not None,
    }


def _git_commit() -> str:
    """The commit the evidence belongs to.

    Read from git rather than from an environment variable: the first three runs of this phase recorded an
    empty string because the caller had not exported one, and evidence that cannot name its commit is
    evidence a reviewer has to take on trust.
    """
    import subprocess

    try:
        result = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=30
        )
    except (OSError, subprocess.SubprocessError):
        return os.environ.get("GIT_COMMIT", "")
    return result.stdout.strip() if result.returncode == 0 else os.environ.get("GIT_COMMIT", "")


def _git_dirty() -> bool:
    """True when the tree had uncommitted changes, so a reviewer knows what the run really ran."""
    import subprocess

    try:
        result = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "status", "--porcelain", "--untracked-files=no"],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return bool(result.stdout.strip())


def _ffmpeg_version() -> str:
    import subprocess

    from ..render import bin as bin_module

    tools = bin_module.resolve()
    if not tools.available:
        return "unavailable"
    result = subprocess.run([tools.ffmpeg, "-version"], capture_output=True, text=True, timeout=60)
    return result.stdout.splitlines()[0] if result.stdout else "unknown"


def blocked_reason(language: str, duration: int) -> str | None:
    if (language, duration) in BLOCKERS:
        return BLOCKERS[(language, duration)]
    if (("other" if language != "en-US" else "en-US"), duration) in BLOCKERS:
        return BLOCKERS[(("other" if language != "en-US" else "en-US"), duration)]
    if duration in (900, 1800):
        return BLOCKERS[("all", duration)]
    return None


def run(
    *,
    run_id: str,
    languages: tuple[str, ...],
    durations: tuple[int, ...],
    out: Path,
    reuse_fixtures: Path | None = None,
    conditions: tuple[str, ...] = (),
    thresholds_path: Path | None = None,
) -> dict:
    started = time.time()
    run_dir = out / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    source_of_truth = Path(thresholds_path or THRESHOLDS)
    thresholds = json.loads(source_of_truth.read_text())

    manifest = {
        "run_id": run_id,
        "started_at": datetime.now(UTC).isoformat(),
        "thresholds": {
            "path": str(source_of_truth.relative_to(REPO_ROOT))
            if source_of_truth.is_relative_to(REPO_ROOT)
            else str(source_of_truth),
            "sha256": _sha256(source_of_truth),
        },
        "fixtures": fixtures.manifest(),
        "environment": _environment(),
        "matrix": {"languages": list(LANGUAGES), "durations": list(DURATIONS)},
        "executed_languages": list(languages),
        "executed_durations": list(durations),
        "reuse_fixtures": str(reuse_fixtures) if reuse_fixtures else None,
    }
    fixtures.write_json(run_dir / "MANIFEST.json", manifest)

    cases: dict[str, dict] = {}
    for language in languages:
        for duration in durations:
            reason = blocked_reason(language, duration)
            if reason:
                cases[f"{language}-{duration}s"] = {
                    "case_id": f"{language.replace('-', '').lower()}-{duration}s",
                    "language": language,
                    "duration_seconds": float(duration),
                    "status": "BLOCKED",
                    "reason": reason,
                }
                continue
            work_root = run_dir / "work"
            if reuse_fixtures:
                work_root = reuse_fixtures / run_id / "work"
            result = run_case(language=language, duration_seconds=float(duration), work_root=work_root)
            evaluate(result, thresholds)
            evaluate_duration(result, thresholds)
            persist(result, run_dir / f"{result.case_id}.json")
            cases[f"{language}-{duration}s"] = {
                "case_id": result.case_id,
                "metric_failures": result.metrics.get("metric_failures"),
                "reason": result.metrics.get("reason"),
                "language": language,
                "duration_seconds": float(duration),
                "status": _cell_status(result),
                "overall": result.metrics.get("overall"),
                "verdicts": {name: row["verdict"] for name, row in result.metrics.get("verdicts", {}).items()},
                "latency_seconds": result.metrics.get("operation", {}).get("latency_seconds"),
                "real_time_factor": result.metrics.get("operation", {}).get("real_time_factor"),
                "peak_rss_mb": result.audit.get("peak_rss_mb"),
            }

    for condition in conditions:
        result = run_case(
            language="en-US",
            duration_seconds=30.0,
            work_root=run_dir / "work",
            condition=condition,
        )
        evaluate(result, thresholds)
        evaluate_duration(result, thresholds)
        persist(result, run_dir / f"{result.case_id}.json")
        cases[f"en-US-condition-{condition}"] = {
            "case_id": result.case_id,
            "language": "en-US",
            "duration_seconds": 30.0,
            "condition": condition,
            "status": _cell_status(result),
            "overall": result.metrics.get("overall"),
            "verdicts": {name: row["verdict"] for name, row in result.metrics.get("verdicts", {}).items()},
            "latency_seconds": result.metrics.get("operation", {}).get("latency_seconds"),
            "real_time_factor": result.metrics.get("operation", {}).get("real_time_factor"),
            "peak_rss_mb": result.audit.get("peak_rss_mb"),
        }

    matrix = _matrix(cases)
    matrix["conditions"] = {
        name: cases[f"en-US-condition-{name}"] for name in conditions if f"en-US-condition-{name}" in cases
    }
    fixtures.write_json(run_dir / "matrix.json", matrix)
    summary = {
        "run_id": run_id,
        "seconds": round(time.time() - started, 1),
        "measured": matrix["counts"]["MEASURED"],
        "blocked": matrix["counts"]["BLOCKED"],
        "failed": matrix["counts"]["FAILED"],
        "cases": cases,
    }
    fixtures.write_json(run_dir / "SUMMARY.json", summary)
    return summary


def _cell_status(result) -> str:
    """A failure caused by a provider this deployment does not have is BLOCKED, not a quality FAIL.

    The distinction is the whole point of the phase: "the dub was bad" and "no translation provider is
    configured, so the pipeline could not translate at all" must not look the same in the matrix. The case
    file keeps every stage record either way, and the reason travels with the cell.
    """
    if result.status != "FAILED":
        # A stage can complete and the result still be unacceptable: a metric that misses its registered
        # threshold is a failure of the case, not a footnote. Without this, a run whose only problem was
        # 1.885 seconds of CPU per second of Japanese audio would report zero failures in the counts.
        if result.metrics.get("overall") == "FAIL":
            failing = [
                name
                for name, row in (result.metrics.get("verdicts") or {}).items()
                if row.get("verdict") == "FAIL"
            ]
            result.metrics["reason"] = "metric(s) missed the registered threshold: " + ", ".join(failing)
            result.metrics["metric_failures"] = failing
            return "FAILED"
        return result.status
    blocked = [
        name
        for name in ("asr", "translation", "synthesis")
        if (result.metrics.get(name) or {}).get("status") == "BLOCKED"
    ]
    if blocked:
        result.metrics["blocked_by"] = blocked
        result.metrics.setdefault(
            "reason",
            f"{', '.join(blocked)} could not run in this deployment, so the render describes a "
            "source-language dub in a target-language container; recorded as BLOCKED, not PASS",
        )
        return "BLOCKED"
    return result.status


def _matrix(cases: dict) -> dict:
    """The 5x5 grid, whether or not a cell was executed."""
    cells = []
    counts = {"MEASURED": 0, "BLOCKED": 0, "FAILED": 0, "PARTIAL": 0}
    for language in LANGUAGES:
        for duration in DURATIONS:
            key = f"{language}-{duration}s"
            case = cases.get(key)
            if case is None:
                counts["BLOCKED"] += 1
                cells.append(
                    {
                        "language": language,
                        "duration_seconds": duration,
                        "status": "NOT_RUN",
                        "reason": "not in the executed subset of this run; see the report for the plan",
                    }
                )
                continue
            status = case["status"]
            if status == "COMPLETE":
                counts["MEASURED"] += 1
            elif status == "FAILED":
                counts["FAILED"] += 1
            elif status == "PARTIAL":
                counts["PARTIAL"] += 1
            else:
                counts["BLOCKED"] += 1
            cells.append(
                {
                    "language": language,
                    "duration_seconds": duration,
                    "status": status,
                    "case_id": case.get("case_id"),
                    "metric_failures": case.get("metric_failures"),
                    "overall": case.get("overall"),
                    "verdicts": case.get("verdicts"),
                    "reason": case.get("reason"),
                }
            )
    return {
        "languages": list(LANGUAGES),
        "durations": list(DURATIONS),
        "cells": cells,
        "counts": counts,
        "note": (
            "MEASURED means every stage ran and no registered metric failed; PARTIAL means a stage or "
            "metric was BLOCKED and nothing failed (the reason is in the case file); FAILED means a stage "
            "failed or a metric missed its threshold (`metric_failures` names it). BLOCKED cells were not "
            "executed, and carry the reason they were not."
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 11 acceptance matrix")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--languages", default=",".join(LANGUAGES))
    parser.add_argument("--durations", default="30,120")
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--reuse-fixtures", default=None, help="reuse fixtures from a previous run directory")
    parser.add_argument(
        "--thresholds",
        default=str(THRESHOLDS),
        help="thresholds file to judge against (default: the Phase 15 registration)",
    )
    parser.add_argument(
        "--conditions",
        default="",
        help="comma-separated content conditions for en-US 30 s: single, noisy, multi_speaker, educational",
    )
    args = parser.parse_args(argv)

    languages = tuple(part.strip() for part in args.languages.split(",") if part.strip())
    durations = tuple(int(part.strip()) for part in args.durations.split(",") if part.strip())
    unknown = [language for language in languages if language not in fixtures.SOURCES]
    if unknown:
        print(f"unknown language(s): {', '.join(unknown)}", file=sys.stderr)
        return 2

    summary = run(
        run_id=args.run_id,
        languages=languages,
        durations=durations,
        out=Path(args.out),
        reuse_fixtures=Path(args.reuse_fixtures) if args.reuse_fixtures else None,
        conditions=tuple(part.strip() for part in args.conditions.split(",") if part.strip()),
        thresholds_path=Path(args.thresholds) if args.thresholds else None,
    )
    print(json.dumps({key: summary[key] for key in ("run_id", "seconds", "measured", "blocked", "failed")}))
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    raise SystemExit(main())
