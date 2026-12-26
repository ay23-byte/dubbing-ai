"""Voice activity detection.

Energy-based VAD with an adaptive noise floor, optional Silero when installed. Energy VAD is not a
model, and this module says so: it is cheap, deterministic and good enough to (a) skip silence before
transcription, (b) cut long audio at pauses, and (c) refuse to invent words in a silent file.

The adaptive part matters: a recording that is quiet overall still has speech relative to its own noise
floor, so the threshold is derived per file (`median + k * MAD`) instead of a fixed dBFS value that
would either drop quiet speech or pass traffic noise.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from ..media.extract import frame_rms

#: VAD frame size. 20 ms matches the analysis window used by speech models.
FRAME_MS = 20
#: Speech must last at least this long to count (rejects clicks and breaths).
MIN_SPEECH_MS = 120
#: A pause must last at least this long to split a region (keeps sentences intact).
MIN_SILENCE_MS = 250
#: Region padding, so the first phoneme is not clipped.
PADDING_MS = 120
#: Threshold above the estimated noise floor, in dB.
THRESHOLD_ABOVE_FLOOR_DB = 8.0
#: Absolute floor: below this, "speech" is noise regardless of the adaptive threshold.
ABSOLUTE_MIN_DBFS = -55.0


@dataclass(frozen=True)
class SpeechRegion:
    start: float
    end: float

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)

    def as_record(self) -> dict:
        return {"start": round(self.start, 3), "end": round(self.end, 3)}


def _levels(samples: np.ndarray, sample_rate: int) -> np.ndarray:
    rms = frame_rms(samples, sample_rate, FRAME_MS)
    with np.errstate(divide="ignore"):
        return 20.0 * np.log10(np.maximum(rms, 1e-12))


def noise_floor_db(levels: np.ndarray) -> float:
    """Robust estimate of the background level: median minus a scale term from the MAD."""
    if levels.size == 0:
        return ABSOLUTE_MIN_DBFS
    median = float(np.median(levels))
    mad = float(np.median(np.abs(levels - median)))
    floor = median - 2.0 * mad
    return max(floor, -90.0)


def detect_speech_regions(
    samples: np.ndarray,
    sample_rate: int,
    *,
    min_speech_ms: int = MIN_SPEECH_MS,
    min_silence_ms: int = MIN_SILENCE_MS,
    padding_ms: int = PADDING_MS,
    threshold_above_floor_db: float = THRESHOLD_ABOVE_FLOOR_DB,
) -> list[SpeechRegion]:
    """Return speech regions in seconds, padded and merged."""
    levels = _levels(samples, sample_rate)
    if levels.size == 0:
        return []

    floor = noise_floor_db(levels)
    threshold = max(floor + threshold_above_floor_db, ABSOLUTE_MIN_DBFS)
    voiced = levels > threshold
    if not voiced.any():
        return []

    min_speech_frames = max(1, int(min_speech_ms / FRAME_MS))
    min_silence_frames = max(1, int(min_silence_ms / FRAME_MS))
    padding = padding_ms / 1000.0
    total = levels.size * FRAME_MS / 1000.0

    regions: list[SpeechRegion] = []
    run_start: int | None = None
    silence_run = 0

    for index, is_voiced in enumerate(voiced):
        if is_voiced:
            if run_start is None:
                run_start = index
            silence_run = 0
            continue

        if run_start is None:
            continue

        silence_run += 1
        if silence_run >= min_silence_frames:
            end_index = index - silence_run + 1
            if end_index - run_start >= min_speech_frames:
                regions.append(
                    SpeechRegion(
                        start=max(0.0, run_start * FRAME_MS / 1000.0 - padding),
                        end=min(total, end_index * FRAME_MS / 1000.0 + padding),
                    )
                )
            run_start = None
            silence_run = 0

    if run_start is not None:
        end_index = levels.size
        if end_index - run_start >= min_speech_frames:
            regions.append(
                SpeechRegion(
                    start=max(0.0, run_start * FRAME_MS / 1000.0 - padding),
                    end=min(total, end_index * FRAME_MS / 1000.0 + padding),
                )
            )

    return _merge_overlapping(regions)


def _merge_overlapping(regions: list[SpeechRegion]) -> list[SpeechRegion]:
    if not regions:
        return []
    ordered = sorted(regions, key=lambda region: region.start)
    merged = [ordered[0]]
    for region in ordered[1:]:
        previous = merged[-1]
        if region.start <= previous.end:
            merged[-1] = SpeechRegion(previous.start, max(previous.end, region.end))
        else:
            merged.append(region)
    return merged


def speech_duration(regions: list[SpeechRegion]) -> float:
    return sum(region.duration for region in regions)


def silence_ratio(regions: list[SpeechRegion], total_duration: float) -> float:
    if total_duration <= 0:
        return 1.0
    return max(0.0, 1.0 - speech_duration(regions) / total_duration)


class SileroVad:
    """Optional Silero VAD (MIT, ships its JIT model inside the PyPI wheel).

    Used when `silero-vad` is installed: it is markedly better on music and noise. Absence is not an
    error — the energy VAD above is the documented default.
    """

    name = "silero"

    def __init__(self) -> None:
        import torch

        self._torch = torch
        self._model, _utils = torch.hub.load(
            repo_or_dir="snakers4/silero-vad",
            model="silero_vad",
            trust_repo=True,
            onnx=False,
        )

    def available(self) -> bool:
        try:
            import torch  # noqa: F401
        except Exception:
            return False
        return True

    def regions(self, samples: np.ndarray, sample_rate: int) -> list[SpeechRegion]:  # pragma: no cover
        tensor = self._torch.from_numpy(samples)
        audio = self._torch.nn.functional.interpolate(
            tensor.view(1, 1, -1),
            scale_factor=16000 / sample_rate,
            mode="linear",
        ).view(-1)
        timestamps = self._model(audio, 16000, return_seconds=True)
        return [SpeechRegion(float(start), float(end)) for start, end in timestamps]


def detect_regions(
    samples: np.ndarray,
    sample_rate: int,
    *,
    prefer_silero: bool = False,
) -> tuple[list[SpeechRegion], str]:
    """Detect regions with the best available detector, returning (regions, detector name)."""
    if prefer_silero:
        try:  # pragma: no cover - optional path, exercised only when torch is installed
            detector = SileroVad()
            return detector.regions(samples, sample_rate), detector.name
        except Exception:
            pass
    return detect_speech_regions(samples, sample_rate), "energy"
