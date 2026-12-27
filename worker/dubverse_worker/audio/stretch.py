"""Pitch-preserving time-scale modification (WSOLA) with a hard bound and an honest quality measure.

A dubbed line has to fit a slot the original speaker already filled. Three ways to make it fit, in the
order this engine prefers them:

1. **re-translate** to a shorter (or longer) line — the only option that keeps the audio untouched, so the
   alignment planner asks for it first (`align.py`);
2. **time-stretch** within a bound — this module — because a few percent of change is inaudible while a
   re-synthesis costs a provider call and changes the voice;
3. **mismatch** — report it. Past roughly a quarter of the original duration, WSOLA starts to sound
   metallic and the honest answer is that the translation, not the audio, needs to change.

WSOLA is used instead of a phase vocoder because speech survives it better: it copies real waveform
periods from the input instead of re-synthesising phases, so pitch and formants are preserved exactly and
there is no "phasiness". The cost is that frames must be found by correlation, which is why the search
window here is bounded (`tolerance_ms`) and the whole operation is bounded again by `MAX_RATE`.

`stretch_quality()` exists so a report can say *how much* damage a stretch did: it compares syllable-rate
energy envelopes before and after, which is where smearing shows up first.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .spectral import EPS, as_mono, fade_edges, hann

#: Anything past this is a translation problem, not an audio problem. Sourced from listening tests in the
#: dubbing industry: ±25 % is where time-stretch stops being transparent on consonants.
MAX_RATE = 1.25
MIN_RATE = 0.80


@dataclass(frozen=True)
class StretchResult:
    """The stretched signal plus what had to be done to it."""

    samples: np.ndarray
    rate: float
    applied: bool
    bounded: bool
    input_ms: float
    output_ms: float

    def as_dict(self) -> dict:
        return {
            "rate": round(self.rate, 4),
            "applied": self.applied,
            "bounded": self.bounded,
            "input_ms": round(self.input_ms, 1),
            "output_ms": round(self.output_ms, 1),
        }


def _best_offset(
    signal: np.ndarray,
    target: np.ndarray,
    centre: int,
    tolerance: int,
) -> int:
    """Offset near `centre` whose frame best matches `target` (normalised cross-correlation)."""
    start = max(0, centre - tolerance)
    stop = min(signal.size - target.size, centre + tolerance)
    if stop <= start:
        return max(0, min(centre, signal.size - target.size))
    best_offset, best_score = start, -np.inf
    target_energy = float(np.dot(target, target)) + EPS
    for offset in range(start, stop + 1):
        window = signal[offset : offset + target.size]
        if window.size < target.size:
            break
        score = float(np.dot(window, target)) / math.sqrt(
            (float(np.dot(window, window)) + EPS) * target_energy
        )
        if score > best_score:
            best_score, best_offset = score, offset
    return best_offset


def time_stretch(
    samples: np.ndarray,
    sample_rate: int,
    rate: float,
    *,
    frame_ms: float = 40.0,
    tolerance_ms: float = 7.0,
) -> StretchResult:
    """Change duration by `rate` (2.0 = twice as fast, half as long) without changing pitch.

    Returns the signal, and `bounded=True` when `rate` had to be clamped to [MIN_RATE, MAX_RATE].
    """
    x = as_mono(samples)
    if x.size == 0 or abs(rate - 1.0) < 1e-6:
        return StretchResult(np.array(x, copy=True), 1.0, False, False,
                             x.size * 1000.0 / sample_rate, x.size * 1000.0 / sample_rate)
    bounded = False
    if rate > MAX_RATE:
        rate, bounded = MAX_RATE, True
    elif rate < MIN_RATE:
        rate, bounded = MIN_RATE, True

    frame = max(64, int(round(frame_ms * sample_rate / 1000.0)) // 2 * 2)
    hop_out = frame // 2
    hop_in = hop_out * rate
    tolerance = max(1, int(round(tolerance_ms * sample_rate / 1000.0)))
    window = hann(frame)
    expected_out = max(frame, int(round(x.size / rate)) + frame)
    out = np.zeros(expected_out + frame)
    norm = np.zeros_like(out)

    prev_end = 0.0
    index = 0
    while True:
        out_start = int(round(index * hop_out))
        if out_start + frame > out.size:
            break
        nominal = int(round(index * hop_in))
        if nominal + frame >= x.size:
            break
        # The "natural continuation" of the previous frame: what the ear expects to hear next.
        if index == 0:
            chosen = nominal
        else:
            target_start = int(round(prev_end))
            target = x[target_start : target_start + hop_out]
            chosen = nominal if target.size < hop_out else _best_offset(x, target, nominal, tolerance)
        segment = x[chosen : chosen + frame]
        if segment.size < frame:
            segment = np.pad(segment, (0, frame - segment.size))
        out[out_start : out_start + frame] += segment * window
        norm[out_start : out_start + frame] += window
        prev_end = chosen + hop_out
        index += 1

    valid = norm > 1e-6
    out[valid] /= norm[valid]
    target_length = max(1, int(round(x.size / rate)))
    if out.size < target_length:
        out = np.pad(out, (0, target_length - out.size))
    out = out[:target_length]
    out = fade_edges(out, sample_rate, ms=3.0)
    return StretchResult(
        samples=out,
        rate=float(rate),
        applied=True,
        bounded=bounded,
        input_ms=x.size * 1000.0 / sample_rate,
        output_ms=out.size * 1000.0 / sample_rate,
    )


def fit_to_duration(
    samples: np.ndarray,
    sample_rate: int,
    target_samples: int,
    *,
    max_rate: float = MAX_RATE,
    min_rate: float = MIN_RATE,
    tolerance_ratio: float = 0.02,
) -> StretchResult:
    """Fit `samples` into `target_samples`, stretching at most `max_rate`.

    Inside `tolerance_ratio` the clip is accepted as-is (a 2 % difference is under 15 ms on a 750 ms line
    and inaudible); beyond the bound it is stretched as far as allowed and `bounded=True` says the fit is
    still wrong, so the caller must re-translate or report.
    """
    x = as_mono(samples)
    if target_samples <= 0 or x.size == 0:
        return StretchResult(np.array(x, copy=True), 1.0, False, False,
                             x.size * 1000.0 / sample_rate, x.size * 1000.0 / sample_rate)
    ratio = x.size / float(target_samples)
    if abs(ratio - 1.0) <= tolerance_ratio:
        return StretchResult(np.array(x, copy=True), 1.0, False, False,
                             x.size * 1000.0 / sample_rate, x.size * 1000.0 / sample_rate)
    bounded = ratio > max_rate or ratio < min_rate
    rate = float(np.clip(ratio, min_rate, max_rate))
    result = time_stretch(x, sample_rate, rate)
    out = result.samples
    # Land on the exact slot: pad with silence, or trim the tail. Never leave a stray click.
    if out.size < target_samples:
        out = np.pad(out, (0, target_samples - out.size))
    else:
        out = fade_edges(out[:target_samples], sample_rate, ms=4.0)
    return StretchResult(
        samples=out,
        rate=result.rate,
        applied=True,
        bounded=bounded,
        input_ms=x.size * 1000.0 / sample_rate,
        output_ms=out.size * 1000.0 / sample_rate,
    )


def _envelope(samples: np.ndarray, sample_rate: int, frame_ms: float = 10.0) -> np.ndarray:
    frame = max(1, int(sample_rate * frame_ms / 1000.0))
    count = max(1, samples.size // frame)
    usable = samples[: count * frame].reshape(count, frame)
    return np.sqrt(np.mean(np.square(usable), axis=1))


def _pool(envelope: np.ndarray, bins: int) -> np.ndarray:
    """Average-pool an envelope to `bins` values (time normalisation, not resampling)."""
    if envelope.size == 0:
        return envelope
    bins = max(1, min(bins, envelope.size))
    edges = np.linspace(0, envelope.size, bins + 1).astype(int)
    return np.array([float(np.mean(envelope[edges[i] : max(edges[i] + 1, edges[i + 1])])) for i in range(bins)])


def stretch_quality(reference: np.ndarray, stretched: np.ndarray, sample_rate: int) -> dict:
    """How much a stretch damaged the signal, as envelope correlation and modulation loss.

    Reported rather than thresholded by itself: `align.py` decides whether to accept a stretch, this
    function only tells the report what it cost. A WSOLA stretch that found good waveform matches keeps
    envelope correlation above ~0.95; one that is fighting a mismatched slot drops into the 0.8s.
    """
    a, b = as_mono(reference), as_mono(stretched)
    if a.size == 0 or b.size == 0:
        return {"envelope_correlation": 0.0, "modulation_ratio": 0.0, "resampled": True}
    # Both envelopes are pooled into a fixed number of bins first. Comparing them frame-by-frame would
    # penalise a stretch purely for being shorter, which is not damage; pooling asks the question that
    # matters — does the *pattern* of loud and quiet survive, at its new duration?
    a_env = _pool(_envelope(a, sample_rate), 200)
    b_env = _pool(_envelope(b, sample_rate), 200)
    n = min(a_env.size, b_env.size)
    a_env, b_env = a_env[:n], b_env[:n]
    # Best correlation over a +/-10 % lag: a stretch legitimately moves envelope features in time, and a
    # zero-lag comparison would call that damage. The *shape* surviving at some offset is what matters.
    correlation = 0.0
    lags = max(1, n // 10)
    for lag in range(-lags, lags + 1):
        if lag >= 0:
            left, right = a_env[: n - lag] if lag else a_env, b_env[lag:]
        else:
            left, right = a_env[-lag:], b_env[: n + lag]
        if left.size < 8:
            continue
        # Mean-centred (a Pearson correlation): envelopes are all-positive, so a plain cosine would score an
        # unrelated signal at ~0.75 just for having the same average level.
        left = left - left.mean()
        right = right - right.mean()
        denominator = math.sqrt(float(np.dot(left, left)) * float(np.dot(right, right))) + EPS
        correlation = max(correlation, float(np.dot(left, right)) / denominator)
    # Modulation depth in the 2-8 Hz syllable band: the first thing a phase-vocoder stretch smears.
    def modulation(env: np.ndarray) -> float:
        if env.size < 4:
            return 0.0
        spectrum = np.abs(np.fft.rfft(env - env.mean()))
        freqs = np.fft.rfftfreq(env.size, d=0.01)
        band = (freqs >= 2.0) & (freqs <= 8.0)
        return float(np.sum(spectrum[band]) / (np.sum(spectrum) + EPS))

    return {
        "envelope_correlation": round(correlation, 4),
        "modulation_ratio": round(modulation(b_env) / (modulation(a_env) + EPS), 4),
    }


__all__ = [
    "MAX_RATE",
    "MIN_RATE",
    "StretchResult",
    "fit_to_duration",
    "stretch_quality",
    "time_stretch",
]
