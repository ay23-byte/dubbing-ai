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


def spoken_form(text: str, *, language: str) -> str:
    """Put a written reference into the form the voice actually said, before scoring.

    A transcript says "687". A correct dub says "six hundred and eighty seven", and pocketsphinx writes that
    back as five tokens. Scored against the written transcript, that is one substitution and four insertions:
    the harness punishing the engine for pronouncing a number properly. Both sides therefore pass through the
    same normaliser, so WER measures whether the right *words* were spoken rather than which notation was used.
    """
    from ..tts.text import normalize

    try:
        return normalize(text, language).spoken
    except Exception:  # pragma: no cover - a normaliser bug must not hide the measurement
        return text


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


_SPEAKER_LABEL = re.compile(r"SPK_\d+")


def _reference_intervals(spans) -> list[tuple[float, float, str]]:
    """The fixture's own speaker timeline: (start, end, speaker) in seconds."""
    intervals: list[tuple[float, float, str]] = []
    for span in spans or []:
        if isinstance(span, dict):
            start, end = span.get("start"), span.get("end")
            speaker = span.get("speaker")
        else:
            start, end = span[0], span[1]
            speaker = None
            # A tuple's third element is the *text* in the fixture's `spoken_spans`. Only a value that looks
            # like a diarization label is a speaker, or a single-voice fixture would be scored against its own
            # sentences and report an attribution failure that means nothing.
            if len(span) > 2 and isinstance(span[2], str) and _SPEAKER_LABEL.fullmatch(span[2]):
                speaker = span[2]
        if start is None or end is None or speaker is None or float(end) <= float(start):
            continue
        intervals.append((float(start), float(end), str(speaker)))
    return intervals


def _overlaps(a_start: float, a_end: float, b_start: float, b_end: float) -> float:
    return max(0.0, min(a_end, b_end) - max(a_start, b_start))


def speaker_attribution(segments: list[dict], spans) -> dict:
    """How well the classifier's labels agree with the fixture's own labelled speaker spans.

    Phase 11 only asked whether the dub *invented* a speaker; that cannot fail when the classifier answers
    "one speaker" for a two-voice recording, which is exactly what it did. This measures the agreement
    itself: every second of detected speech is attributed to the reference speaker it overlaps, the
    best one-to-one label mapping is chosen, and accuracy is the share of weighted overlap the mapping
    explains. A classifier that never emits a second label scores 1/N on an N-speaker fixture here.
    """
    intervals = _reference_intervals(spans)
    if not intervals:
        return {
            "status": "NOT_APPLICABLE",
            "reason": "the fixture carries no labelled speaker spans to score against",
        }

    rows = []
    for segment in segments or []:
        # The runner's segments carry milliseconds (`start_ms`); the fixture's spans carry seconds. Accept
        # both rather than returning BLOCKED because two modules chose different units.
        if segment.get("start") is not None and segment.get("end") is not None:
            start, end = float(segment["start"]), float(segment["end"])
        elif segment.get("start_ms") is not None and segment.get("end_ms") is not None:
            start, end = float(segment["start_ms"]) / 1000.0, float(segment["end_ms"]) / 1000.0
        else:
            continue
        label = segment.get("speaker")
        if label is None:
            continue
        rows.append((start, end, str(label)))
    if not rows:
        return {"status": "BLOCKED", "reason": "the run produced no labelled segments"}

    weights: dict[tuple[str, str], float] = {}
    detected_totals: dict[str, float] = {}
    reference_totals: dict[str, float] = {}
    for start, end, label in rows:
        for ref_start, ref_end, ref_label in intervals:
            overlap = _overlaps(start, end, ref_start, ref_end)
            if overlap <= 0:
                continue
            weights[(label, ref_label)] = weights.get((label, ref_label), 0.0) + overlap
            detected_totals[label] = detected_totals.get(label, 0.0) + overlap
            reference_totals[ref_label] = reference_totals.get(ref_label, 0.0) + overlap

    if not weights:
        return {
            "status": "BLOCKED",
            "reason": "no detected segment overlaps a reference span; the timelines are not comparable",
        }

    # Greedy one-to-one mapping by descending overlap. With at most a handful of speakers this is exact in
    # practice and, unlike a hard-coded Hungarian import, it keeps the module dependency-free.
    matched = 0.0
    mapping: dict[str, str] = {}
    used_reference: set[str] = set()
    for (label, ref_label), weight in sorted(weights.items(), key=lambda item: -item[1]):
        if label in mapping or ref_label in used_reference:
            continue
        mapping[label] = ref_label
        used_reference.add(ref_label)
        matched += weight

    total = sum(detected_totals.values())
    purity = {
        label: round(weights.get((label, ref), 0.0) / detected_totals[label], 3)
        for label, ref in mapping.items()
        if detected_totals.get(label)
    }
    return {
        "status": "MEASURED",
        "accuracy": round(matched / total, 4) if total else None,
        "purity": purity,
        "mapping": mapping,
        "detected_speakers": sorted(detected_totals),
        "reference_speakers": sorted(reference_totals),
        "reference_seconds": {key: round(value, 2) for key, value in reference_totals.items()},
        "detected_seconds": {key: round(value, 2) for key, value in detected_totals.items()},
    }


def segment_timing(placements: list[dict], *, stretch_bound: float = 0.08) -> dict:
    """Per-segment timing: how far each delivered line is from the source line, and how much it was sped up.

    Phase 11 reported only the mean placement shift, which is zero by construction when the planner can
    pad. What a viewer notices is a line that is the wrong *length* and a stretch that is too large, so
    both are measured here.
    """
    rows = [row for row in placements or [] if row.get("clip_ms")]
    if not rows:
        return {"status": "BLOCKED", "reason": "the alignment stage produced no placements"}

    errors = []
    stretches = []
    actions: dict[str, int] = {}
    beyond = 0
    short = 0
    worst = None
    for row in rows:
        delivered = float(row.get("end_ms", 0.0)) - float(row.get("start_ms", 0.0))
        source = float(row["clip_ms"])
        # A line that ends early is *correct* dubbing: the pause after it belongs to the next line's slot, and
        # slowing speech down to fill a gap is the one direction of time-scaling an audience always hears. Only
        # overflow is a timing defect, so that is what the error measures; short lines are counted separately.
        errors.append(max(0.0, delivered - source))
        if delivered < source - 40.0:
            short += 1
        rate = float(row.get("rate") or 1.0)
        stretch = abs(rate - 1.0)
        stretches.append(stretch)
        if stretch > stretch_bound + 1e-9:
            beyond += 1
            if worst is None or stretch > worst[0]:
                worst = (stretch, row.get("segment_id"), rate, row.get("action"))
        action = str(row.get("action") or "unknown")
        actions[action] = actions.get(action, 0) + 1

    return {
        "status": "MEASURED",
        "segments": len(rows),
        "duration_error_ms_median": round(float(np.median(errors)), 2),
        "duration_error_ms_p95": round(float(np.percentile(errors, 95)), 2),
        "duration_error_ms_max": round(float(np.max(errors)), 2),
        "worst_stretch_ratio": round(max(stretches), 4),
        "stretched_beyond_bound": beyond,
        "shorter_than_slot": short,
        "overflow_segments": sum(1 for error in errors if error > 1.0),
        "worst_stretch": (
            {"ratio": round(worst[0], 4), "segment_id": worst[1], "rate": worst[2], "action": worst[3]}
            if worst
            else None
        ),
        "actions": actions,
        "stretch_bound": stretch_bound,
    }


def decode_audio(path) -> tuple:
    """Read any delivered audio (wav or a codec inside a container) back as (samples, sample_rate)."""
    from pathlib import Path

    import numpy as np

    from .fixtures import read_wav

    target = Path(path)
    if target.suffix.lower() == ".wav":
        return read_wav(target)
    import av

    with av.open(str(target)) as container:
        stream = container.streams.audio[0]
        rate = stream.codec_context.sample_rate
        blocks = [frame.to_ndarray().reshape(-1) for frame in container.decode(stream)]
    samples = np.concatenate(blocks).astype(np.float64) if blocks else np.zeros(0)
    return samples, rate


def audio_clicks(samples, sample_rate: int) -> int:
    """Detected click count for a clip, via the audio engine's own detector."""
    from ..audio.cleanup import detect_clicks

    return detect_clicks(samples, sample_rate).count


def spectral_summary(path: Path) -> dict:
    """The delivered file's spectral picture, measured with the audio engine's own analyser."""
    from ..audio.cleanup import spectral_report
    from .fixtures import read_wav

    samples, rate = read_wav(Path(path))
    return spectral_report(samples, rate)


def digest_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
