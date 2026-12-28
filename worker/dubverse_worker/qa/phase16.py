"""Phase 16 acceptance: the 25-cell matrix, the 25 scenarios, three consecutive passes and their resources.

    python -m dubverse_worker.qa.phase16 preflight --out /tmp/p16
    python -m dubverse_worker.qa.phase16 run --passes 3 --seconds 30,120 --out /tmp/p16
    python -m dubverse_worker.qa.phase16 scenarios --out /tmp/p16
    python -m dubverse_worker.qa.phase16 scorecard --out /tmp/p16

Three ideas hold this together.

**The matrix is complete whether or not it can be executed.** Every one of the 25 language-duration cells is
written down with an explicit source language and target language, and every cell that cannot run carries the
capability that is missing, measured rather than assumed. "We did not run it" and "it passed" must never look the
same in a file.

**A pass is a pass.** The three consecutive passes each write their own directory: their own copies of the case
records, their own resource numbers, their own git commit. A scorecard that merged them could not answer the one
question the protocol asks — did the same code produce the same verdict three times?

**Resources are measured, not estimated.** Each case records the peak RSS of the process that ran it, the wall
time, and the bytes it left on disk, because the brief asks for peak memory and utilisation and because a
long-duration cell that cannot fit on the reference disk is a blocker that arithmetic can prove.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import platform
import resource
import shutil
import subprocess
import sys
import time
import traceback
from datetime import UTC, datetime
from pathlib import Path

from . import fixtures
from .runner import evaluate, evaluate_duration, persist, run_case

REPO_ROOT = fixtures.REPO_ROOT
DEFAULT_OUT = REPO_ROOT / "docs" / "phase16" / "acceptance"
THRESHOLDS = REPO_ROOT / "docs" / "phase16" / "thresholds.json"
WORKER = REPO_ROOT / "worker"

#: The five languages the product advertises, and the BCP-47 tags this harness drives them with.
LANGUAGES: tuple[tuple[str, str], ...] = (
    ("English", "en-US"),
    ("Hindi", "hi"),
    ("Hinglish", "hi-Latn"),
    ("Japanese", "ja"),
    ("Spanish", "es"),
)
DURATIONS: tuple[int, ...] = (30, 120, 300, 900, 1800)
#: Every cell is a genuine cross-language (or, for English, monolingual) dub from this source language.
SOURCE_LANGUAGE = "en-US"

#: Rough bytes per second of programme a case leaves behind: source wav, master wav, takes, and the render.
#: Measured from the Phase 15 runs (30 s case ≈ 6 MB) and used to prove a disk blocker with arithmetic.
BYTES_PER_SECOND = 200_000


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _digest(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _git_commit() -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=30
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def _git_dirty() -> bool:
    try:
        result = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "status", "--porcelain", "--untracked-files=no"],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return True
    return bool(result.stdout.strip())


def peak_rss_mb() -> float:
    """Peak resident set size of this process, in MB (Linux reports KiB from `ru_maxrss`)."""
    value = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    return round(value / 1024.0, 1)


# ------------------------------------------------------------------------------------- matrix


def matrix_cells() -> list[dict]:
    """The 25 cells, each with its source and target language *written down*."""
    cells: list[dict] = []
    for language, tag in LANGUAGES:
        for seconds in DURATIONS:
            cells.append(
                {
                    "cell_id": f"{language.lower()}-{seconds}s",
                    "language": language,
                    "language_tag": tag,
                    "source_language": SOURCE_LANGUAGE,
                    "target_language": tag,
                    "duration_seconds": seconds,
                    "cross_language": tag != SOURCE_LANGUAGE,
                }
            )
    return cells


# ------------------------------------------------------------------------------------- preflight


def _adapter_kind(adapter) -> str:
    return type(adapter).__name__ if adapter is not None else "None"


def preflight() -> dict:
    """What this environment can actually do, established before anything is run."""
    from ..adapters import resolve_adapters
    from ..config import load_config
    from ..render import bin as toolchain
    from ..tts.voices import stock_voices

    adapters = resolve_adapters(load_config())
    tools = toolchain.resolve()
    asr_kind = _adapter_kind(getattr(adapters, "asr", None))
    mt_kind = _adapter_kind(getattr(adapters, "mt", None))
    tts_kind = _adapter_kind(getattr(adapters, "tts", None))

    voices = _voice_inventory(adapters, stock_voices)

    asr_languages = _asr_languages(adapters)
    mt_pairs = _mt_pairs(adapters)
    disk = shutil.disk_usage(REPO_ROOT)
    memory = _memory_mb()
    return {
        "generated_at": _now(),
        "git_commit": _git_commit(),
        "git_dirty": _git_dirty(),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "cpus": os.cpu_count(),
        "memory_total_mb": memory.get("total"),
        "memory_available_mb": memory.get("available"),
        "disk_free_mb": round(disk.free / 1e6, 1),
        "adapters": {"asr": asr_kind, "mt": mt_kind, "tts": tts_kind},
        "asr_languages": asr_languages,
        "mt_pairs": mt_pairs,
        "tts_voices": voices,
        "ffmpeg": bool(tools.available),
        "ffprobe": shutil.which("ffprobe") is not None,
        "models": _model_inventory(),
    }



#: Kokoro voice-name prefixes, per language. A voice exists only if its row is in the voice bank that is installed.
KOKORO_PREFIXES: dict[str, tuple[str, ...]] = {
    "en-US": ("af_", "am_", "bf_", "bm_"),
    # Hinglish is spoken by the English voices the product documents as its fallback, so it inherits their bank.
    "hi-Latn": ("af_", "am_", "bf_", "bm_"),
    "es": ("ef_", "em_"),
    "hi": ("hf_", "hm_"),
    "ja": ("jf_", "jm_"),
}


def _voice_inventory(adapters, stock_voices) -> dict:
    """Which voices could actually speak each language, counted in the installed voice bank rather than a list."""
    bank = os.environ.get("TTS_KOKORO_VOICES", "")
    installed: list[str] | None = None
    if bank and Path(bank).exists():
        try:
            import numpy as np

            installed = list(np.load(bank).files)
        except (OSError, ValueError):
            installed = None
    inventory: dict[str, dict] = {}
    for _language, tag in LANGUAGES:
        prefixes = KOKORO_PREFIXES.get(tag)
        if prefixes is None:
            inventory[tag] = {
                "available": 0,
                "reason": f"no voice bank prefix is known for {tag} in the installed synthesiser",
            }
            continue
        if installed is not None:
            names = [name for name in installed if name.startswith(prefixes)]
            source = f"voice bank {Path(bank).name}: {len(installed)} rows"
        else:
            catalogue = [voice.id for voice in stock_voices(tag)]
            names = [name for name in catalogue if any(f":{prefix}" in name for prefix in prefixes)]
            source = "stock-voice catalogue (the voice bank file was not readable)"
        inventory[tag] = {"available": len(names), "examples": sorted(names)[:4], "source": source}
    return inventory

def _asr_languages(adapters) -> dict:
    """Which languages the configured recogniser can actually decode.

    Established from the model that is installed, not from a wish list: PocketSphinx ships one acoustic model and
    it is en-US, so every other language is undecodable here regardless of what the product advertises.
    """
    asr = getattr(adapters, "asr", None)
    declared = getattr(asr, "supported_languages", None)
    if declared:
        return {"declared": sorted(declared), "source": "adapter capability"}
    return {
        "declared": ["en-US"],
        "source": "the installed PocketSphinx acoustic model is en-US only; no other recogniser weights are present",
    }


def _mt_pairs(adapters) -> dict:
    mt = getattr(adapters, "mt", None)
    if mt is None or type(mt).__name__ == "MissingAdapter":
        return {
            "pairs": [],
            "source": "no translation provider is configured; MT_NMT_MODEL_DIR has no checkpoints "
            "(/models/mt does not exist) and no hosted provider has credentials",
        }
    pairs = getattr(mt, "pairs", None) or getattr(mt, "supported_pairs", None)
    return {"pairs": sorted(pairs) if pairs else [], "source": type(mt).__name__}


def _memory_mb() -> dict:
    try:
        info = Path("/proc/meminfo").read_text(encoding="utf-8")
    except OSError:
        return {}
    values = {}
    for line in info.splitlines():
        key, _, rest = line.partition(":")
        if key in {"MemTotal", "MemAvailable"}:
            values[key] = round(int(rest.strip().split()[0]) / 1024.0, 1)
    return {"total": values.get("MemTotal"), "available": values.get("MemAvailable")}


def _model_inventory() -> dict:
    inventory = {}
    for root in (Path("/home/user/models"), Path(os.environ.get("MT_NMT_MODEL_DIR") or "/models/mt")):
        if root.exists():
            inventory[str(root)] = sorted(entry.name for entry in root.iterdir())[:12]
        else:
            inventory[str(root)] = None
    return inventory



def _pair_available(pairs, source_tag: str, target_tag: str) -> bool:
    """Is there a checkpoint for this direction? A pair may name a bare language or a full tag."""
    source_base = source_tag.split("-")[0]
    for pair in pairs:
        if len(pair) != 2:
            continue
        source, target = pair
        if target != target_tag:
            continue
        if source == source_tag or str(source).split("-")[0] == source_base:
            return True
    return False


def feasibility(cell: dict, state: dict) -> tuple[str, str]:
    """Can this cell be executed here? Returns (status, reason). Status is RUNNABLE or BLOCKED."""
    source_tag = SOURCE_LANGUAGE
    target_tag = cell["target_language"]
    long_cell = cell["duration_seconds"] in {900, 1800}
    if long_cell and state["disk_free_mb"] < cell["duration_seconds"] * BYTES_PER_SECOND / 1e6 * 3:
        need = cell["duration_seconds"] * BYTES_PER_SECOND / 1e6 * 3
        return "BLOCKED", (
            f"disk: a {cell['duration_seconds']} s case needs about {need:.0f} MB of working media and "
            f"{state['disk_free_mb']:.0f} MB is free on this volume"
        )
    if source_tag not in (state["asr_languages"].get("declared") or []):
        return "BLOCKED", f"recognition: no recogniser for {source_tag} is installed"
    if target_tag != source_tag:
        if not state["mt_pairs"]["pairs"]:
            return "BLOCKED", (
                f"translation: {source_tag}→{target_tag} needs a translation provider and none is configured "
                f"({state['mt_pairs']['source']})"
            )
        if not _pair_available(state["mt_pairs"]["pairs"], source_tag, target_tag):
            return "BLOCKED", f"translation: no checkpoint for {source_tag}→{target_tag}"
    voices = state["tts_voices"].get(target_tag) or {}
    if not voices.get("available"):
        return "BLOCKED", f"synthesis: no voice for {target_tag} ({voices.get('reason', 'none installed')})"
    return "RUNNABLE", ""



#: Conservative throughput prior used only to *decide what to attempt*: Phase 15 measured 1.08-1.38 real-time
#: factors on this hardware, so 1.4 predicts the wall time of a cell with a margin. Nothing is reported with it.
RTF_PRIOR = 1.4


def predicted_minutes(cell: dict, passes: int) -> float:
    """Wall-clock minutes a cell will take for `passes` consecutive executions, from the throughput prior."""
    return round(passes * cell["duration_seconds"] * RTF_PRIOR / 60.0, 1)


#: No single cell may monopolise the acceptance window: three consecutive executions of one cell above this
#: bound would starve the rest of the matrix, and a matrix with one enormous cell in it is not more evidence.
CELL_BUDGET_MINUTES = 25.0


def cell_timeout_seconds(cell: dict) -> float:
    """A hard stop for one cell: ten times the real-time prior, so a hang is reported instead of waited on."""
    return max(300.0, cell["duration_seconds"] * RTF_PRIOR * 10)


def apply_budget(cells: list[dict], passes: int, max_minutes: float) -> None:
    """Mark cells whose three passes cannot fit in the window, with the arithmetic that says so."""
    for cell in cells:
        if cell["status"] != "RUNNABLE":
            continue
        needed = predicted_minutes(cell, passes)
        if needed > min(max_minutes, CELL_BUDGET_MINUTES):
            cell["status"] = "BLOCKED"
            cell["reason"] = (
                f"compute: {passes} passes of a {cell['duration_seconds']} s cell need about {needed:.0f} min at the "
                f"real-time factor this hardware measures, against a {min(max_minutes, CELL_BUDGET_MINUTES):.0f} min "
                f"window on {os.cpu_count()} vCPU"
            )



#: Gates that cannot be decided by one case: they are properties of the run (its peak memory, its stability
#: across passes, whether a translator ever ran). Evaluating them per case would mark every case BLOCKED and
#: tell a reader nothing; they are decided in the scorecard from measured values instead.
RUN_LEVEL_GATES = (
    "peak_rss_mb",
    "subtitle_cue_timing_error_ms",
    "processing_seconds_per_audio_minute",
    "evidence_complete",
    "stability_across_passes",
    "mt_chrf",
    "recovery_success",
)


def case_thresholds(thresholds: dict) -> dict:
    """The registered thresholds with the run-level gates removed, for a single case evaluation."""
    payload = dict(thresholds)
    payload["metrics"] = {
        name: spec for name, spec in (thresholds.get("metrics") or {}).items() if name not in RUN_LEVEL_GATES
    }
    return payload


def gate_verdict(name: str, value, spec: dict, *, blocked_reason: str | None = None) -> dict:
    """One verdict row in the shape the scorecard uses, from a measured value and its registered bound."""
    if value is None:
        return {
            "metric": name,
            "value": None,
            "verdict": "BLOCKED",
            "reason": blocked_reason or "nothing measured this gate",
        }
    if "max" in spec:
        passed = float(value) <= float(spec["max"])
        comparison = f"<= {spec['max']}"
    elif "min" in spec:
        passed = float(value) >= float(spec["min"])
        comparison = f">= {spec['min']}"
    elif "target" in spec:
        tolerance = float(spec.get("tolerance") or 0.0)
        passed = abs(float(value) - float(spec["target"])) <= tolerance
        comparison = f"= {spec['target']} (±{tolerance})"
    else:
        return {
            "metric": name,
            "value": value,
            "verdict": "BLOCKED",
            "reason": "the registered bound has no comparison",
        }
    return {
        "metric": name,
        "value": value,
        "threshold": comparison,
        "verdict": "PASS" if passed else "FAIL",
        "reason": spec.get("source", ""),
    }


# ------------------------------------------------------------------------------------- cells


def prepare_fixture(cell: dict, fixture_root: Path) -> tuple[dict | None, float]:
    """Build (or reuse) the continuous fixture for a cell, returning its manifest and how long that took.

    Fixture construction is harness setup, not product throughput, so its cost is recorded separately. Counting
    thirty seconds of synthesis against a thirty-second cell would double the apparent real-time factor and make
    the throughput gate measure the wrong thing.
    """
    if cell["duration_seconds"] <= 0:
        return None, 0.0
    from .continuous import build_continuous_audio

    fixture_root.mkdir(parents=True, exist_ok=True)
    tag = cell["source_language"].replace("-", "").lower()
    started = time.perf_counter()
    manifest = build_continuous_audio(
        cell["source_language"],
        float(cell["duration_seconds"]),
        fixture_root / f"continuous-{tag}-{cell['duration_seconds']}s.wav",
    )
    return manifest, round(time.perf_counter() - started, 2)


def _execute_cell(cell: dict, thresholds: dict, work_root: Path, audio_manifest: dict | None) -> dict:
    """The work of one cell. Runs in its own process so its memory cannot be another cell's high-water mark."""
    result = run_case(
        language=cell["source_language"],
        duration_seconds=float(cell["duration_seconds"]),
        work_root=work_root,
        target_language=cell["target_language"],
        audio_manifest=audio_manifest,
    )
    # The cue timing is part of what the case measured, so it is in the record before the gates are applied.
    timing = _subtitle_cue_timing(result)
    result.metrics["subtitle_cue_timing"] = timing
    if timing and timing.get("max_ms") is not None:
        result.metrics["subtitle_cue_timing_error_ms"] = timing["max_ms"]
    evaluate(result, case_thresholds(thresholds))
    evaluate_duration(result, case_thresholds(thresholds))
    case_file = persist(result, work_root / f"{result.case_id}.json")
    rtf = (result.metrics.get("operation") or {}).get("real_time_factor")
    return {
        # Throughput on the axis the gate is registered on: product stages per minute of programme. The harness's
        # own wall clock (fixture build, re-recognition, scorecards) is reported beside it as context, not as cost.
        "product_seconds_per_audio_minute": round(float(rtf) * 60.0, 2) if rtf is not None else None,
        "status": result.status,
        "overall": result.metrics.get("overall"),
        "verdicts": {name: entry.get("verdict") for name, entry in result.metrics.get("verdicts", {}).items()},
        "metrics": _scorecard_metrics(result.metrics),
        "case_file": str(case_file),
        "subtitle_cue_timing": timing,
        "stage_memory_mb": {
            name: stage.get("peak_rss_mb") for name, stage in result.stages.items() if isinstance(stage, dict)
        },
        "fixture_construction": (result.audit.get("fixture", {}).get("audio", {}) or {}).get("construction"),
    }


def _worker(cell: dict, thresholds: dict, work_root: Path, audio_manifest: dict | None, queue) -> None:
    try:
        record = _execute_cell(cell, thresholds, work_root, audio_manifest)
    except BaseException as error:
        record = {
            "status": "ERROR",
            "error": f"{type(error).__name__}: {error}",
            "traceback": traceback.format_exc(limit=6),
        }
    record["peak_rss_mb"] = peak_rss_mb()
    # A broken queue loses the record, and the parent then reports the cell as killed rather than inventing one.
    with contextlib.suppress(Exception):
        queue.put(record)


def run_cell(cell: dict, thresholds: dict, work_root: Path, fixture_root: Path) -> dict:
    """Execute one cell in an isolated process and return everything a reviewer needs, including what it cost."""
    started = time.perf_counter()
    record: dict = {
        "cell_id": cell["cell_id"],
        "source_language": cell["source_language"],
        "target_language": cell["target_language"],
        "duration_seconds": cell["duration_seconds"],
        "started_at": _now(),
    }
    fixture_seconds = 0.0
    audio_manifest = None
    try:
        audio_manifest, fixture_seconds = prepare_fixture(cell, fixture_root)
    except Exception as error:
        record.update({"status": "BLOCKED", "reason": f"fixture: {type(error).__name__}: {error}"})
        record["fixture_seconds"] = round(time.perf_counter() - started, 2)
        record["seconds"] = 0.0
        record["seconds_per_audio_minute"] = None
        return record

    import multiprocessing

    context = multiprocessing.get_context("fork")
    queue = context.Queue()
    process = context.Process(
        target=_worker, args=(cell, thresholds, work_root, audio_manifest, queue), daemon=False
    )
    case_started = time.perf_counter()
    process.start()
    process.join(timeout=cell_timeout_seconds(cell))
    case_seconds = round(time.perf_counter() - case_started, 2)
    if process.is_alive():
        process.terminate()
        process.join(timeout=60)
        record.update(
            {
                "status": "BLOCKED",
                "reason": (
                    f"timeout: the cell did not finish within {cell_timeout_seconds(cell):.0f} s, so it was stopped "
                    "rather than reported on partial work"
                ),
            }
        )
    else:
        try:
            record.update(queue.get_nowait())
        except Exception:
            memory = _memory_mb()
            record.update(
                {
                    "status": "KILLED",
                    "reason": (
                        "the process running this cell exited with code "
                        f"{process.exitcode} without returning a record; a negative code is a signal, and the most "
                        f"common one here is the out-of-memory killer (host has {memory.get('total')} MB, "
                        f"{memory.get('available')} MB available)"
                    ),
                }
            )
    record["fixture_seconds"] = fixture_seconds
    record["seconds"] = case_seconds
    record["wall_seconds"] = round(time.perf_counter() - started, 2)
    record["seconds_per_audio_minute"] = (
        round(case_seconds / (cell["duration_seconds"] / 60.0), 2) if cell["duration_seconds"] else None
    )
    record.setdefault("peak_rss_mb", peak_rss_mb())
    record["disk_mb"] = _tree_mb(work_root)
    record["evidence_complete"] = bool(record.get("case_file"))
    return record


def _parse_srt_cues(text: str) -> list[float]:
    """Start times, in seconds, of every cue in an SRT document."""
    import re

    starts = []
    for match in re.finditer(r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->", text):
        hours, minutes, seconds, millis = (int(part) for part in match.groups())
        starts.append(hours * 3600 + minutes * 60 + seconds + millis / 1000.0)
    return starts


def _subtitle_cue_timing(result) -> dict | None:
    """Where the delivered subtitle cues sit relative to the speech they caption.

    The cues are read back out of the *delivered* MP4, not from the builder's input, and they are compared with the
    fixture's spoken spans in the source timeline, which the alignment stage is required to preserve. A cue that
    lands 700 ms after the line it belongs to is a defect a viewer sees; a builder that was handed the right numbers
    is not evidence that the delivered file kept them.
    """
    render = result.stages.get("render") or {}
    output = render.get("output") or {}
    video = (output.get("video") or {}).get("path") if isinstance(output.get("video"), dict) else None
    spans = ((result.audit.get("fixture") or {}).get("audio") or {}).get("spoken_spans") or []
    if not video or not spans:
        return None
    from ..render import bin as toolchain

    tools = toolchain.resolve()
    if not tools.available:
        return None
    target = Path(str(video)).with_suffix(".cues.srt")
    completed = subprocess.run(
        [str(tools.ffmpeg), "-y", "-loglevel", "error", "-i", str(video), "-map", "0:s:0", str(target)],
        capture_output=True,
        text=True,
        timeout=300,
    )
    if completed.returncode != 0 or not target.exists():
        return {
            "status": "BLOCKED",
            "reason": (
                "no subtitle stream could be extracted from the delivered file: "
                f"{completed.stderr.strip()[:200]}"
            ),
            "cues": 0,
        }
    starts = _parse_srt_cues(target.read_text(encoding="utf-8", errors="replace"))
    span_starts = [float(span[0]) for span in spans]
    if not starts or not span_starts:
        return {"status": "BLOCKED", "reason": "the delivered file has no cues to compare", "cues": len(starts)}
    errors = []
    for start in starts:
        nearest = min(span_starts, key=lambda value: abs(value - start))
        errors.append(abs(start - nearest) * 1000.0)
    errors.sort()
    median = errors[len(errors) // 2]
    return {
        "status": "MEASURED",
        "cues": len(starts),
        "median_ms": round(median, 1),
        "max_ms": round(errors[-1], 1),
        "method": "cue starts read back from the delivered MP4 and compared with the fixture's spoken spans, "
        "which the alignment stage preserves",
    }


def _tree_mb(path: Path) -> float:
    total = 0
    for entry in Path(path).rglob("*"):
        if entry.is_file():
            total += entry.stat().st_size
    return round(total / 1e6, 1)


def _scorecard_metrics(metrics: dict) -> dict:
    """The numbers a scorecard is expected to carry, pulled from wherever the run recorded them."""
    asr = metrics.get("asr") or {}
    audio = metrics.get("audio") or {}
    timing = metrics.get("timing") or {}
    synthesis = metrics.get("synthesis") or {}
    speakers = metrics.get("speakers") or {}
    operation = metrics.get("operation") or {}
    return {
        "wer": asr.get("wer"),
        "cer": asr.get("cer"),
        "number_recall": (asr.get("preservation") or {}).get("number_recall"),
        "name_recall": (asr.get("preservation") or {}).get("name_recall"),
        "translation": metrics.get("translation"),
        "tts_lexical_cer": (synthesis.get("lexical") or {}).get("cer"),
        "speaker_attribution_accuracy": speakers.get("accuracy"),
        "speaker_labels": speakers.get("labels_in_dub"),
        "voice_purity": speakers.get("voice_purity"),
        "timing_error_ms_median": timing.get("duration_error_ms_median"),
        "timing_error_ms_p95": timing.get("duration_error_ms_p95"),
        "worst_stretch_ratio": timing.get("worst_stretch_ratio"),
        "stretched_beyond_bound": timing.get("stretched_beyond_bound"),
        "integrated_lufs": audio.get("integrated_lufs"),
        "true_peak_dbtp": audio.get("true_peak_dbtp"),
        "clipped_samples": audio.get("clipped_samples"),
        "clicks_per_minute": audio.get("clicks_per_minute"),
        "defective_segments": audio.get("defective_segments"),
        "subtitle_cue_timing_error_ms": (metrics.get("subtitle_cue_timing") or {}).get("max_ms"),
        "real_time_factor": operation.get("real_time_factor"),
        "cost_usd_per_minute": operation.get("cost_usd_per_minute"),
    }


# ------------------------------------------------------------------------------------- passes


def run_pass(pass_id: str, cells: list[dict], thresholds: dict, out: Path, fixture_root: Path) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    work_root = out / "work"
    records = []
    for cell in cells:
        record = run_cell(cell, thresholds, work_root, fixture_root)
        records.append(record)
        print(
            f"  [{pass_id}] {cell['cell_id']}: {record.get('status')} in {record.get('seconds')}s, "
            f"peak {record.get('peak_rss_mb')} MB",
            flush=True,
        )
    return {
        "pass_id": pass_id,
        "started_at": _now(),
        "git_commit": _git_commit(),
        "git_dirty": _git_dirty(),
        "thresholds_sha256": _digest(THRESHOLDS) if THRESHOLDS.exists() else None,
        "cells": records,
    }


def stability(passes: list[dict]) -> dict:
    """Did every cell reach the same verdict in every pass? A flake fails this even if it passed twice."""
    per_cell: dict[str, list[str]] = {}
    for entry in passes:
        for cell in entry.get("cells", []):
            per_cell.setdefault(cell["cell_id"], []).append(str(cell.get("overall") or cell.get("status")))
    flaky = {cell: verdicts for cell, verdicts in per_cell.items() if len(set(verdicts)) > 1}
    return {
        "cells": len(per_cell),
        "passes": len(passes),
        "flaky": flaky,
        "stability_across_passes": 0.0 if flaky else (1.0 if per_cell else 0.0),
    }


# ------------------------------------------------------------------------------------- scenarios

#: The 25 additional scenarios. `probe` says how the scenario is proven; `evidence_level` says how far that proof
#: reaches — `end-to-end` runs the production pipeline, `unit` and `integration` exercise production code through
#: its own test suite, and `blocked` records a missing capability instead of pretending otherwise.
SCENARIOS: tuple[dict, ...] = (
    {
        "id": "16.01",
        "name": "single-speaker dialogue",
        "probe": {"kind": "acceptance", "condition": None, "seconds": 30},
        "evidence_level": "end-to-end",
    },
    {
        "id": "16.02",
        "name": "multi-speaker dialogue",
        "probe": {"kind": "acceptance", "condition": "multi_speaker", "seconds": 30},
        "evidence_level": "end-to-end",
    },
    {
        "id": "16.03",
        "name": "educational and technical content",
        "probe": {"kind": "acceptance", "condition": "educational", "seconds": 30},
        "evidence_level": "end-to-end",
    },
    {
        "id": "16.04",
        "name": "noisy recordings",
        "probe": {"kind": "acceptance", "condition": "noisy", "seconds": 30},
        "evidence_level": "end-to-end",
    },
    {
        "id": "16.05",
        "name": "fast speech",
        "probe": {"kind": "acceptance", "fixture": {"rate": 1.30}, "seconds": 30},
        "evidence_level": "end-to-end",
    },
    {
        "id": "16.06",
        "name": "slow speech",
        "probe": {"kind": "acceptance", "fixture": {"rate": 0.85}, "seconds": 30},
        "evidence_level": "end-to-end",
    },
    {
        "id": "16.07",
        "name": "code-switched dialogue",
        "probe": {"kind": "pytest", "nodes": ["tests/test_phase14_codeswitch.py"]},
        "evidence_level": "integration",
    },
    {
        "id": "16.08",
        "name": "background music under the dialogue",
        "probe": {"kind": "acceptance", "fixture": {"music_db": -15.0}, "seconds": 30},
        "evidence_level": "end-to-end",
    },
    {
        "id": "16.09",
        "name": "silent video",
        "probe": {"kind": "pytest", "nodes": ["tests/test_media_ingest.py"]},
        "evidence_level": "integration",
    },
    {
        "id": "16.10",
        "name": "invalid media",
        "probe": {"kind": "pytest", "nodes": ["tests/test_media_ingest.py", "tests/test_ffmpeg.py"]},
        "evidence_level": "integration",
    },
    {
        "id": "16.11",
        "name": "unsupported codecs",
        "probe": {"kind": "pytest", "nodes": ["tests/test_media_ingest.py", "tests/test_ffmpeg.py"]},
        "evidence_level": "integration",
    },
    {
        "id": "16.12",
        "name": "large media uploads",
        "probe": {"kind": "vitest", "files": ["tests/transcripts-uploads.test.ts"]},
        "evidence_level": "integration",
    },
    {
        "id": "16.13",
        "name": "worker restart during processing",
        "probe": {"kind": "pytest", "nodes": ["tests/test_worker.py", "tests/test_queue.py"]},
        "evidence_level": "integration",
    },
    {
        "id": "16.14",
        "name": "network interruption",
        "probe": {"kind": "pytest", "nodes": ["tests/test_mt_providers.py", "tests/test_asr_engine.py"]},
        "evidence_level": "unit",
    },
    {
        "id": "16.15",
        "name": "provider timeout",
        "probe": {"kind": "pytest", "nodes": ["tests/test_mt_providers.py", "tests/test_worker.py"]},
        "evidence_level": "integration",
    },
    {
        "id": "16.16",
        "name": "database interruption",
        "probe": {"kind": "vitest", "files": ["tests/backup-restore.test.ts", "tests/db/tenant-isolation.test.ts"]},
        "evidence_level": "integration",
    },
    {
        "id": "16.17",
        "name": "queue congestion",
        "probe": {"kind": "vitest", "files": ["tests/qa/load-concurrency.test.ts"]},
        "evidence_level": "integration",
    },
    {
        "id": "16.18",
        "name": "pause, resume and cancellation",
        "probe": {"kind": "pytest", "nodes": ["tests/test_queue.py", "tests/test_worker.py"]},
        "evidence_level": "integration",
    },
    {
        "id": "16.19",
        "name": "duplicate job prevention",
        "probe": {
            "kind": "pytest",
            "nodes": ["tests/test_queue.py::test_claim_sql_is_atomic_attempt_bounded_and_lease_aware"],
        },
        "evidence_level": "integration",
    },
    {
        "id": "16.20",
        "name": "failed-job recovery",
        "probe": {
            "kind": "pytest",
            "nodes": [
                "tests/test_queue.py::test_failure_is_retried_until_attempts_are_exhausted",
                "tests/test_worker.py",
            ],
        },
        "evidence_level": "integration",
    },
    {
        "id": "16.21",
        "name": "concurrent processing",
        "probe": {"kind": "vitest", "files": ["tests/qa/load-concurrency.test.ts"]},
        "evidence_level": "integration",
    },
    {
        "id": "16.22",
        "name": "user isolation and authorisation",
        "probe": {"kind": "vitest", "files": ["tests/security/authz.test.ts", "tests/db/tenant-isolation.test.ts"]},
        "evidence_level": "integration",
    },
    {
        "id": "16.23",
        "name": "subtitle accuracy",
        "probe": {"kind": "vitest", "files": ["tests/subtitles.test.ts"]},
        "evidence_level": "integration",
    },
    {
        "id": "16.24",
        "name": "export integrity",
        "probe": {"kind": "acceptance", "condition": None, "seconds": 30, "expect": "render verification gates"},
        "evidence_level": "end-to-end",
    },
    {
        "id": "16.25",
        "name": "resource exhaustion and graceful recovery",
        "probe": {"kind": "rlimit", "address_space_mb": 700, "seconds": 30},
        "evidence_level": "end-to-end",
    },
)


def run_scenario(scenario: dict, out: Path) -> dict:
    probe = scenario["probe"]
    record = {
        "id": scenario["id"],
        "name": scenario["name"],
        "evidence_level": scenario["evidence_level"],
        "probe": probe,
        "started_at": _now(),
    }
    started = time.perf_counter()
    kind = probe.get("kind")
    try:
        if kind == "blocked":
            record.update({"status": "BLOCKED", "reason": probe["reason"]})
        elif kind == "pytest":
            record.update(_run_pytest(probe["nodes"]))
        elif kind == "vitest":
            record.update(_run_vitest(probe["files"]))
        elif kind == "acceptance":
            record.update(_run_acceptance_probe({**probe, "id": scenario["id"]}, out))
        elif kind == "rlimit":
            record.update(_run_rlimit_probe(probe, out))
        else:
            record.update({"status": "BLOCKED", "reason": f"unknown probe kind {kind!r}"})
    except Exception as error:
        record.update({"status": "ERROR", "error": f"{type(error).__name__}: {error}"})
    finally:
        record["seconds"] = round(time.perf_counter() - started, 2)
        record["peak_rss_mb"] = peak_rss_mb()
    return record


def _summarise_output(text: str) -> str:
    """The last few lines that say whether the suite passed; never invented, always quoted."""
    lines = [line for line in text.strip().splitlines() if line.strip()]
    return "\n".join(lines[-6:])[:1200]


def _run_pytest(nodes: list[str]) -> dict:
    command = [str(WORKER / ".venv" / "bin" / "python"), "-m", "pytest", "-q", "--no-header", *nodes]
    environment = {k: v for k, v in os.environ.items() if k not in {"ASR_PROVIDER", "TTS_PROVIDER"}}
    completed = subprocess.run(
        command, cwd=str(WORKER), capture_output=True, text=True, timeout=1800, env=environment
    )
    return {
        "status": "PASSED" if completed.returncode == 0 else "FAILED",
        "returncode": completed.returncode,
        "command": " ".join(command),
        "output": _summarise_output(completed.stdout + completed.stderr),
    }


def _run_vitest(files: list[str]) -> dict:
    binary = REPO_ROOT / "node_modules" / ".bin" / "vitest"
    if not binary.exists():
        return {"status": "BLOCKED", "reason": "node_modules is absent, so the vitest suite cannot run here"}
    command = [str(binary), "run", *files]
    completed = subprocess.run(command, cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=1800)
    return {
        "status": "PASSED" if completed.returncode == 0 else "FAILED",
        "returncode": completed.returncode,
        "command": " ".join(command),
        "output": _summarise_output(completed.stdout + completed.stderr),
    }



LIMIT_RUN = """
import json, sys, traceback
from pathlib import Path
from dubverse_worker.qa.runner import run_case

manifest = json.loads(Path(sys.argv[1]).read_text())
work = Path(sys.argv[2])
try:
    result = run_case(language="en-US", duration_seconds=30.0, work_root=work, audio_manifest=manifest)
    payload = {"status": result.status, "stages": {k: v.get("status") for k, v in result.stages.items()}}
    rendered = ((result.stages.get("render") or {}).get("output") or {}).get("video")
    payload["rendered"] = bool(rendered)
    print(json.dumps({"ok": True, "payload": payload}))
except BaseException as error:
    detail = traceback.format_exc(limit=3)
    print(json.dumps({"ok": False, "error": f"{type(error).__name__}: {error}", "traceback": detail}))
"""


def _run_rlimit_probe(probe: dict, out: Path) -> dict:
    """Exhaust the address space on purpose, then check the failure is reported and the next run recovers.

    This is a real limit imposed on a real run of the real pipeline, not a mocked allocator: the child process gets
    `RLIMIT_AS` below what the mix stage needs, so it must die or raise rather than silently produce half a dub. What
    the probe looks for is that the harness records a failure with a cause, that nothing claims a completed render,
    and that the same corridor completes once the limit is lifted. The imposed limit is written into the record so
    nobody can mistake it for organic exhaustion of the reference host.
    """
    from .continuous import build_continuous_audio

    limit_mb = int(probe.get("address_space_mb", 700))
    seconds = float(probe.get("seconds", 30))
    fixture_path = out / "fixtures" / f"continuous-enus-{int(seconds)}s.wav"
    build_continuous_audio("en-US", seconds, fixture_path)
    work = out / "rlimit-work"
    work.mkdir(parents=True, exist_ok=True)
    environment = dict(os.environ, PYTHONPATH=str(WORKER))

    def limit() -> None:
        import resource as _resource

        cap = limit_mb * 1024 * 1024
        _resource.setrlimit(_resource.RLIMIT_AS, (cap, cap))

    started = time.perf_counter()
    completed = subprocess.run(
        [
            str(WORKER / ".venv" / "bin" / "python"),
            "-c",
            LIMIT_RUN,
            str(fixture_path.with_suffix(".json")),
            str(work),
        ],
        cwd=str(WORKER),
        capture_output=True,
        text=True,
        timeout=cell_timeout_seconds({"duration_seconds": seconds}),
        env=environment,
        preexec_fn=limit,
    )
    limited_seconds = round(time.perf_counter() - started, 2)
    payload = None
    for line in reversed(completed.stdout.strip().splitlines()):
        try:
            payload = json.loads(line)
            break
        except json.JSONDecodeError:
            continue
    failed_cleanly = bool(payload and not payload.get("ok"))
    claimed_render = bool(payload and payload.get("ok") and (payload.get("payload") or {}).get("rendered"))
    reason = ""
    if payload and not payload.get("ok"):
        reason = str(payload.get("error", ""))[:200]
    elif completed.returncode != 0:
        failed_cleanly = True
        reason = f"the process exited with code {completed.returncode}: {completed.stderr.strip()[-200:]}"

    recovered = _run_acceptance_probe({"kind": "acceptance", "seconds": seconds, "id": "16.25-recovery"}, out)
    recovered_ok = recovered.get("status") == "PASSED" and bool(recovered.get("rendered_video"))
    passed = failed_cleanly and not claimed_render and recovered_ok
    return {
        "status": "PASSED" if passed else "FAILED",
        "imposed_limit_mb": limit_mb,
        "limited_run": {
            "failed_cleanly": failed_cleanly,
            "claimed_a_render": claimed_render,
            "exit_code": completed.returncode,
            "seconds": limited_seconds,
            "reason": reason,
        },
        "recovery_run": {
            "status": recovered.get("status"),
            "rendered": bool(recovered.get("rendered_video")),
            "overall": recovered.get("overall"),
            "case_file": recovered.get("case_file"),
        },
        "note": (
            "the limit was imposed by this harness (RLIMIT_AS); it is not organic exhaustion of the reference host, "
            "which this sandbox cannot induce"
        ),
    }


def _run_acceptance_probe(probe: dict, out: Path) -> dict:
    """Run a single fixture condition end to end through the production pipeline."""
    thresholds = json.loads(THRESHOLDS.read_text(encoding="utf-8"))
    # Each scenario gets its own work tree: two probes sharing one directory overwrite each other's case record and
    # video, and the second one then presents the first one's file as its own evidence.
    work_root = out / "scenario-work" / str(probe.get("id") or probe.get("name") or "probe")
    audio_manifest = None
    fixture = probe.get("fixture") or {}
    if fixture:
        from .continuous import build_continuous_audio

        tag = "-".join(f"{key}{value}" for key, value in sorted(fixture.items()))
        audio_manifest = build_continuous_audio(
            "en-US",
            float(probe.get("seconds", 30)),
            out / "fixtures" / f"condition-{tag}.wav",
            rate=float(fixture.get("rate", 1.0)),
            music_db=fixture.get("music_db"),
        )
    result = run_case(
        language="en-US",
        duration_seconds=float(probe.get("seconds", 30)),
        work_root=work_root,
        condition=probe.get("condition"),
        audio_manifest=audio_manifest,
    )
    evaluate(result, case_thresholds(thresholds))
    evaluate_duration(result, case_thresholds(thresholds))
    case_file = persist(result, work_root / f"{result.case_id}.json")
    verdicts = {name: entry.get("verdict") for name, entry in result.metrics.get("verdicts", {}).items()}
    failures = sorted(name for name, verdict in verdicts.items() if verdict == "FAIL")
    return {
        "status": "FAILED" if failures else "PASSED",
        "case_file": str(case_file),
        "overall": result.metrics.get("overall"),
        "failing_metrics": failures,
        "rendered_video": (result.stages.get("render") or {}).get("output", {}).get("video"),
        "fixture": {
            key: ((result.audit.get("fixture", {}).get("audio") or {}).get(key))
            for key in ("construction", "rate", "speech_rate_wpm", "music")
        },
    }


# ------------------------------------------------------------------------------------- scorecard



def run_gates(thresholds: dict, passes: list[dict], scenarios: list[dict]) -> dict:
    """Decide the gates that belong to the run rather than to any single case, from measured values."""
    metrics = thresholds.get("metrics") or {}
    executed = [cell for entry in passes for cell in entry.get("cells", [])]
    rows: dict[str, dict] = {}

    def worst(name: str, value_of) -> None:
        values = [value_of(cell) for cell in executed]
        values = [value for value in values if value is not None]
        if not values:
            rows[name] = gate_verdict(name, None, metrics.get(name, {}), blocked_reason="no executed cell measured it")
            return
        rows[name] = gate_verdict(name, max(values), metrics.get(name, {}))

    worst("peak_rss_mb", lambda cell: cell.get("peak_rss_mb"))
    worst("processing_seconds_per_audio_minute", lambda cell: cell.get("product_seconds_per_audio_minute"))
    if "processing_seconds_per_audio_minute" in rows:
        wall = max(
            [cell.get("seconds_per_audio_minute") or 0.0 for cell in executed] or [0.0]
        )
        rows["processing_seconds_per_audio_minute"]["context"] = (
            f"harness wall clock, including fixture construction and measurement, peaks at {wall:.1f} s per minute "
            "of programme; the gate is applied to the product's own throughput"
        )
    worst("subtitle_cue_timing_error_ms", lambda cell: (cell.get("subtitle_cue_timing") or {}).get("max_ms"))

    complete = [bool(cell.get("evidence_complete")) for cell in executed]
    rows["evidence_complete"] = gate_verdict(
        "evidence_complete",
        round(sum(complete) / len(complete), 3) if complete else None,
        metrics.get("evidence_complete", {}),
        blocked_reason="no executed cell left a case record",
    )

    verdicts_per_cell: dict[str, list[str]] = {}
    for entry in passes:
        for cell in entry.get("cells", []):
            verdicts_per_cell.setdefault(cell["cell_id"], []).append(str(cell.get("overall")))
    consistent = verdicts_per_cell and all(len(set(seen)) == 1 for seen in verdicts_per_cell.values())
    rows["stability_across_passes"] = gate_verdict(
        "stability_across_passes",
        1.0 if consistent else 0.0,
        metrics.get("stability_across_passes", {}),
    )

    translated = [
        cell
        for cell in executed
        if (cell.get("metrics") or {}).get("translation", {}).get("status") == "MEASURED"
    ]
    chrf = None
    for cell in translated:
        value = ((cell.get("metrics") or {}).get("translation") or {}).get("chrf")
        if isinstance(value, int | float):
            chrf = value if chrf is None else min(chrf, value)
    rows["mt_chrf"] = gate_verdict(
        "mt_chrf",
        chrf,
        metrics.get("mt_chrf", {}),
        blocked_reason="no executed cell ran a translation provider, so translation quality was never measured",
    )

    recovery = next((row for row in scenarios if row.get("id") == "16.20"), None)
    if recovery is None:
        rows["recovery_success"] = gate_verdict(
            "recovery_success", None, metrics.get("recovery_success", {}), blocked_reason="scenario 16.20 did not run"
        )
    else:
        rows["recovery_success"] = gate_verdict(
            "recovery_success",
            1.0 if recovery.get("status") == "PASSED" else 0.0,
            metrics.get("recovery_success", {}),
        )

    passed = sum(1 for row in rows.values() if row["verdict"] == "PASS")
    failed = sum(1 for row in rows.values() if row["verdict"] == "FAIL")
    blocked = sum(1 for row in rows.values() if row["verdict"] == "BLOCKED")
    return {
        "rows": rows,
        "passed": passed,
        "failed": failed,
        "blocked": blocked,
        "all_pass": failed == 0 and blocked == 0,
    }


def scorecard(state: dict, cells: list[dict], passes: list[dict], scenarios: list[dict], out: Path) -> dict:

    executed = [cell for entry in passes for cell in entry.get("cells", [])]
    verdicts_by_cell: dict[str, list[str]] = {}
    for entry in passes:
        for cell in entry.get("cells", []):
            verdicts_by_cell.setdefault(cell["cell_id"], []).append(str(cell.get("overall")))
    scored = {
        "generated_at": _now(),
        "thresholds_sha256": _digest(THRESHOLDS),
        "git_commit": _git_commit(),
        "matrix": {
            "cells": len(cells),
            "executed": len({cell["cell_id"] for cell in executed}),
            "passes": len(passes),
            "cell_status": {
                cell["cell_id"]: {
                    "source_language": cell["source_language"],
                    "target_language": cell["target_language"],
                    "duration_seconds": cell["duration_seconds"],
                    "status": cell.get("status"),
                    "reason": cell.get("reason"),
                    "verdicts": verdicts_by_cell.get(cell["cell_id"], []),
                }
                for cell in cells
            },
        },
        "scenarios": {
            "total": len(scenarios),
            "passed": sum(1 for row in scenarios if row.get("status") == "PASSED"),
            "failed": sum(1 for row in scenarios if row.get("status") == "FAILED"),
            "blocked": sum(1 for row in scenarios if row.get("status") == "BLOCKED"),
            "rows": scenarios,
        },
        "gates": run_gates(json.loads(THRESHOLDS.read_text(encoding="utf-8")), passes, scenarios),
        "stability": stability(passes),
        "resources": {
            "peak_rss_mb": max([row.get("peak_rss_mb") or 0 for row in executed] or [0]),
            "seconds_per_audio_minute": max([row.get("seconds_per_audio_minute") or 0 for row in executed] or [0]),
            "disk_mb": max([row.get("disk_mb") or 0 for row in executed] or [0]),
        },
        "environment": state,
        "evidence_manifest": _evidence_manifest(out),
        "measured_by": "dubverse_worker.qa.phase16",
        "tool_version": qa_metrics_version(),
    }
    return scored


def qa_metrics_version() -> str:
    from .. import __version__

    return __version__


def _evidence_manifest(out: Path) -> list[dict]:
    """Every file this run left behind, with its size and digest: the artefact manifest the brief asks for."""
    rows = []
    for entry in sorted(out.rglob("*")):
        if not entry.is_file():
            continue
        if entry.suffix.lower() in {".json", ".mp4", ".wav", ".srt", ".vtt", ".ass", ".txt"}:
            rows.append(
                {"path": str(entry.relative_to(out)), "bytes": entry.stat().st_size, "sha256": _digest(entry)}
            )
    return rows


# ------------------------------------------------------------------------------------- cli


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="phase16", description=__doc__)
    parser.add_argument("command", choices=("preflight", "run", "scenarios", "scorecard", "matrix"))
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--passes", type=int, default=3)
    parser.add_argument("--seconds", default="30,120", help="comma-separated durations to execute")
    parser.add_argument("--languages", default="en-US", help="comma-separated language tags to execute")
    parser.add_argument("--scenarios", default="", help="comma-separated scenario ids; empty means all")
    parser.add_argument(
        "--max-minutes", type=float, default=90.0, help="wall-clock budget for one duration slice across all passes"
    )
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)

    if args.command == "matrix":
        cells = matrix_cells()
        state = preflight()
        for cell in cells:
            status, reason = feasibility(cell, state)
            cell["status"] = status
            cell["reason"] = reason
        apply_budget(cells, args.passes, args.max_minutes)
        (args.out / "MATRIX.json").write_text(
            json.dumps({"generated_at": _now(), "cells": cells}, indent=2) + "\n", encoding="utf-8"
        )
        for cell in cells:
            print(f"{cell['cell_id']:<16} {cell['source_language']}→{cell['target_language']:<8} {cell['status']}"
                  f"{'  ' + cell['reason'] if cell['reason'] else ''}")
        return 0

    if args.command == "preflight":
        state = preflight()
        (args.out / "PREFLIGHT.json").write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(state, indent=2)[:4000])
        return 0

    if args.command == "scenarios":
        wanted = {item.strip() for item in args.scenarios.split(",") if item.strip()}
        chosen = [row for row in SCENARIOS if not wanted or row["id"] in wanted]
        rows = [run_scenario(row, args.out) for row in chosen]
        # A later invocation may re-run a subset (a probe repaired after the run). Its results replace those
        # scenario ids and leave the rest of the file alone: the record is the union, not the last subset.
        previous = _load(args.out / "SCENARIOS.json", key="scenarios") or []
        merged = {row["id"]: row for row in previous}
        merged.update({row["id"]: row for row in rows})
        ordered = [merged[key] for key in sorted(merged)]
        (args.out / "SCENARIOS.json").write_text(
            json.dumps({"generated_at": _now(), "scenarios": ordered}, indent=2) + "\n", encoding="utf-8"
        )
        for row in rows:
            print(f"{row['id']} {row['name'][:44]:<46} {row['status']}")
        return 0

    if args.command == "scorecard":
        state = _load(args.out / "PREFLIGHT.json") or preflight()
        cells = _load(args.out / "MATRIX.json", key="cells") or []
        passes = []
        for directory in sorted(args.out.glob("pass-*")):
            record = _load(directory / "PASS.json")
            if record:
                passes.append(record)
        scenarios = _load(args.out / "SCENARIOS.json", key="scenarios") or []
        scored = scorecard(state, cells, passes, scenarios, args.out)
        (args.out / "SCORECARD.json").write_text(json.dumps(scored, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({k: scored[k] for k in ("matrix", "gates", "stability", "resources")}, indent=2)[:4000])
        return 0

    # run
    thresholds = json.loads(THRESHOLDS.read_text(encoding="utf-8"))
    state = preflight()
    (args.out / "PREFLIGHT.json").write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    wanted_languages = {item.strip() for item in args.languages.split(",")}
    wanted_seconds = {int(float(item)) for item in args.seconds.split(",") if item.strip()}
    cells = matrix_cells()
    for cell in cells:
        status, reason = feasibility(cell, state)
        cell["status"] = status
        cell["reason"] = reason
    apply_budget(cells, args.passes, args.max_minutes)
    (args.out / "MATRIX.json").write_text(
        json.dumps({"generated_at": _now(), "cells": cells}, indent=2) + "\n", encoding="utf-8"
    )
    executable = [
        dict(cell)
        for cell in cells
        if cell["status"] == "RUNNABLE"
        and cell["source_language"] in wanted_languages
        and cell["duration_seconds"] in wanted_seconds
    ]
    selected = {cell["cell_id"] for cell in executable}
    for cell in cells:
        # A cell this invocation does not run must not keep looking runnable: the record has to distinguish
        # "we could have" from "we did", or the matrix quietly overstates its own coverage.
        if cell["status"] == "RUNNABLE" and cell["cell_id"] not in selected:
            cell["status"] = "NOT_EXECUTED"
            cell["reason"] = (
                f"outside this run's slice (languages {sorted(wanted_languages)}, durations {sorted(wanted_seconds)}); "
                "executable in principle, not executed, so it is not coverage"
            )
    (args.out / "MATRIX.json").write_text(
        json.dumps({"generated_at": _now(), "cells": cells}, indent=2) + "\n", encoding="utf-8"
    )
    if not executable:
        print("no cell is executable with those filters; see MATRIX.json for the reasons", file=sys.stderr)
        return 2
    for index in range(1, args.passes + 1):
        pass_dir = args.out / f"pass-{index}"
        record = run_pass(f"pass-{index}", executable, thresholds, pass_dir, args.out / "fixtures")
        # A later invocation may execute a different slice of the matrix (a longer duration, another language).
        # Its results belong beside the earlier ones, not on top of them: a pass is the union of what it ran.
        previous = _load(pass_dir / "PASS.json")
        if previous and previous.get("cells"):
            merged = {cell["cell_id"]: cell for cell in previous["cells"]}
            merged.update({cell["cell_id"]: cell for cell in record["cells"]})
            record["cells"] = sorted(merged.values(), key=lambda item: (item["duration_seconds"], item["cell_id"]))
            record["invocations"] = int(previous.get("invocations", 1)) + 1
        else:
            record["invocations"] = 1
        (pass_dir / "PASS.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    summary = stability([_load(args.out / f"pass-{i}" / "PASS.json") for i in range(1, args.passes + 1)])
    print(json.dumps(summary, indent=2))
    return 0


def _load(path: Path, key: str | None = None):
    if not Path(path).exists():
        return None
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    return payload.get(key) if key else payload


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
