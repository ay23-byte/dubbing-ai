"""Speaker attribution for the dubbing pipeline when no diarisation service is configured.

The Phase 14 brief asks that speaker identity survive ASR → MT → TTS: two speakers in the source must be two
voices in the dub. A cluster of external diarisation services exists (pyannote, vendor APIs) and this repository
integrates none of them, so before this module the pipeline had exactly one voice per language and no way to tell
the speakers apart.

What is here is deliberately small and entirely deterministic: a pitch estimate per segment (autocorrelation on
the voiced frames of the segment's own audio), then 1-means or 2-means on those estimates. It answers the only
question the dubbing path needs — *are these two segments the same voice?* — and it is honest about when it
cannot: segments within 25 % of each other in median pitch are labelled one speaker, because at that distance the
estimate is not evidence of anything.

Limits, stated rather than papered over:

  * two speakers maximum, which is what a support-call fixture has; more needs real diarisation;
  * pitch is a proxy for voice, not for identity — same-gender speakers with similar pitch merge;
  * a segment too short or too noisy to pitch is labelled with the majority label and flagged.

`worker/tests/test_phase14_speakers.py` proves the separation on synthetic tones at two pitches, and that a
single-pitch recording is not split.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np

#: Human speech fundamental frequency range used for the search.
MIN_HZ = 70.0
MAX_HZ = 320.0
#: Frame length for the autocorrelation. 40 ms at 16 kHz is ~3 periods of a 75 Hz voice.
FRAME_SECONDS = 0.04
#: Below this normalised autocorrelation peak the frame is unvoiced (silence, fricatives, noise).
VOICING_THRESHOLD = 0.35
#: Western gender-neutral default when nothing else is known.
DEFAULT_SPEAKER = "SPK_1"
#: Two medians closer than this are not evidence of two speakers.
SEPARATION_RATIO = 1.25


def estimate_pitch(samples: np.ndarray, rate: int) -> float | None:
    """Median fundamental frequency of the voiced frames, or `None` when no frame is voiced."""
    samples = np.asarray(samples, dtype=np.float64)
    if samples.size < int(rate * FRAME_SECONDS):
        return None
    window = int(rate * FRAME_SECONDS)
    hop = window // 2
    windowed = samples - samples.mean()
    min_lag = max(2, int(rate / MAX_HZ))
    max_lag = min(window - 1, int(rate / MIN_HZ))
    if max_lag <= min_lag:
        return None
    estimates: list[float] = []
    for start in range(0, windowed.size - window, hop):
        frame = windowed[start : start + window]
        energy = float(np.dot(frame, frame))
        if energy <= 1e-9:
            continue
        correlation = np.correlate(frame, frame, mode="full")[window - 1 :]
        if correlation[0] <= 0:
            continue
        correlation = correlation / correlation[0]
        band = correlation[min_lag:max_lag]
        if band.size == 0:
            continue
        best = int(np.argmax(band)) + min_lag
        if correlation[best] < VOICING_THRESHOLD:
            continue
        estimates.append(rate / best)
    if not estimates:
        return None
    return float(np.median(estimates))


@dataclass(frozen=True)
class Attribution:
    """What the attributor decided, in a shape an evidence record can quote verbatim."""

    labels: tuple[str, ...]
    pitches: tuple[float | None, ...]
    speakers: int
    method: str
    separation_ratio: float | None
    reason: str

    def as_dict(self) -> dict[str, object]:
        return {
            "labels": list(self.labels),
            "pitches_hz": [None if value is None else round(value, 1) for value in self.pitches],
            "speakers": self.speakers,
            "method": self.method,
            "separation_ratio": None if self.separation_ratio is None else round(self.separation_ratio, 3),
            "reason": self.reason,
        }


def _two_means(values: list[float], *, iterations: int = 25) -> tuple[list[float], list[float]]:
    """Split 1-D values into two clusters, seeded at the extremes.

    Lloyd's algorithm, not a median split: with three segments (two from one speaker, one from the other) a
    median split produces a singleton and a pair *only* by luck of ordering, while the extreme seed is exactly
    the "two voices, one of them heard once" case a support call produces.
    """
    if len(values) < 2:
        return values, []
    low = min(values)
    high = max(values)
    if high - low < 1e-6:
        return values, []
    for _ in range(iterations):
        midpoint = (low + high) / 2
        lower = [value for value in values if value < midpoint]
        upper = [value for value in values if value >= midpoint]
        if not lower or not upper:
            return [], []
        new_low = float(np.mean(lower))
        new_high = float(np.mean(upper))
        if abs(new_low - low) < 1e-9 and abs(new_high - high) < 1e-9:
            break
        low, high = new_low, new_high
    midpoint = (low + high) / 2
    return [value for value in values if value < midpoint], [value for value in values if value >= midpoint]


def attribute(
    spans: list[tuple[float, float]],
    samples: np.ndarray,
    rate: int,
    *,
    labels: tuple[str, str] = ("SPK_1", "SPK_2"),
) -> Attribution:
    """Label each `(start_seconds, end_seconds)` span with a speaker.

    Two speakers are used only when the pitch medians of the two clusters differ by more than
    `SEPARATION_RATIO`; otherwise every span gets the first label and the record says why.
    """
    samples = np.asarray(samples, dtype=np.float64)
    pitches: list[float | None] = []
    for start, end in spans:
        begin = max(0, int(round(start * rate)))
        finish = min(samples.size, int(round(end * rate)))
        pitches.append(estimate_pitch(samples[begin:finish], rate) if finish > begin else None)
    timed = [value for value in pitches if value is not None]
    if len(timed) < 2:
        return Attribution(
            labels=tuple([labels[0]] * len(spans)),
            pitches=tuple(pitches),
            speakers=1,
            method="pitch-autocorrelation",
            separation_ratio=None,
            reason="fewer than two pitch estimates; a single voice is the only defensible answer",
        )

    low_values, high_values = _two_means(timed)
    if not low_values or not high_values:
        return Attribution(
            labels=tuple([labels[0]] * len(spans)),
            pitches=tuple(pitches),
            speakers=1,
            method="pitch-autocorrelation",
            separation_ratio=None,
            reason="the pitch estimates do not form two groups; attributing two speakers would be a guess",
        )
    low_mean = float(np.mean(low_values))
    high_mean = float(np.mean(high_values))
    ratio = high_mean / low_mean if low_mean else math.inf
    if ratio < SEPARATION_RATIO:
        return Attribution(
            labels=tuple([labels[0]] * len(spans)),
            pitches=tuple(pitches),
            speakers=1,
            method="pitch-autocorrelation",
            separation_ratio=ratio,
            reason=f"pitch medians differ by only {ratio:.2f}x; one speaker",
        )
    midpoint = (low_mean + high_mean) / 2
    assigned = tuple(
        labels[1] if value is not None and value >= midpoint else labels[0] for value in pitches
    )
    # A span with no pitch estimate inherits the majority label rather than inventing a third speaker.
    if None in pitches:
        majority = labels[0] if assigned.count(labels[0]) >= assigned.count(labels[1]) else labels[1]
        assigned = tuple(
            majority if value is None else label for value, label in zip(pitches, assigned, strict=True)
        )
    return Attribution(
        labels=assigned,
        pitches=tuple(pitches),
        speakers=2,
        method="pitch-autocorrelation-2means",
        separation_ratio=ratio,
        reason=f"two pitch groups separated by {ratio:.2f}x",
    )


def attribute_audio(path: Path, spans: list[tuple[float, float]]) -> Attribution:
    """Convenience wrapper: decode the file at its own rate and attribute the spans."""
    from ..asr.providers.audio_io import read_samples

    samples, rate = read_samples(path)
    return attribute(spans, samples, rate)
