"""An optional, disclosed watermark: a 32-bit identifier carried *inside* the delivered audio.

Phase 15.23. Two constraints shape every decision here.

The first is that the mark must survive the delivery chain, not just the file we wrote: a dub is exported to
AAC at 128 kbps, uploaded, and re-decoded, so a watermark that lives in the last 2 kHz or in a fragile phase
relationship is decoration. The mark therefore sits in the 2-5 kHz band, where speech energy is present and a
128 kbps codec still preserves structure, and it is embedded at a level set relative to each frame's own RMS so
loud and quiet passages carry it equally.

The second is that it must be optional and disclosed. Nothing in this module runs unless a caller asks for it,
`embed` returns what it did in a form that goes into the export metadata, and `detect` reports a confidence
rather than a yes/no, because "we found our mark" and "we found something" are different claims.

The scheme is spread spectrum with per-frame pseudorandom carrier and one bit per frame, majority-voted across
`FRAMES_PER_BIT` frames. It is not a steganographic security measure and does not pretend to be one: anyone
with this file can read the mark, and an adversary who knows the algorithm can remove it. What it does is make
a synthetic-voice delivery *traceable and declarable* past the point where container metadata is routinely
stripped, which is what a disclosure obligation actually needs.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

import numpy as np

from .spectral import as_mono, db

#: Frames are 4096 samples (`stft` defaults), i.e. 256 ms at 16 kHz: long enough to hold a narrow carrier band,
#: short enough that a bit is not smeared across a sentence boundary.
FRAME_SECONDS = 0.256
#: Bits in the payload. 32 covers a project id or a hash prefix with room to spare.
PAYLOAD_BITS = 32
#: How many frames carry each bit. Two is the smallest number that survives a single damaged frame.
FRAMES_PER_BIT = 2
#: Embedding strength, relative to the frame's RMS. -26 dB is inaudible on speech in informal listening and
#: survives AAC 128 kbps; the acceptance run measures both claims rather than asserting them.
STRENGTH = 0.05
#: Carrier band. Below 2 kHz it competes with the voice's own energy; above 5 kHz a 128 kbps AAC discards it.
BAND_HZ = (2000.0, 5000.0)


@dataclass(frozen=True)
class WatermarkReport:
    embedded: bool
    payload: int
    bits: int = PAYLOAD_BITS
    strength: float = STRENGTH
    frames: int = 0
    note: str = ""

    def as_dict(self) -> dict:
        return {
            "embedded": self.embedded,
            "algorithm": "spread-spectrum, per-frame pseudorandom carrier, 2-5 kHz",
            "payload_bits": self.bits,
            "payload_hex": f"{self.payload:08x}",
            "frames": self.frames,
            "strength_db": round(db(self.strength), 2),
            "disclosure_required": True,
            "note": self.note,
        }


@dataclass(frozen=True)
class DetectionResult:
    detected: bool
    payload: int | None
    bit_accuracy: float
    confidence: float
    frames_used: int
    offset_samples: int = 0

    def as_dict(self) -> dict:
        return {
            "detected": self.detected,
            "payload_hex": f"{self.payload:08x}" if self.payload is not None else None,
            "bit_accuracy": round(self.bit_accuracy, 4),
            "confidence": round(self.confidence, 3),
            "frames_used": self.frames_used,
            "offset_samples": self.offset_samples,
        }


def payload_bits(payload: int, bits: int = PAYLOAD_BITS) -> np.ndarray:
    """A payload as a fixed-length bit vector, most significant bit first."""
    if payload < 0 or payload >= (1 << bits):
        raise ValueError(f"payload must fit in {bits} bits")
    return np.array([(payload >> (bits - 1 - index)) & 1 for index in range(bits)], dtype=np.int8)


def _carrier(frame_index: int, size: int, sample_rate: int, key: bytes) -> np.ndarray:
    """A unit-RMS noise carrier for one frame, band-limited by zeroing the bins outside `BAND_HZ`.

    The carrier is derived from (key, frame index) so that two frames never share a basis vector, which keeps a
    frame that was cut or repeated from matching the wrong bit.
    """
    seed = hashlib.sha256(key + frame_index.to_bytes(8, "little")).digest()
    rng = np.random.default_rng(int.from_bytes(seed[:8], "little"))
    noise = rng.standard_normal(size)
    spectrum = np.fft.rfft(noise)
    freqs = np.fft.rfftfreq(size, 1.0 / sample_rate)
    spectrum[(freqs < BAND_HZ[0]) | (freqs > BAND_HZ[1])] = 0.0
    shaped = np.fft.irfft(spectrum, n=size)
    norm = float(np.sqrt(np.mean(shaped**2))) or 1.0
    return shaped / norm


def embed(
    samples: np.ndarray,
    sample_rate: int,
    payload: int,
    *,
    key: bytes = b"dubverse-watermark-v1",
    strength: float = STRENGTH,
    frames_per_bit: int = FRAMES_PER_BIT,
) -> tuple[np.ndarray, WatermarkReport]:
    """Add the mark to the audio. Returns the marked audio and what was done, for the export record."""
    x = as_mono(samples).astype(np.float64, copy=True)
    frame_size = int(round(FRAME_SECONDS * sample_rate))
    needed = PAYLOAD_BITS * frames_per_bit
    if x.size < frame_size * needed:
        return x, WatermarkReport(
            embedded=False,
            payload=payload,
            frames=0,
            note=f"audio is {x.size / sample_rate:.1f} s; {needed * frame_size / sample_rate:.1f} s is needed "
            f"for {PAYLOAD_BITS} bits at {frames_per_bit} frames per bit",
        )
    bits = payload_bits(payload)
    for frame_index in range(needed):
        start = frame_index * frame_size
        frame = x[start : start + frame_size]
        rms = float(np.sqrt(np.mean(frame**2)))
        if rms <= 1e-6:
            continue
        bit = int(bits[frame_index // frames_per_bit])
        # Bipolar keying: bit 1 adds the carrier, bit 0 subtracts it. One carrier, one sign, half the
        # embedding energy of two orthogonal carriers for the same detection margin.
        sign = 1.0 if bit else -1.0
        carrier = _carrier(frame_index, frame_size, sample_rate, key)
        x[start : start + frame_size] = frame + sign * strength * rms * carrier
    return x, WatermarkReport(embedded=True, payload=payload, strength=strength, frames=needed)


def _score_frames(
    x: np.ndarray, offset: int, sample_rate: int, frames_per_bit: int, carriers: list[np.ndarray]
) -> np.ndarray:
    """Per-bit carrier correlation for one candidate alignment offset."""
    frame_size = carriers[0].size
    bit_scores = np.zeros(PAYLOAD_BITS)
    for frame_index, carrier in enumerate(carriers):
        start = frame_index * frame_size + offset
        if start < 0 or start + frame_size > x.size:
            continue
        frame = x[start : start + frame_size]
        rms = float(np.sqrt(np.mean(frame**2)))
        if rms <= 1e-6:
            continue
        bit_scores[frame_index // frames_per_bit] += float(np.dot(frame, carrier) / frame_size / rms)
    return bit_scores


#: The mark is band-limited noise, so its autocorrelation is only about five samples wide — a coarse search with
#: a step of tens of samples walks straight past the peak. Four samples, on a handful of frames, is the cheapest
#: grid that still lands inside it.
_COARSE_STEP = 4
_COARSE_FRAMES = 8


def _find_offset(x: np.ndarray, sample_rate: int, carriers: list[np.ndarray], frames_per_bit: int, limit: int) -> int:
    """Locate the mark's own alignment, coarse and cheap, then exact."""
    coarse = carriers[:_COARSE_FRAMES]
    span = coarse[0].size
    best_offset, best_score = 0, -1.0
    for offset in range(-limit, limit + 1, _COARSE_STEP):
        first = offset
        last = first + (len(coarse) - 1) * span + span
        if first < 0 or last > x.size:
            continue
        total = 0.0
        for index, carrier in enumerate(coarse):
            start = first + index * span
            frame = x[start : start + span]
            rms = float(np.sqrt(np.mean(frame**2)))
            if rms <= 1e-6:
                continue
            total += abs(float(np.dot(frame, carrier) / span / rms))
        if total > best_score:
            best_offset, best_score = offset, total
    for offset in range(best_offset - _COARSE_STEP, best_offset + _COARSE_STEP + 1):
        total = float(np.sum(np.abs(_score_frames(x, offset, sample_rate, frames_per_bit, carriers))))
        if total > best_score:
            best_offset, best_score = offset, total
    return best_offset


def detect(
    samples: np.ndarray,
    sample_rate: int,
    *,
    key: bytes = b"dubverse-watermark-v1",
    frames_per_bit: int = FRAMES_PER_BIT,
    floor: float = 0.15,
    search_ms: float = 120.0,
) -> DetectionResult:
    """Read the mark back: correlate each frame against its own carrier and keep the sign.

    The alignment is searched, not assumed. An AAC round trip inserts encoder delay — a few hundred to a couple
    of thousand samples — and a per-frame correlation against the wrong window returns noise, which is exactly
    how the first version of this module reported 50 % on audio that carried a perfect mark. The search is
    coarse-to-fine over ±`search_ms`, and the best offset is reported as `offset_samples` so a caller can see it.

    `floor` is the smallest carrier correlation, relative to the frame's RMS and the embedding strength, that
    counts as information: frames below it are silence or unrelated noise projecting onto the carrier.
    """
    x = as_mono(samples)
    frame_size = int(round(FRAME_SECONDS * sample_rate))
    needed = PAYLOAD_BITS * frames_per_bit
    if x.size < frame_size * needed:
        return DetectionResult(detected=False, payload=None, bit_accuracy=0.0, confidence=0.0, frames_used=0)
    carriers = [_carrier(index, frame_size, sample_rate, key) for index in range(needed)]
    limit = int(round(search_ms * sample_rate / 1000.0))
    offset = _find_offset(x, sample_rate, carriers, frames_per_bit, limit)
    bit_scores = _score_frames(x, offset, sample_rate, frames_per_bit, carriers)
    informative = np.abs(bit_scores) > floor * STRENGTH
    payload = 0
    for score in bit_scores:
        payload = (payload << 1) | int(score > 0)
    fraction = float(np.mean(informative))
    mean_score = float(np.mean(np.abs(bit_scores[informative]))) if informative.any() else 0.0
    return DetectionResult(
        detected=fraction >= 0.75,
        payload=payload if informative.any() else None,
        bit_accuracy=fraction,
        confidence=min(1.0, mean_score / max(STRENGTH, 1e-9)),
        frames_used=int(np.count_nonzero(informative)),
        offset_samples=offset,
    )


def compare(expected: int, found: DetectionResult, bits: int = PAYLOAD_BITS) -> dict:
    """Bit-level comparison between the payload that went in and the payload that came back."""
    if found.payload is None:
        return {"bits_correct": 0, "bits": bits, "bit_accuracy": 0.0, "payload_match": False}
    a = payload_bits(expected, bits)
    b = payload_bits(found.payload, bits)
    correct = int(np.sum(a == b))
    return {
        "bits_correct": correct,
        "bits": bits,
        "bit_accuracy": round(correct / bits, 4),
        "payload_match": bool(correct == bits),
    }


__all__ = [
    "BAND_HZ",
    "PAYLOAD_BITS",
    "STRENGTH",
    "DetectionResult",
    "WatermarkReport",
    "compare",
    "detect",
    "embed",
    "payload_bits",
]
