"""Audio measurement and WAV I/O.

Every number the engine reports about a clip is computed here, from the samples: peak, RMS, the share of
samples at or above full scale (clipping), the share below the silence floor, DC offset, and the SHA-256 of
the exact bytes written. Nothing is estimated from the text or copied from a provider's metadata — a
synthesiser that returns "success" while emitting a silent buffer has to be caught by looking at the buffer.

WAV is written as 16-bit PCM mono at the provider's native rate, because that is what an editor and a
dubbing mux both accept without a lossy intermediate. The same bytes are what the object store receives and
what the QA stage re-reads, so the checksum in the database identifies the audio a reviewer heard.
"""

from __future__ import annotations

import hashlib
import io
import wave
from dataclasses import dataclass

import numpy as np

#: Silence floor. -45 dBFS is below speech but above the noise floor of an 8-bit quantised model.
SILENCE_FLOOR = 10 ** (-45 / 20.0)

#: A sample at or above this magnitude is treated as clipped.
CLIP_LEVEL = 0.999


@dataclass(frozen=True)
class AudioStats:
    samples: int
    sample_rate: int
    duration_ms: int
    peak: float
    rms: float
    clipping_ratio: float
    silence_ratio: float
    dc_offset: float

    @property
    def clipped(self) -> bool:
        return self.clipping_ratio > 0.0

    @property
    def duration_s(self) -> float:
        """Duration in seconds, exactly as recorded: never re-derived from a different rounding."""
        return self.duration_ms / 1000.0

    @property
    def silent(self) -> bool:
        return self.rms < SILENCE_FLOOR or self.silence_ratio > 0.98

    def to_dict(self) -> dict[str, float | int]:
        return {
            "samples": self.samples,
            "sample_rate": self.sample_rate,
            "duration_ms": self.duration_ms,
            "peak": round(self.peak, 5),
            "rms": round(self.rms, 5),
            "clipping_ratio": round(self.clipping_ratio, 6),
            "silence_ratio": round(self.silence_ratio, 6),
            "dc_offset": round(self.dc_offset, 6),
        }


def as_float(samples: np.ndarray) -> np.ndarray:
    """Any numeric array → float32 in [-1, 1], without assuming the input is already normalised."""
    array = np.asarray(samples)
    if array.dtype == np.int16:
        array = array.astype(np.float32) / 32768.0
    elif array.dtype == np.int32:
        array = array.astype(np.float32) / 2147483648.0
    else:
        array = array.astype(np.float32)
    if array.ndim > 1:
        array = array.mean(axis=0) if array.shape[0] < array.shape[1] else array.mean(axis=1)
    return array


def measure(samples: np.ndarray, sample_rate: int) -> AudioStats:
    """Measure a clip. An empty buffer has zero duration and is reported as silent, not as an error."""
    audio = as_float(samples)
    count = int(audio.size)
    if count == 0:
        return AudioStats(0, sample_rate, 0, 0.0, 0.0, 0.0, 1.0, 0.0)
    absolute = np.abs(audio)
    return AudioStats(
        samples=count,
        sample_rate=int(sample_rate),
        duration_ms=int(round(count * 1000 / sample_rate)),
        peak=float(absolute.max()),
        rms=float(np.sqrt(np.mean(np.square(audio, dtype=np.float64)))),
        clipping_ratio=float(np.mean(absolute >= CLIP_LEVEL)),
        silence_ratio=float(np.mean(absolute < SILENCE_FLOOR)),
        dc_offset=float(np.mean(audio)),
    )


def to_pcm16(samples: np.ndarray) -> bytes:
    """Float samples → little-endian 16-bit PCM, with hard clipping at full scale."""
    audio = np.clip(as_float(samples), -1.0, 1.0)
    return (audio * 32767.0).astype("<i2").tobytes()


def encode_wav(samples: np.ndarray, sample_rate: int) -> bytes:
    """A complete mono 16-bit WAV file in memory."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(int(sample_rate))
        handle.writeframes(to_pcm16(samples))
    return buffer.getvalue()


def decode_wav(data: bytes) -> tuple[np.ndarray, int]:
    """WAV bytes → float samples and the rate the file actually declares."""
    with wave.open(io.BytesIO(data), "rb") as handle:
        channels = handle.getnchannels()
        width = handle.getsampwidth()
        rate = handle.getframerate()
        frames = handle.readframes(handle.getnframes())
    if width == 2:
        audio = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    elif width == 4:
        audio = np.frombuffer(frames, dtype="<i4").astype(np.float32) / 2147483648.0
    elif width == 1:
        audio = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        raise ValueError(f"unsupported sample width: {width} bytes")
    if channels > 1:
        audio = audio.reshape(-1, channels).mean(axis=1)
    return audio, rate


def decode_pcm16(data: bytes, sample_rate: int) -> tuple[np.ndarray, int]:
    """Raw little-endian 16-bit PCM (what several vendors return for a "pcm" format)."""
    audio = np.frombuffer(data[: len(data) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0
    return audio, sample_rate


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def trim_silence(
    samples: np.ndarray, sample_rate: int, *, threshold: float = SILENCE_FLOOR, pad_ms: int = 20
) -> np.ndarray:
    """Remove leading/trailing silence while keeping a short pad so the first phoneme is not clipped."""
    audio = as_float(samples)
    loud = np.flatnonzero(np.abs(audio) >= threshold)
    if loud.size == 0:
        # Nothing above the floor: there is no speech in here, and returning the buffer would let a silent
        # clip pass as a trimmed one.
        return audio[:0]
    pad = int(sample_rate * pad_ms / 1000)
    start = max(0, int(loud[0]) - pad)
    end = min(audio.size, int(loud[-1]) + pad)
    return audio[start:end]


def resample(samples: np.ndarray, source_rate: int, target_rate: int) -> np.ndarray:
    """Linear resampling. Only used to feed the ASR checker, never to fake a provider's sample rate."""
    audio = as_float(samples)
    if source_rate == target_rate or audio.size == 0:
        return audio
    duration = audio.size / source_rate
    target_count = int(round(duration * target_rate))
    positions = np.linspace(0, audio.size - 1, target_count, dtype=np.float64)
    return np.interp(positions, np.arange(audio.size), audio).astype(np.float32)


def concat(parts: list[np.ndarray]) -> np.ndarray:
    """Join clips, tolerating an empty part."""
    usable = [as_float(part) for part in parts if part is not None and len(part)]
    return np.concatenate(usable) if usable else np.zeros(0, dtype=np.float32)


def silence(duration_ms: int, sample_rate: int) -> np.ndarray:
    return np.zeros(int(round(sample_rate * duration_ms / 1000)), dtype=np.float32)


def apply_fade(samples: np.ndarray, sample_rate: int, *, fade_ms: int = 5) -> np.ndarray:
    """Short fades at both edges: a hard start on a non-zero sample is an audible click."""
    audio = as_float(samples).copy()
    count = int(sample_rate * fade_ms / 1000)
    if count < 2 or audio.size < 2 * count:
        return audio
    ramp = np.linspace(0.0, 1.0, count, dtype=np.float32)
    audio[:count] *= ramp
    audio[-count:] *= ramp[::-1]
    return audio


def write_wav(path: str, samples: np.ndarray, sample_rate: int) -> tuple[str, int]:
    """Write a WAV file and return its checksum and size."""
    data = encode_wav(samples, sample_rate)
    with open(path, "wb") as handle:
        handle.write(data)
    return sha256(data), len(data)
