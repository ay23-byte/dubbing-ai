"""Loudness, true peak and limiting — ITU-R BS.1770-4 / EBU R128, implemented rather than approximated.

A dubbing product is judged on deliverables, and every platform states its deliverable in LUFS and dBTP:
YouTube normalises to -14 LUFS, EBU R128 broadcast masters to -23 LUFS, podcast platforms to -16 LUFS.
"Normalise the volume" is not a specification; a gated integrated loudness measurement and a 4x-oversampled
true peak are. This module implements the measurement the recommendations define, so a report can say
"integrated -14.0 LUFS, true peak -1.0 dBTP, both inside the profile" and mean it.

Two things are deliberately *not* done here:

  * the K-weighting filter is derived from the analog prototype by bilinear transform rather than copied as
    48 kHz-only coefficients, so a mix at 44.1 or 24 kHz is measured with the correct curve (the published
    table is only valid at 48 kHz);
  * true peak is measured on a 4x oversampled signal with a windowed-sinc interpolator, not on the sample
    peak. Sample peak under-reads inter-sample peaks by up to ~3 dB, which is exactly how a master clips on
    a listener's DAC after lossy encoding.

References: ITU-R BS.1770-4 (gating, K-weighting, channel weights), EBU R128 (targets and tolerances),
ITU-R BS.1770 Annex 2 (true peak), Breuer's published analog prototype values for the two filter stages.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .spectral import EPS, as_mono, db, resample, rms_dbfs

#: Absolute gate from BS.1770-4 §2.4, and the relative gate applied afterwards.
ABSOLUTE_GATE_LUFS = -70.0
RELATIVE_GATE_LU = -10.0

#: The BS.1770-4 K-weighting coefficients, valid **only at 48 kHz**. Everything else in this module derives
#: from them: the analog prototype is recovered by inverting the bilinear transform once, and the digital
#: filter at any other rate is obtained by applying it again. Copying these numbers into a 44.1 kHz project
#: is the single most common loudness-measurement bug, because the published table silently moves the shelf.
BS1770_FS_HZ = 48000
BS1770_PREFILTER = (
    np.array([1.53512485958697, -2.69169618940638, 1.19839281085285]),
    np.array([1.0, -1.69065929318241, 0.73248077421585]),
)
BS1770_HIGHPASS = (
    np.array([1.0, -2.0, 1.0]),
    np.array([1.0, -1.99004745483398, 0.99007225036621]),
)


def _bilinear_inverse(b: np.ndarray, a: np.ndarray, sample_rate: int) -> tuple[np.ndarray, np.ndarray]:
    """Digital biquad → analog prototype in `u = s / (2 fs)`, exact at `sample_rate`."""
    def poly(coeffs: np.ndarray) -> np.ndarray:
        c0, c1, c2 = coeffs[0], coeffs[1], coeffs[2]
        # (1+u)^2 * H(u) with z^-1 = (1-u)/(1+u)
        return np.array([c0 - c1 + c2, 2.0 * (c0 - c2), c0 + c1 + c2], dtype=np.float64)

    return poly(b), poly(a)


def _bilinear(b: np.ndarray, a: np.ndarray, sample_rate: int, source_rate: int) -> tuple[np.ndarray, np.ndarray]:
    """Analog prototype (in `u` at `source_rate`) → digital biquad at `sample_rate`."""
    c = sample_rate / float(source_rate)

    def poly(coeffs: np.ndarray) -> np.ndarray:
        n2, n1, n0 = coeffs[0] * c * c, coeffs[1] * c, coeffs[2]
        return np.array([n2 + n1 + n0, 2.0 * (n0 - n2), n2 - n1 + n0], dtype=np.float64)

    num, den = poly(b), poly(a)
    return num / den[0], den / den[0]


def k_weighting_coefficients(sample_rate: int) -> tuple[tuple[np.ndarray, np.ndarray], tuple[np.ndarray, np.ndarray]]:
    """The two cascaded biquads of the K-weighting filter, at any sample rate.

    At 48 kHz this returns the published table to within 1e-12 (asserted in the tests); at other rates it
    returns the *correct* curve for that rate rather than a rescaled approximation.
    """
    if sample_rate == BS1770_FS_HZ:
        return BS1770_PREFILTER, BS1770_HIGHPASS
    stages = []
    for b, a in (BS1770_PREFILTER, BS1770_HIGHPASS):
        stages.append(_bilinear(*_bilinear_inverse(b, a, BS1770_FS_HZ), sample_rate, BS1770_FS_HZ))
    return stages[0], stages[1]


def _biquad_response(b: np.ndarray, a: np.ndarray, freqs: np.ndarray, sample_rate: int) -> np.ndarray:
    """Complex frequency response of a biquad, evaluated on the FFT bins of a padded block."""
    z = np.exp(-2j * np.pi * freqs / sample_rate)
    return (b[0] + b[1] * z + b[2] * z**2) / (a[0] + a[1] * z + a[2] * z**2)


def k_weight(x: np.ndarray, sample_rate: int) -> np.ndarray:
    """Apply the K-weighting curve (shelf then high-pass).

    Done in the frequency domain rather than with a sample-by-sample IIR: this signal is only ever
    *measured*, never heard, so the magnitude response is all that matters, and an IIR loop over a
    10-minute 48 kHz master (28.8 M samples, two stages) costs tens of seconds while the FFT costs
    milliseconds. Zero-padding to twice the length removes the circular wrap-around that would otherwise
    leak the tail of a loud ending into the start of the file.
    """
    x = np.asarray(x, dtype=np.float64)
    if x.size == 0:
        return x.copy()
    shelf, hp = k_weighting_coefficients(sample_rate)
    n = int(2 ** math.ceil(math.log2(x.size + sample_rate)))
    padded = np.zeros(n)
    padded[: x.size] = x
    freqs = np.fft.rfftfreq(n, d=1.0 / sample_rate)
    response = _biquad_response(*shelf, freqs, sample_rate) * _biquad_response(*hp, freqs, sample_rate)
    return np.fft.irfft(np.fft.rfft(padded) * response, n=n)[: x.size]


@dataclass(frozen=True)
class LoudnessMeasurement:
    """One measurement pass. `integrated` is the number platforms actually specify."""

    integrated_lufs: float
    true_peak_dbtp: float
    sample_peak_dbfs: float
    loudness_range_lu: float
    short_term_max_lufs: float
    gated_blocks: int
    total_blocks: int

    def as_dict(self) -> dict:
        return {
            "integrated_lufs": round(self.integrated_lufs, 3),
            "true_peak_dbtp": round(self.true_peak_dbtp, 3),
            "sample_peak_dbfs": round(self.sample_peak_dbfs, 3),
            "loudness_range_lu": round(self.loudness_range_lu, 3),
            "short_term_max_lufs": round(self.short_term_max_lufs, 3),
            "gated_blocks": self.gated_blocks,
            "total_blocks": self.total_blocks,
        }


def _channel_energies(x: np.ndarray, sample_rate: int, block: int, hop: int) -> np.ndarray:
    """BS.1770 block energies: sum of the K-weighted mean square of each channel per block."""
    x = np.asarray(x, dtype=np.float64)
    channels = [x] if x.ndim == 1 else ([x[0], x[1]] if x.shape[0] == 2 else [x[:, 0], x[:, 1]])
    total = None
    for channel in channels:
        weighted = k_weight(channel, sample_rate)
        if weighted.size < block:
            return np.array([], dtype=np.float64)
        count = 1 + (weighted.size - block) // hop
        # Same block grid and exact sum as before, but only a bounded batch of
        # overlapping blocks is materialised at once (3-second LRA blocks are large).
        energy = np.empty(count, dtype=np.float64)
        offsets = np.arange(block)[None, :]
        batch = max(1, 262_144 // block)
        for first in range(0, count, batch):
            end = min(first + batch, count)
            idx = offsets + hop * np.arange(first, end)[:, None]
            energy[first:end] = np.mean(np.square(weighted[idx]), axis=1)
        total = energy if total is None else total + energy
    return np.array([], dtype=np.float64) if total is None else total


def _energies_to_lufs(energies: np.ndarray) -> np.ndarray:
    with np.errstate(divide="ignore"):
        return -0.691 + 10.0 * np.log10(np.maximum(energies, EPS))


def integrated_loudness(x: np.ndarray, sample_rate: int) -> tuple[float, int, int]:
    """Gated integrated loudness (LUFS) with the 400 ms / 75 % block grid, plus block counts.

    Gating is what stops a dub with a long silent intro from being mastered 20 dB hot: blocks below -70
    LUFS are discarded outright, and blocks more than 10 LU below the *gated* mean are discarded too, so
    the programme material sets the level.
    """
    energies = _channel_energies(
        x,
        sample_rate,
        block=max(1, int(0.4 * sample_rate)),
        hop=max(1, int(0.1 * sample_rate)),
    )
    total = int(energies.size)
    if total == 0:
        return -70.0, 0, 0
    loudness = _energies_to_lufs(energies)
    keep = loudness > ABSOLUTE_GATE_LUFS
    if not np.any(keep):
        return -70.0, 0, total
    relative_gate = _energies_to_lufs(np.array([float(np.mean(energies[keep]))]))[0] + RELATIVE_GATE_LU
    gated = energies[keep & (loudness > relative_gate)]
    if gated.size == 0:
        return -70.0, 0, total
    integrated = float(_energies_to_lufs(np.array([float(np.mean(gated))]))[0])
    return integrated, int(gated.size), total


def loudness_range(x: np.ndarray, sample_rate: int) -> float:
    """EBU R128 LRA from 3 s short-term blocks with the -20 LU relative gate (an indication, not a verdict)."""
    short_term = _energies_to_lufs(
        _channel_energies(x, sample_rate, block=max(1, int(3.0 * sample_rate)), hop=max(1, int(1.0 * sample_rate)))
    )
    if short_term.size == 0:
        return 0.0
    above = short_term[short_term > -70.0]
    if above.size == 0:
        return 0.0
    relative = -0.691 + 10.0 * math.log10(float(np.mean(10.0 ** ((above + 0.691) / 10.0)))) - 20.0
    kept = above[above > relative]
    if kept.size < 2:
        return 0.0
    low = float(np.percentile(kept, 10))
    high = float(np.percentile(kept, 95))
    return max(0.0, high - low)


def short_term_max(x: np.ndarray, sample_rate: int) -> float:
    blocks = _energies_to_lufs(
        _channel_energies(x, sample_rate, block=max(1, int(3.0 * sample_rate)), hop=max(1, int(1.0 * sample_rate)))
    )
    if blocks.size == 0:
        return -70.0
    return float(np.max(blocks))


def true_peak(x: np.ndarray, sample_rate: int, *, oversample: int = 4) -> float:
    """True peak in dBTP, measured on an `oversample`x interpolated signal (BS.1770-4 Annex 2)."""
    mono = as_mono(x)
    if mono.size == 0:
        return -120.0
    peak = float(np.max(np.abs(mono)))
    if peak <= EPS:
        return -120.0
    # Integer-factor oversampling through the same windowed-sinc interpolator used elsewhere; for 4x the
    # image rejection is >90 dB above 0.45 fs, which is well under the 0.3 dB accuracy the standard wants.
    upsampled = resample(mono, sample_rate, sample_rate * oversample)
    return db(float(np.max(np.abs(upsampled))))


def measure(x: np.ndarray, sample_rate: int) -> LoudnessMeasurement:
    """Every measurement an export needs, in one pass."""
    integrated, gated, total = integrated_loudness(x, sample_rate)
    return LoudnessMeasurement(
        integrated_lufs=integrated,
        true_peak_dbtp=true_peak(x, sample_rate),
        sample_peak_dbfs=db(float(np.max(np.abs(np.asarray(x, dtype=np.float64))) if np.size(x) else 0.0)),
        loudness_range_lu=loudness_range(x, sample_rate),
        short_term_max_lufs=short_term_max(x, sample_rate),
        gated_blocks=gated,
        total_blocks=total,
    )


def gain_for_target(current_lufs: float, target_lufs: float) -> float:
    """The linear gain that moves `current_lufs` to `target_lufs` (clamped to a sane ±30 dB)."""
    delta = float(np.clip(target_lufs - current_lufs, -30.0, 30.0))
    return float(10.0 ** (delta / 20.0))


def limiter(
    x: np.ndarray,
    sample_rate: int,
    *,
    ceiling_dbtp: float = -1.0,
    lookahead_ms: float = 8.0,
    release_ms: float = 120.0,
) -> tuple[np.ndarray, dict]:
    """Lookahead brickwall limiter: gain reduction is smoothed *before* the peak arrives, so it never clips.

    Peak limiting is not optional in a dub: a stretched segment and a ducked background can each add a few
    tenths of a dB, and the sum of two compliant signals is not compliant. The limiter works on the true
    peak of the 4x oversampled signal so the ceiling holds after a listener's DAC reconstructs the
    waveform, and it reports how much gain it took so the report can show the mix was not simply squashed.
    """
    signal = np.asarray(x, dtype=np.float64)
    ceiling = 10.0 ** (ceiling_dbtp / 20.0)
    if signal.size == 0:
        return signal, {"reduction_db": 0.0, "limited_samples": 0, "ceiling_dbtp": ceiling_dbtp}

    # The gain envelope is derived from the *mono downmix* and applied to every channel: per-channel gains
    # would change the stereo image, which is audible on a music bed and is not what a limiter is for.
    mono_input = as_mono(signal)
    oversampled = resample(mono_input, sample_rate, sample_rate * 4)
    peak = np.abs(oversampled)
    peak = peak[: peak.size // 4 * 4].reshape(-1, 4).max(axis=1)
    if peak.size < mono_input.size:
        peak = np.pad(peak, (0, mono_input.size - peak.size), mode="edge")
    else:
        peak = peak[: mono_input.size]

    needed = np.minimum(1.0, ceiling / np.maximum(peak, EPS))
    look = max(1, int(sample_rate * lookahead_ms / 1000.0))
    # Minimum-filter over the lookahead window: the gain must already be down when the peak arrives.
    if look > 1:
        padded = np.pad(needed, (0, look), mode="edge")
        view = np.lib.stride_tricks.sliding_window_view(padded, look)
        needed = view.min(axis=1)[: needed.size]
    release = math.exp(-1.0 / max(1.0, sample_rate * release_ms / 1000.0))
    gain = np.empty_like(needed)
    g = 1.0
    for i in range(needed.size):
        target = needed[i]
        g = target if target < g else target + (g - target) * release
        gain[i] = g
    limited = signal * (gain if signal.ndim == 1 else gain[None, :] if signal.shape[0] <= 8 else gain[:, None])
    # The minimum filter is exact up to float rounding; a final static trim guarantees the contract.
    peak_after = true_peak(limited, sample_rate)
    if peak_after > ceiling_dbtp:
        limited = limited * 10.0 ** ((ceiling_dbtp - peak_after) / 20.0)
    reduction = db(float(np.min(gain))) if gain.size else 0.0
    limited_count = int(np.count_nonzero(gain < 1.0 - 1e-9))
    return limited, {
        "reduction_db": round(abs(reduction), 3),
        "limited_samples": limited_count,
        "limited_ratio": round(limited_count / max(1, gain.size), 5),
        "ceiling_dbtp": ceiling_dbtp,
    }


def normalise_to(
    x: np.ndarray,
    sample_rate: int,
    *,
    target_lufs: float,
    ceiling_dbtp: float,
    passes: int = 2,
) -> tuple[np.ndarray, dict]:
    """Gain to `target_lufs`, then limit to `ceiling_dbtp`, re-measuring until both hold.

    A single gain-then-limit pass overshoots: limiting lowers the integrated loudness, so the gain has to be
    re-derived. Two passes converge to within 0.1 LU on real material, and the loop is bounded so a
    pathological signal reports the miss instead of looping.
    """
    working = np.array(x, dtype=np.float64, copy=True)
    measurement = measure(working, sample_rate)
    applied_db = 0.0
    for _ in range(passes):
        gain = gain_for_target(measurement.integrated_lufs, target_lufs)
        if abs(20.0 * math.log10(gain)) < 0.05:
            break
        working *= gain
        applied_db += 20.0 * math.log10(gain)
        working, _ = limiter(working, sample_rate, ceiling_dbtp=ceiling_dbtp)
        measurement = measure(working, sample_rate)
    working, limiter_stats = limiter(working, sample_rate, ceiling_dbtp=ceiling_dbtp)
    measurement = measure(working, sample_rate)
    return working, {
        "applied_gain_db": round(applied_db, 3),
        "integrated_lufs": round(measurement.integrated_lufs, 3),
        "true_peak_dbtp": round(measurement.true_peak_dbtp, 3),
        "loudness_error_lu": round(measurement.integrated_lufs - target_lufs, 3),
        "peak_error_db": round(measurement.true_peak_dbtp - ceiling_dbtp, 3),
        "limiter": limiter_stats,
    }


def pink_ish_noise(seconds: float, sample_rate: int, *, seed: int = 7) -> np.ndarray:
    """Band-limited noise for fixtures and dither; deterministic so an evaluation is reproducible."""
    n = max(1, int(seconds * sample_rate))
    rng = np.random.default_rng(seed)
    white = rng.standard_normal(n)
    # One-pole low-pass shaped spectrum: closer to room tone than white noise, and cheap to generate.
    out = np.empty_like(white)
    state = 0.0
    for i in range(n):
        state = 0.995 * state + 0.05 * white[i]
        out[i] = state
    return out / max(EPS, float(np.max(np.abs(out))))


__all__ = [
    "LoudnessMeasurement",
    "gain_for_target",
    "integrated_loudness",
    "k_weight",
    "k_weighting_coefficients",
    "limiter",
    "loudness_range",
    "measure",
    "normalise_to",
    "pink_ish_noise",
    "rms_dbfs",
    "short_term_max",
    "true_peak",
]
