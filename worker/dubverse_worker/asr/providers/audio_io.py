"""Minimal WAV I/O shared by the providers (16-bit PCM mono at 16 kHz).

Deliberately tiny: providers get bytes and a sample rate, nothing else. Slicing happens here so the
chunking logic never has to know a provider's preferred input.
"""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np

from ..types import AsrError

EXPECTED_SAMPLE_RATE = 16_000


def wav_info(path: str | Path) -> tuple[int, int, int]:
    """(channels, sample width, sample rate)."""
    with wave.open(str(path), "rb") as handle:
        return handle.getnchannels(), handle.getsampwidth(), handle.getframerate()


def read_pcm16(path: str | Path) -> tuple[bytes, int]:
    """Raw little-endian int16 PCM plus the sample rate."""
    with wave.open(str(path), "rb") as handle:
        channels = handle.getnchannels()
        width = handle.getsampwidth()
        rate = handle.getframerate()
        frames = handle.readframes(handle.getnframes())

    if width != 2 or channels != 1:
        raise AsrError(
            "ASR input must be 16-bit mono PCM",
            details={"code": "ASR_BAD_INPUT_AUDIO", "channels": channels, "bytes_per_sample": width},
        )
    return frames, rate


def read_samples(path: str | Path) -> tuple[np.ndarray, int]:
    """Float32 samples in [-1, 1] and the sample rate."""
    frames, rate = read_pcm16(path)
    return np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0, rate


def duration_seconds(path: str | Path) -> float:
    frames, rate = read_pcm16(path)
    return len(frames) / 2 / rate


def write_slice(source: str | Path, destination: str | Path, start: float, end: float) -> Path:
    """Write `[start, end)` seconds of `source` as its own WAV file."""
    frames, rate = read_pcm16(source)
    total_samples = len(frames) // 2
    first = max(0, min(int(start * rate), total_samples))
    last = max(first, min(int(end * rate), total_samples))
    target = Path(destination)
    target.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(target), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(frames[first * 2 : last * 2])
    return target
