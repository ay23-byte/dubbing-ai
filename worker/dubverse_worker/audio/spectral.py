"""Audio primitives shared by separation, mixing and mastering.

Only numpy: this worker image does not ship scipy, and every function here is short enough that pulling in
a DSP dependency would cost more (weight, audit surface, licence review) than it saves. Everything operates
on `float64` in the range [-1, 1] unless a docstring says otherwise, and every measurement returns a
`float` in decibels so reports never have to remember which unit a field is in.

The STFT is the axis everything else turns on: separation masks, noise reduction and artifact detection all
work in the time-frequency plane, so it is implemented once, with an explicit window and an explicit
overlap, and the inverse is normalised so that `istft(stft(x)) == x` to numerical precision (see
`test_audio_engine.py::test_stft_round_trip_is_exact`).
"""

from __future__ import annotations

import math

import numpy as np

#: Analysis defaults. 2048 samples at 48 kHz is 42.7 ms — long enough to resolve a 50 Hz harmonic, short
#: enough that a stop consonant is still a distinct frame.
N_FFT = 2048
HOP = 512
EPS = 1e-12


def hann(n: int, *, periodic: bool = True) -> np.ndarray:
    """A Hann window with the periodicity convention the STFT needs (periodic, not symmetric)."""
    if n <= 0:
        raise ValueError("window length must be positive")
    if n == 1:
        return np.ones(1)
    denom = n if periodic else n - 1
    return 0.5 - 0.5 * np.cos(2.0 * np.pi * np.arange(n) / denom)


def as_mono(x: np.ndarray) -> np.ndarray:
    """Downmix to mono, accepting (n,), (2, n) or (n, 2)."""
    x = np.asarray(x, dtype=np.float64)
    if x.ndim == 1:
        return x
    if x.ndim == 2:
        ch_first = x.shape[0] <= 8 and x.shape[0] < x.shape[1]
        return x.mean(axis=0) if ch_first else x.mean(axis=1)
    return x.reshape(-1)


def split_channels(x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Split interleaved-free stereo in either orientation into (left, right); mono is duplicated.

    Both orientations appear in this repository: `tts/audio.py` produces channel-first arrays and PyAV
    hands back channel-last ones. Guessing wrong silently swaps stereo sides, which would invert the side
    channel a separation mask depends on, so the guess is centralised here and tested.
    """
    x = np.asarray(x, dtype=np.float64)
    if x.ndim == 1:
        return x, x.copy()
    if x.shape[0] == 2 and x.shape[0] < x.shape[1]:
        return x[0].copy(), x[1].copy()
    if x.shape[1] == 2:
        return x[:, 0].copy(), x[:, 1].copy()
    mono = as_mono(x)
    return mono, mono.copy()


def stft(
    x: np.ndarray,
    *,
    n_fft: int = N_FFT,
    hop: int = HOP,
    window: np.ndarray | None = None,
    pad: bool = True,
) -> np.ndarray:
    """Short-time Fourier transform → complex array of shape (frames, n_fft // 2 + 1).

    `pad=True` centres the first window on sample 0 (`n_fft // 2` of reflection padding), which keeps frame
    *k* centred on time `k * hop / fs`. Separation masks are later interpolated onto speech timings, so that
    alignment has to hold exactly rather than approximately.
    """
    x = np.asarray(x, dtype=np.float64)
    if x.ndim != 1:
        raise ValueError("stft expects a mono signal")
    win = hann(n_fft) if window is None else np.asarray(window, dtype=np.float64)
    if win.shape != (n_fft,):
        raise ValueError("window length must equal n_fft")
    if pad and x.size:
        half = n_fft // 2
        x = np.concatenate([np.flip(x[:half]), x, np.flip(x[-half:])])
    frames = max(1, 1 + (x.size - n_fft) // hop) if x.size >= n_fft else 1
    # Batch frame materialisation to avoid an unbounded index and window matrix.
    padded = np.zeros(max(x.size, (frames - 1) * hop + n_fft), dtype=np.float64)
    padded[: x.size] = x
    result = np.empty((frames, n_fft // 2 + 1), dtype=np.complex128)
    offsets = np.arange(n_fft)[None, :]
    batch = max(1, 262_144 // n_fft)
    for start in range(0, frames, batch):
        end = min(start + batch, frames)
        idx = offsets + hop * np.arange(start, end)[:, None]
        result[start:end] = np.fft.rfft(padded[idx] * win[None, :], axis=1)
    return result


def istft(
    spec: np.ndarray,
    *,
    n_fft: int = N_FFT,
    hop: int = HOP,
    window: np.ndarray | None = None,
    length: int | None = None,
    padded: bool = True,
) -> np.ndarray:
    """Inverse of `stft`, normalised by the summed squared window so overlap-add is exact."""
    spec = np.asarray(spec)
    win = hann(n_fft) if window is None else np.asarray(window, dtype=np.float64)
    frames = spec.shape[0]
    out = np.zeros((frames - 1) * hop + n_fft, dtype=np.float64)
    norm = np.zeros_like(out)
    squared = win**2
    batch = max(1, 262_144 // n_fft)
    for first in range(0, frames, batch):
        chunk = np.fft.irfft(spec[first:first + batch], n=n_fft, axis=1) * win[None, :]
        for i, frame in enumerate(chunk, start=first):
            start = i * hop
            out[start : start + n_fft] += frame
            norm[start : start + n_fft] += squared
    out = out / np.maximum(norm, 1e-9)
    if padded:
        half = n_fft // 2
        out = out[half : half + length] if length is not None else out[half : out.size - half]
    if length is not None:
        out = np.pad(out, (0, length - out.size)) if out.size < length else out[:length]
    return out


def band_energy_mask(spec: np.ndarray, n_fft: int, sample_rate: int) -> np.ndarray:
    """A soft 1-in-band / 0-out-of-band mask for the telephone/speech band (80 Hz to 8 kHz).

    Not a separation by itself — it is the frequency-domain prior that keeps a separation mask from
    removing the rumble under a voice or the sibilance above it.
    """
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / sample_rate)
    lo, hi = 80.0, min(8000.0, sample_rate / 2.0 * 0.95)
    rise = np.clip((freqs - lo * 0.6) / (lo * 0.4 + EPS), 0.0, 1.0)
    fall = np.clip((hi * 1.25 - freqs) / (hi * 0.25 + EPS), 0.0, 1.0)
    mask = np.clip(rise, 0.0, 1.0) * np.clip(fall, 0.0, 1.0)
    return np.sqrt(mask)[None, :]  # amplitude mask


def moving_median(x: np.ndarray, width: int, axis: int = 0) -> np.ndarray:
    """Running median along `axis` (edge-padded).

    Median filtering is the whole of harmonic/percussive separation: a sustained harmonic survives a
    median across *time*, a transient survives a median across *frequency*. Implementing it directly (a
    strided sort) is slower than a scipy filter but has no dependency and is only run per-frame-block.
    """
    x = np.asarray(x, dtype=np.float64)
    if width < 1 or x.size == 0:
        return np.array(x, copy=True)
    x = np.moveaxis(x, axis, 0)
    width = min(int(width), x.shape[0])
    if width <= 1:
        return np.moveaxis(np.array(x, copy=True), 0, axis)
    pad = width // 2
    padded = np.pad(x, ((pad, pad),) + ((0, 0),) * (x.ndim - 1), mode="edge")
    out = np.empty_like(x)
    # Slice the non-time dimensions so the strided window never materialises in full: a 30 s chunk at
    # 48 kHz is 2813 frames x 1025 bins, and 2813*1025*width float64 windows would be a gigabyte.
    flat = padded.reshape(padded.shape[0], -1)
    result = out.reshape(out.shape[0], -1)
    per_slice = max(1, 8_000_000 // max(1, padded.shape[0] * width))
    for start in range(0, flat.shape[1], per_slice):
        block = flat[:, start : start + per_slice]
        windows = np.lib.stride_tricks.sliding_window_view(block, width, axis=0)
        result[:, start : start + per_slice] = np.median(windows, axis=-1)
    return np.moveaxis(out, 0, axis)


def local_moments(x: np.ndarray, width: int, axis: int = 0) -> tuple[np.ndarray, np.ndarray]:
    """Moving mean and standard deviation along `axis`, computed with cumulative sums (edge-padded).

    A speech signal is *bursty*: within a one-second window a given frequency bin is loud for part of the
    time and near-silent for the rest, which shows up as a large relative standard deviation. A pad, a
    drone or room tone has almost none. That ratio is the cheapest reliable speech/background cue in the
    time-frequency plane, and it needs no learned weights.
    """
    x = np.moveaxis(np.asarray(x, dtype=np.float64), axis, 0)
    width = max(1, min(int(width), x.shape[0]))
    pad = width // 2
    padded = np.pad(x, ((pad, pad),) + ((0, 0),) * (x.ndim - 1), mode="edge")
    flat = padded.reshape(padded.shape[0], -1)
    cumulative = np.cumsum(np.concatenate([np.zeros((1, flat.shape[1])), flat], axis=0), axis=0)
    total = cumulative[width:] - cumulative[:-width]
    mean = (total / width)[: x.shape[0]]
    squares = np.cumsum(
        np.concatenate([np.zeros((1, flat.shape[1])), flat**2], axis=0), axis=0
    )
    second = ((squares[width:] - squares[:-width]) / width)[: x.shape[0]]
    variance = np.maximum(second - mean**2, 0.0)
    shape = x.shape
    return (
        np.moveaxis(mean.reshape(shape), 0, axis),
        np.moveaxis(np.sqrt(variance).reshape(shape), 0, axis),
    )


def db(amplitude: float, floor: float = -120.0) -> float:
    """Amplitude ratio → dB, floored so a silent signal reports -120 dB rather than -inf."""
    value = abs(float(amplitude))
    if value <= EPS:
        return floor
    return max(floor, 20.0 * math.log10(value))


def dbfs(samples: np.ndarray, floor: float = -120.0) -> float:
    """Peak level of a signal in dBFS (full scale = 1.0)."""
    if np.size(samples) == 0:
        return floor
    return db(float(np.max(np.abs(samples))), floor)


def rms_dbfs(samples: np.ndarray, floor: float = -120.0) -> float:
    if np.size(samples) == 0:
        return floor
    value = float(np.sqrt(np.mean(np.square(np.asarray(samples, dtype=np.float64)))))
    return db(value, floor)


def resample(x: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    """Sample-rate conversion by exact band-limited (FFT) interpolation.

    Three callers: 24 kHz synthesised clips entering a 48 kHz mix, a 4x oversampled signal for true-peak
    measurement, and arbitrary rates for loudness measurement at the BS.1770 rate. A windowed-sinc polyphase
    kernel would be the textbook answer, but 48 kHz → 44.1 kHz needs 147 phases and the convolution costs
    minutes per master on this hardware; the FFT version is O(n log n), keeps the amplitude exactly
    (`len_out / len_in` scaling), and its brick-wall edge is *conservative* for a true-peak measurement —
    Gibbs ringing can only report a peak higher than reality, never lower, and the limiter then enforces
    the ceiling it measured. Downsampling zeroes the bins above the lower Nyquist first, so nothing folds
    back into the speech band.
    """
    x = np.asarray(x, dtype=np.float64)
    if src_rate == dst_rate or x.size == 0:
        return np.array(x, dtype=np.float64)
    n_in = x.size
    n_out = max(1, int(round(n_in * float(dst_rate) / float(src_rate))))
    spec = np.fft.rfft(x)
    bins = n_out // 2 + 1
    out_spec = np.zeros(bins, dtype=complex)
    keep = min(spec.size, bins)
    out_spec[:keep] = spec[:keep]
    if spec.size > bins:  # downsampling: fold the discarded upper half's energy nowhere — drop it
        out_spec = out_spec
    out_spec *= n_out / float(n_in)
    return np.fft.irfft(out_spec, n=n_out)


def fade_edges(x: np.ndarray, sample_rate: int, ms: float = 5.0) -> np.ndarray:
    """Raised-cosine fade in/out, so a sliced clip cannot click into a mix."""
    x = np.array(x, dtype=np.float64, copy=True)
    n = min(int(sample_rate * ms / 1000.0), x.size // 2)
    if n <= 0:
        return x
    ramp = 0.5 - 0.5 * np.cos(np.linspace(0.0, np.pi, n))
    x[:n] *= ramp
    x[-n:] *= ramp[::-1]
    return x
