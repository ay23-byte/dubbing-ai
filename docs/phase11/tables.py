"""Turn the acceptance artefacts into the tables the Phase 11 report quotes.

    python docs/phase11/tables.py            # prints markdown for every run it finds

It reads only what the runs wrote — nothing here recomputes a metric — so the report cannot drift from
the evidence.
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "acceptance"

COLUMNS = (
    ("wer", "WER"),
    ("cer", "CER"),
    ("number_recall", "num"),
    ("name_recall", "name"),
    ("tts_lexical_cer", "TTS CER"),
    ("alignment_mean_error_ms", "align ms"),
    ("max_drift_ms", "drift ms"),
    ("integrated_lufs", "LUFS"),
    ("true_peak_dbtp", "dBTP"),
    ("clipped_samples", "clip"),
    ("video_duration_delta_seconds", "Δ dur"),
    ("real_time_factor", "RTF"),
    ("cost_usd_per_minute", "$/min"),
)


def _value(metrics: dict, name: str):
    paths = {
        "cost_usd_per_minute": ("operation", "cost_usd_per_minute"),
        "wer": ("asr", "wer"),
        "cer": ("asr", "cer"),
        "number_recall": ("asr", "preservation", "number_recall"),
        "name_recall": ("asr", "preservation", "name_recall"),
        "tts_lexical_cer": ("synthesis", "lexical", "cer"),
        "alignment_mean_error_ms": ("alignment", "error", "mean_ms"),
        "max_drift_ms": ("alignment", "drift", "max_abs_drift_ms"),
        "integrated_lufs": ("audio", "integrated_lufs"),
        "true_peak_dbtp": ("audio", "true_peak_dbtp"),
        "clipped_samples": ("audio", "clipped_samples"),
        # Measured by evaluate_duration against the source container, not stored on the render record.
        "video_duration_delta_seconds": ("verdicts", "video_duration_delta_seconds", "value"),
        "real_time_factor": ("operation", "real_time_factor"),
    }
    node = metrics
    for key in paths[name]:
        if not isinstance(node, dict) or key not in node:
            return None
        node = node[key]
    return node


def _fmt(name: str, value) -> str:
    if value is None:
        return "·"
    if name in {"integrated_lufs", "true_peak_dbtp"}:
        return f"{value:.2f}"
    if name in {"wer", "cer", "number_recall", "name_recall", "tts_lexical_cer", "real_time_factor"}:
        return f"{value:.3f}"
    if isinstance(value, float):
        return f"{value:.2f}" if abs(value) >= 1 else f"{value:.3f}"
    return str(value)


def table(run: Path) -> str:
    matrix_file = run / "matrix.json"
    if not matrix_file.exists():
        return "_(run still in progress)_"
    matrix = json.loads(matrix_file.read_text())
    header = ["case", "status", "overall"] + [label for _, label in COLUMNS]
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    rows = []
    for cell in matrix["cells"]:
        if cell["status"] in {"NOT_RUN", "BLOCKED"} and not cell.get("case_id"):
            continue
        rows.append((cell.get("case_id") or "?", cell))
    for name, cell in matrix.get("conditions", {}).items():
        rows.append((cell.get("case_id") or name, cell))
    for case_id, cell in rows:
        case_file = run / f"{case_id}.json"
        if not case_file.exists():
            continue
        case = json.loads(case_file.read_text())
        metrics = case["metrics"]
        verdicts = metrics.get("verdicts", {})
        cells = [case_id, case["status"], str(metrics.get("overall"))]
        for name, _label in COLUMNS:
            rendered = _value(metrics, name)
            mark = verdicts.get(name, {}).get("verdict", "")
            glyph = {"FAIL": "**", "BLOCKED": "†", "NOT_APPLICABLE": "·"}.get(mark, "")
            text = _fmt(name, rendered)
            cells.append(f"{glyph}{text}{glyph}" if glyph and text != "·" else text)
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def conditions_table(run: Path) -> str:
    """The four content conditions of one run, one row each."""
    matrix = json.loads((run / "matrix.json").read_text())
    header = ["condition", "status", "overall"] + [label for _, label in COLUMNS]
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    for name, cell in matrix.get("conditions", {}).items():
        case_id = cell.get("case_id")
        case = json.loads((run / f"{case_id}.json").read_text())
        metrics = case["metrics"]
        verdicts = metrics.get("verdicts", {})
        cells = [name, case["status"], str(metrics.get("overall"))]
        for metric, _label in COLUMNS:
            value = _value(metrics, metric)
            mark = verdicts.get(metric, {}).get("verdict", "")
            glyph = {"FAIL": "**", "BLOCKED": "†", "NOT_APPLICABLE": "·"}.get(mark, "")
            text = _fmt(metric, value)
            cells.append(f"{glyph}{text}{glyph}" if glyph and text != "·" else text)
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def digest_check() -> str:
    import hashlib

    marks = []
    for run in sorted(ROOT.glob("run-*")):
        manifest = json.loads((run / "MANIFEST.json").read_text())
        fixtures = hashlib.sha256(json.dumps(manifest["fixtures"], sort_keys=True).encode()).hexdigest()
        marks.append(
            f"`{run.name}` fixture digest `{fixtures[:16]}…`, thresholds "
            f"`{manifest['thresholds']['sha256'][:16]}…`, commit `{manifest['environment']['git_commit'][:7]}`"
        )
    return "; ".join(marks) + "."


def fill(report: Path) -> None:
    text = report.read_text()
    runs = sorted(ROOT.glob("run-*"))
    replacement = {
        "{{TABLE_RUNS}}": "\n\n".join(f"**{run.name}**\n\n{table(run)}" for run in runs),
        "{{TABLE_EXTENDED}}": "\n\n".join(
            f"**{run.name}**\n\n{table(run)}" for run in sorted(ROOT.glob("extended*"))
        ),
        "{{TABLE_CONDITIONS}}": conditions_table(runs[-1]) if runs else "",
        "{{DIGEST_CHECK}}": digest_check(),
    }
    missing = [key for key in replacement if key in text]
    for key, value in replacement.items():
        text = text.replace(key, value)
    report.write_text(text)
    print("filled:", ", ".join(missing) or "nothing (already filled)")


if __name__ == "__main__":
    import sys

    if "--fill" in sys.argv:
        fill(Path(__file__).resolve().parents[1] / "PHASE_11_QA_REPORT.md")
    else:
        for run in sorted(ROOT.glob("run-*")) + sorted(ROOT.glob("extended*")):
            print(f"\n### {run.name}\n")
            print(table(run))
