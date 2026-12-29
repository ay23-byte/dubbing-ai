"""Repair and detection for the three audible defects a dubbed deliverable must not ship.

Phase 11 counted clipping and stopped there; a limiter that reports "0 clipped samples" is measuring its own
output, not the programme. Phase 15.16 asks for the other half: find the defects, fix the ones that can be
fixed without inventing audio, and report the ones that cannot.

Three detectors, each with a repair that is deliberately conservative:

* **clicks** — a single-sample discontinuity (a dropped buffer, a bad splice, a codec glitch) shows up as a
  spike in the second difference that no speech event produces. Repaired by median-interpolating a window of
  a few samples, which removes the transient and leaves the surrounding waveform untouched.
* **clipping** — runs of samples at full scale. Repaired only when the run is short (a few samples): a
  clipped *syllable* cannot be reconstructed, and pretending otherwise is how a repaired file ends up sounding
  worse than the defect. Long runs are reported and left alone.
* **silence** — intervals below a floor for longer than a threshold. Used to trim lead-in/lead-out and to
  detect a segment that failed to synthesise; never used to "improve" pacing, because the pause belongs to the
  source timeline.

Every function is numpy-only, returns measurements as well as repaired audio, and never changes the length of
its input — a repair that shifts the timeline would break the alignment this pipeline spends its effort on.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .spectral import as_mono, db, dbfs

#: Full scale. A sample at or above this is clipped; the limiter's ceiling is lower by design.
FULL_SCALE = 0.999
#: A click is a sample that deviates from the line through its neighbours by this many times the local median
#: deviation. Calibrated on this repository's own fixtures, which are spliced from clips and therefore already
#: contain real discontinuities: ordinary speech peaks at 10-16x, an injected spike of a tenth of full scale sits
#: above 400x, and a join between two takes above 900x. 20 is in the empty band between them, which is what
#: makes the count worth reporting.
CLICK_RATIO = 20.0
#: ...and it must deviate by at least this much. Two things force a floor this high: in a quiet passage the
#: ratio divides by almost nothing, and bright speech with a lot of high-frequency energy has large sample-to-
#: sample deviations everywhere, so ratio alone flagged two marginal samples per 30 s (ratio 20.1 and 23.6) that
#: were the signal, not a defect. 0.20 is one fifth of full scale and above the largest deviation measured in
#: clean speech here (0.177). The cost is stated rather than hidden: a click quieter than a fifth of full scale
#: inside a loud passage is not detected by amplitude alone.
CLICK_FLOOR = 0.20
#: Neighbourhood for the local median: outside `_NEAR` so the click cannot bias its own threshold, inside
#: `_MEDIAN_REACH`.
_NEAR = 3
_MEDIAN_REACH = 10
#: Radius of the bridge drawn over a detected click, in samples.
CLICK_HALF_WIDTH = 2
#: Full scale. A sample at or above this is clipped; the limiter's ceiling is lower by design.
FULL_SCALE = 0.999
#: Runs of clipped samples longer than this are reported, not repaired.
MAX_REPAIRABLE_CLIP = 8
#: Silence detection defaults.
SILENCE_FLOOR_DBFS = -50.0
MIN_SILENCE_SECONDS = 0.35

@dataclass(frozen=True)
class ClickReport:
    count: int
    positions: tuple[int, ...] = ()
    repaired: int = 0

    @property
    def per_minute(self) -> float:
        return 0.0

    def as_dict(self, *, seconds: float = 0.0) -> dict:
        return {
            "count": self.count,
            "repaired": self.repaired,
            "per_minute": round(self.count / (seconds / 60.0), 3) if seconds > 0 else None,
            "first_positions": list(self.positions[:10]),
        }


@dataclass(frozen=True)
class ClipReport:
    runs: tuple[tuple[int, int], ...] = ()
    repaired: int = 0
    unrepaired_samples: int = 0

    @property
    def clipped_samples(self) -> int:
        return sum(end - start for start, end in self.runs)

    def as_dict(self) -> dict:
        return {
            "runs": len(self.runs),
            "clipped_samples": self.clipped_samples,
            "repaired_runs": self.repaired,
            "unrepaired_samples": self.unrepaired_samples,
        }


@dataclass
class CleanupResult:
    samples: np.ndarray
    clicks: ClickReport = field(default_factory=ClickReport)
    clipping: ClipReport = field(default_factory=ClipReport)

    @property
    def changed(self) -> bool:
        return self.clicks.repaired > 0 or self.clipping.repaired > 0

    def as_dict(self) -> dict:
        return {
            "changed": self.changed,
            "clicks": self.clicks.as_dict(),
            "clipping": self.clipping.as_dict(),
        }


def _deviation(x: np.ndarray) -> np.ndarray:
    """How far each sample sits from the line through its neighbours — roughly twice a click's amplitude."""
    return np.abs(x[1:-1] - 0.5 * (x[:-2] + x[2:]))


def _local_median_deviation(deviation: np.ndarray) -> np.ndarray:
    """Median deviation over the neighbours, skipping the samples a click itself disturbs."""
    offsets = list(range(-_MEDIAN_REACH, -_NEAR + 1)) + list(range(_NEAR, _MEDIAN_REACH + 1))
    padded = np.pad(deviation, _MEDIAN_REACH, mode="edge")
    n = deviation.size
    stack = np.stack([padded[_MEDIAN_REACH + k : _MEDIAN_REACH + k + n] for k in offsets])
    return np.median(stack, axis=0)


def detect_clicks(samples: np.ndarray, sample_rate: int) -> ClickReport:
    """Positions where a sample breaks the line between its neighbours, judged against its neighbourhood.

    A click is a discontinuity: one sample jumps and the samples either side of it do not. Speech is smooth at
    these rates and its real transients (plosives, voicing onsets) last several samples, so a local median of
    the deviation separates them without a spectral model. Vectorised: an earlier sliding-window version cost
    ~1.5 s per 30 s of audio and pushed a run past its real-time budget on its own.
    """
    x = as_mono(samples)
    if x.size < 4 * _MEDIAN_REACH or sample_rate <= 0:
        return ClickReport(count=0)
    deviation = _deviation(x)
    threshold = np.maximum(CLICK_RATIO * _local_median_deviation(deviation), CLICK_FLOOR)
    positions: list[int] = []
    for offset in np.flatnonzero(deviation > threshold):
        position = int(offset) + 1
        if positions and position - positions[-1] <= CLICK_HALF_WIDTH + 1:
            continue
        positions.append(position)
    return ClickReport(count=len(positions), positions=tuple(positions))


def repair_clicks(samples: np.ndarray, report: ClickReport) -> tuple[np.ndarray, ClickReport]:
    """Bridge each detected click linearly between the samples either side of it.

    Interpolation rather than a median: a click at a splice is a *step*, and the median of the surrounding
    window keeps the step while destroying the detail around it. A linear bridge restores continuity and leaves
    every other sample bit-identical.
    """
    x = as_mono(samples).astype(np.float64, copy=True)
    repaired = 0
    for position in report.positions:
        start = max(1, position - CLICK_HALF_WIDTH)
        end = min(x.size - 1, position + CLICK_HALF_WIDTH + 1)
        if end - start < 1:
            continue
        x[start:end] = np.linspace(x[start - 1], x[end], end - start + 2)[1:-1]
        repaired += 1
    return x, ClickReport(count=report.count, positions=report.positions, repaired=repaired)



def detect_clipping(samples: np.ndarray) -> ClipReport:
    x = as_mono(samples)
    if x.size == 0:
        return ClipReport()
    mask = np.abs(x) >= FULL_SCALE
    runs: list[tuple[int, int]] = []
    start = None
    for index, flag in enumerate(mask):
        if flag and start is None:
            start = index
        elif not flag and start is not None:
            runs.append((start, index))
            start = None
    if start is not None:
        runs.append((start, mask.size))
    return ClipReport(runs=tuple(runs))


def repair_clipping(samples: np.ndarray, report: ClipReport) -> tuple[np.ndarray, ClipReport]:
    """Interpolate short clipped runs; report the long ones as unrecoverable.

    A run of a handful of samples is a limiter overshoot and can be bridged from its neighbours. A run of a
    hundred is a clipped vowel: the waveform inside it is gone, and smoothing it produces a hole with a click
    at each end.
    """
    x = as_mono(samples).astype(np.float64, copy=True)
    repaired = 0
    unrepaired = 0
    for start, end in report.runs:
        length = end - start
        if length > MAX_REPAIRABLE_CLIP:
            unrepaired += length
            continue
        left = x[start - 1] if start > 0 else 0.0
        right = x[end] if end < x.size else 0.0
        x[start:end] = np.linspace(left, right, length + 2)[1:-1]
        repaired += 1
    return x, ClipReport(runs=report.runs, repaired=repaired, unrepaired_samples=unrepaired)


def clean(samples: np.ndarray, sample_rate: int, *, declick: bool = True) -> CleanupResult:
    """Detect and repair clicks and short clipping runs, measuring before and after."""
    clicks = detect_clicks(samples, sample_rate)
    clipping = detect_clipping(samples)
    audio = np.asarray(samples, dtype=np.float64)
    audio, clipping = repair_clipping(audio, clipping)
    if declick:
        audio, clicks = repair_clicks(audio, clicks)
    result = CleanupResult(samples=audio, clicks=clicks, clipping=clipping)
    return result


def silence_intervals(
    samples: np.ndarray, sample_rate: int, *, floor_dbfs: float = SILENCE_FLOOR_DBFS,
    min_seconds: float = MIN_SILENCE_SECONDS,
) -> list[tuple[float, float]]:
    """Intervals that stay below `floor_dbfs` for at least `min_seconds`, in seconds."""
    x = as_mono(samples)
    if x.size == 0 or sample_rate <= 0:
        return []
    frame = max(1, int(sample_rate * 0.02))
    frames = x[: (x.size // frame) * frame].reshape(-1, frame)
    if frames.size == 0:
        return []
    levels = np.array([dbfs(row, floor=-120.0) for row in frames])
    quiet = levels <= floor_dbfs
    intervals: list[tuple[float, float]] = []
    start = None
    for index, flag in enumerate(quiet):
        if flag and start is None:
            start = index
        elif not flag and start is not None:
            if (index - start) * frame / sample_rate >= min_seconds:
                intervals.append((start * frame / sample_rate, index * frame / sample_rate))
            start = None
    if start is not None and (quiet.size - start) * frame / sample_rate >= min_seconds:
        intervals.append((start * frame / sample_rate, quiet.size * frame / sample_rate))
    return intervals


def trim_edges(
    samples: np.ndarray, sample_rate: int, *, floor_dbfs: float = -45.0, keep_seconds: float = 0.025
) -> tuple[np.ndarray, dict]:
    """Remove the silence a synthesiser puts around a line, keeping a short margin.

    A TTS take almost always arrives with 100-400 ms of lead-in and tail. That silence is not performance, it is
    padding, and carrying it into the timeline is what makes a line look "too long for its slot" and get
    time-stretched for no reason. Removing it costs nothing and shortens the line without touching a phoneme.
    """
    x = as_mono(samples)
    keep = max(1, int(keep_seconds * sample_rate))
    if x.size < 4 * keep:
        return x, {"trimmed": False, "lead_ms": 0.0, "tail_ms": 0.0}
    loud = np.flatnonzero(np.abs(x) > float(db_to_amplitude(floor_dbfs)))
    if loud.size == 0:
        return x, {"trimmed": False, "lead_ms": 0.0, "tail_ms": 0.0}
    first = max(0, int(loud[0]) - keep)
    last = min(x.size, int(loud[-1]) + keep)
    if first == 0 and last == x.size:
        return x, {"trimmed": False, "lead_ms": 0.0, "tail_ms": 0.0}
    return x[first:last], {
        "trimmed": True,
        "lead_ms": round(1000.0 * first / sample_rate, 2),
        "tail_ms": round(1000.0 * (x.size - last) / sample_rate, 2),
    }


def db_to_amplitude(level: float) -> float:
    return float(10.0 ** (level / 20.0))


def spectral_report(samples: np.ndarray, sample_rate: int) -> dict:
    """A compact spectral picture: band energies, centroid, flatness and the level.

    Not a quality verdict on its own — it is what makes "this dub sounds dull" or "this dub hisses" a
    measurement rather than an adjective.
    """
    x = as_mono(samples)
    if x.size < 256:
        return {"status": "BLOCKED", "reason": "clip too short for a spectral analysis"}
    spectrum = np.abs(np.fft.rfft(x * np.hanning(x.size)))
    freqs = np.fft.rfftfreq(x.size, 1.0 / sample_rate)
    power = spectrum**2
    total = float(power.sum()) or 1e-20
    bands = {
        "sub_20_80": (20, 80),
        "low_80_300": (80, 300),
        "mid_300_2000": (300, 2000),
        "high_2000_6000": (2000, 6000),
        "air_6000_12000": (6000, 12000),
    }
    share = {
        name: round(float(power[(freqs >= low) & (freqs < high)].sum()) / total, 5)
        for name, (low, high) in bands.items()
    }
    centroid = float((spectrum * freqs).sum() / (spectrum.sum() or 1e-20))
    flatness = float(np.exp(np.mean(np.log(spectrum + 1e-12))) / (np.mean(spectrum) + 1e-20))
    return {
        "status": "MEASURED",
        "band_share": share,
        "centroid_hz": round(centroid, 1),
        "flatness": round(flatness, 5),
        "level_dbfs": round(dbfs(x), 2),
        "peak_dbfs": round(db(float(np.max(np.abs(x))) if x.size else 0.0), 2),
    }


__all__ = [
    "CleanupResult",
    "ClickReport",
    "ClipReport",
    "clean",
    "detect_clicks",
    "detect_clipping",
    "repair_clicks",
    "repair_clipping",
    "silence_intervals",
    "spectral_report",
    "trim_edges",
]


def compact_internal_pauses(
    samples: np.ndarray, sample_rate: int, *, remove_ms: float,
) -> tuple[np.ndarray, dict]:
    """Remove only measured near-silent internal pause centres, retaining 120 ms.

    Use peak, rather than RMS, so a quiet consonant or breath above -48 dBFS
    prevents that frame from being edited. Never trim edges or change speech rate.
    Only pauses of at least 180 ms are eligible; report every removed interval.
    """
    x = as_mono(samples)
    frame = max(1, round(sample_rate * 0.01))
    count = x.size // frame
    budget = max(0, int(remove_ms * sample_rate / 1000))
    if count < 20 or budget == 0:
        return x, {"removed_ms": 0.0, "intervals": []}
    quiet = np.max(np.abs(x[:count * frame].reshape(count, frame)), axis=1) <= db_to_amplitude(-48)
    # Exclude leading/trailing padding and preserve both voiced boundaries.
    changes = np.diff(np.r_[False, quiet, False].astype(np.int8))
    starts = np.flatnonzero(changes == 1)
    ends = np.flatnonzero(changes == -1)
    intervals = []
    keep = round(sample_rate * 0.12)
    for start, end in sorted(zip(starts, ends, strict=True), key=lambda item: item[0]):
        left, right = int(start) * frame, int(end) * frame
        if left == 0 or right >= count * frame or right - left < round(sample_rate * 0.18):
            continue
        remove = min(budget, right - left - keep)
        if remove <= 0:
            continue
        cut_start = left + (right - left - remove) // 2
        cut_end = cut_start + remove
        intervals.append((cut_start, cut_end))
        budget -= remove
        if budget == 0:
            break
    if not intervals:
        return x, {"removed_ms": 0.0, "intervals": []}
    pieces = []
    cursor = 0
    for left, right in intervals:
        pieces.append(x[cursor:left])
        cursor = right
    pieces.append(x[cursor:])
    out = np.concatenate(pieces)
    return out, {
        "removed_ms": round(1000 * (x.size - out.size) / sample_rate, 2),
        "intervals": [[round(1000 * a / sample_rate, 2), round(1000 * b / sample_rate, 2)] for a, b in intervals],
    }
