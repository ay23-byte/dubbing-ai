"""Measurements for the Phase 11 acceptance matrix.

Every function here measures something the matrix asks for; none of them estimates. When a measurement
is impossible in this environment the function returns `None` with a reason and the caller records the
metric as `BLOCKED` — never as a pass.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import numpy as np

from ..asr.metrics import score_transcript
from ..audio import loudness

#: Digits in any script, plus the common number words the fixtures actually use.
DIGITS = re.compile(r"[0-9]+|[०-९]+|[一二三四五六七八九十百千]+|[零一二三四五六七八九十]+")
NUMBER_WORDS = {
    "en": {
        "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
        "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen",
        "nineteen", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety",
        "hundred", "thousand", "first", "second", "third", "fourth", "fifth",
    },
    "es": {"cero", "uno", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve", "diez",
           "veinte", "treinta", "cuarenta", "cincuenta", "cien", "mil", "cuarenta y dos"},
}


def lexical_scores(reference: str, hypothesis: str, *, language: str) -> dict:
    """WER and CER against a reference transcript, via the product's own scorer."""
    score = score_transcript(reference, hypothesis, language=language.split("-")[0])
    return score.as_record()


UNITS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}
TENS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80,
    "ninety": 90,
}
SCALES = {"hundred": 100, "thousand": 1_000, "million": 1_000_000}
DEVANAGARI = {str(index): index for index in range(10)}
DEVANAGARI.update({char: index for index, char in enumerate("०१२३४५६७८९")})


def _words_to_value(tokens: list[str]) -> int | None:
    """Turn a run of English number words into its value (`forty eight thousand two hundred thirteen`)."""
    total = 0
    current = 0
    seen = False
    for token in tokens:
        if token in {"and", "point"}:
            continue
        if token in UNITS:
            current += UNITS[token]
            seen = True
        elif token in TENS:
            current += TENS[token]
            seen = True
        elif token == "hundred" and seen:
            current = (current or 1) * 100
        elif token in SCALES and seen:
            total += max(current, 1) * SCALES[token]
            current = 0
        else:
            return None
    return (total + current) if seen else None


def _number_values(text: str) -> set[int]:
    """The *values* a transcript states, whether written as digits or as words.

    Comparing token forms would score "forty eight thousand two hundred thirteen" as a lost `48213` when a
    listener hears exactly the right number. Converting to a value is the measurement the requirement means
    ("does the dub keep the number?"), and it is a normalisation, not a repair: the transcript is unchanged.
    """
    text = (text or "").lower()
    values: set[int] = set()
    for token in re.findall(r"[0-9]+|[०-९]+|[a-z]+", text):
        if token.isdigit():
            values.add(int(token))
        elif token and all(char in DEVANAGARI for char in token):
            digits = "".join(str(DEVANAGARI[char]) for char in token)
            values.add(int(digits))
    for match in re.finditer(
        r"\b(?:(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|"
        r"fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|"
        r"hundred|thousand|million|and)\b[\s-]*)+",
        text,
    ):
        tokens = re.findall(r"[a-z]+", match.group(0))
        value = _words_to_value(tokens)
        if value is not None:
            values.add(value)
    return values


def name_and_number_preservation(reference: str, hypothesis: str) -> dict:
    """Do the numbers and names in the reference survive into the hypothesis?

    A dubbing product that says "forty two" as "forty four" has failed in a way WER alone understates,
    so this is reported separately: exact token recall for numbers and for capitalised names.
    """
    ref_values = _number_values(reference)
    hyp_values = _number_values(hypothesis)
    ref_names = [
        token
        for token in re.findall(r"\b[A-Z][a-zA-Z]{2,}\b", reference or "")
        if token.lower() not in {"the", "and"}
    ]
    hyp_lower = (hypothesis or "").lower()
    number_hits = sum(1 for value in ref_values if value in hyp_values)
    name_hits = sum(1 for token in ref_names if token.lower() in hyp_lower)
    return {
        "numbers_in_reference": len(ref_values),
        "numbers_preserved": number_hits,
        "number_recall": round(number_hits / len(ref_values), 3) if ref_values else None,
        "names_in_reference": len(ref_names),
        "names_preserved": name_hits,
        "name_recall": round(name_hits / len(ref_names), 3) if ref_names else None,
    }


def alignment_error(placements: list[dict]) -> dict:
    """How far each take sits from where the source speaker said the line."""
    errors = [abs(float(row["start_ms"]) - float(row["intended_start_ms"])) for row in placements]
    if not errors:
        return {"placements": 0, "mean_ms": None, "max_ms": None}
    return {
        "placements": len(errors),
        "mean_ms": round(float(np.mean(errors)), 2),
        "max_ms": round(float(np.max(errors)), 2),
        "p95_ms": round(float(np.percentile(errors, 95)), 2),
    }


def drift(plan_drift: dict | None) -> dict:
    """Cumulative synchronisation drift as the planner reported it."""
    if not plan_drift:
        return {"max_abs_drift_ms": None, "budget_ms": None, "within_budget": None}
    return {
        "max_abs_drift_ms": plan_drift.get("max_drift_ms"),
        "budget_ms": plan_drift.get("budget_ms"),
        "within_budget": plan_drift.get("passed"),
        "worst_segment_id": plan_drift.get("worst_segment_id"),
        "anchors": plan_drift.get("anchors"),
    }


def audio_levels(path: Path) -> dict:
    """Integrated loudness, true peak and clipping, measured with the product's BS.1770 meter."""
    from .fixtures import read_wav

    samples, rate = read_wav(Path(path))
    measurement = loudness.measure(samples, rate)
    peak = float(np.max(np.abs(samples))) if samples.size else 0.0
    return {
        "integrated_lufs": measurement.integrated_lufs,
        "true_peak_dbtp": measurement.true_peak_dbtp,
        "loudness_range_lu": measurement.loudness_range_lu,
        "short_term_max_lufs": measurement.short_term_max_lufs,
        "gated_blocks": measurement.gated_blocks,
        "sample_peak_dbfs": round(20 * np.log10(peak), 2) if peak > 0 else None,
        "clipped_samples": int(np.sum(np.abs(samples) >= 0.999)),
        "duration_seconds": round(samples.size / rate, 3) if rate else None,
    }


def speaker_consistency(segments: list[dict], speaker: str = "SPK_1") -> dict:
    """One speaker in, one voice out: the fixture is single-speaker, so the dub must be too."""
    labels = [str(segment.get("speaker") or speaker) for segment in segments]
    unique = sorted(set(labels))
    return {
        "source_speakers": len(unique),
        "labels": unique,
        "consistent": len(unique) <= 1,
        "note": "single-speaker fixture; a second label would mean the dub invented a speaker",
    }


def digest_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
