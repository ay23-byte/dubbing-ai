"""Timeline assembly: put verified clips back where the original speech was.

The engine produces clips; a dubbing track is those clips at the right times. This module does the placement
arithmetic and nothing creative:

* a clip starts at its segment's `start_ms`;
* if that would overlap the previous clip, it is **shifted later** and the shift is recorded — speech is
  never truncated, time-compressed or faded away to make a slot fit;
* a clip that runs past its own slot but does not collide with the next one is placed and flagged, because
  a human should decide whether the shot is long enough;
* the track is written as 16-bit PCM WAV at one sample rate, resampled from each clip's native rate.

Overlaps and gaps are reported as measured, so a reviewer sees "segment 4 was moved 220 ms later" rather than
a mix that is quietly wrong.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from .audio import concat, decode_wav, encode_wav, measure, resample, sha256, silence, trim_silence
from .synth import SynthSegment
from .types import RunReport

#: Default work rate. Kokoro and the hosted vendors' common PCM formats are all integer multiples of 24 kHz.
DEFAULT_RATE = 24000

#: A clip starting later than this beyond its slot is reported as a shift worth noticing, not as normal jitter.
SHIFT_TOLERANCE_MS = 40


@dataclass(frozen=True)
class Placement:
    """Where one clip actually landed, and why."""

    segment_id: int
    planned_start_ms: int
    start_ms: int
    end_ms: int
    slot_ms: int
    overlap_prevented_ms: int = 0
    flags: tuple[str, ...] = ()

    @property
    def shift_ms(self) -> int:
        return self.start_ms - self.planned_start_ms

    def to_dict(self) -> dict[str, Any]:
        return {
            "segment_id": self.segment_id,
            "planned_start_ms": self.planned_start_ms,
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "slot_ms": self.slot_ms,
            "shift_ms": self.shift_ms,
            "overlap_prevented_ms": self.overlap_prevented_ms,
            "flags": list(self.flags),
        }


@dataclass
class Track:
    """A rendered track plus everything needed to audit it."""

    samples: np.ndarray
    sample_rate: int
    placements: list[Placement] = field(default_factory=list)
    gaps: list[tuple[int, int]] = field(default_factory=list)
    omitted: list[int] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def duration_ms(self) -> int:
        return int(round(len(self.samples) * 1000 / self.sample_rate))

    @property
    def wav_bytes(self) -> bytes:
        return encode_wav(self.samples, self.sample_rate)

    @property
    def digest(self) -> str:
        return sha256(self.wav_bytes)

    def write(self, path: str) -> str:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(self.wav_bytes)
        return path

    def report(self) -> dict[str, Any]:
        stats = measure(self.samples, self.sample_rate)
        return {
            "duration_ms": self.duration_ms,
            "sample_rate": self.sample_rate,
            "sha256": self.digest,
            "stats": stats.to_dict(),
            "omitted": self.omitted,
            "gaps": [{"start_ms": start, "end_ms": end} for start, end in self.gaps],
            "placements": [placement.to_dict() for placement in self.placements],
            "notes": self.notes,
        }


def render_track(
    report: RunReport,
    segments: Sequence[SynthSegment],
    *,
    sample_rate: int = DEFAULT_RATE,
    include_flagged: bool = False,
) -> Track:
    """Assemble the run's clips into one track.

    Segments whose status is `failed` are never placed; whether flagged clips are placed is the caller's
    decision, because "flagged" often means "check this", not "this is wrong".
    """
    by_id = {result.segment_id: result for result in report.segments}
    ordered = sorted(segments, key=lambda segment: (segment.start_ms, segment.segment_id))
    track = Track(samples=np.zeros(0, dtype=np.float32), sample_rate=sample_rate)
    cursor_ms = 0
    for segment in ordered:
        result = by_id.get(segment.segment_id)
        if result is None or result.clip is None:
            track.omitted.append(segment.segment_id)
            track.notes.append(f"segment {segment.segment_id} has no clip and was not placed")
            continue
        if result.status == "failed" or (result.status == "flagged" and not include_flagged):
            track.omitted.append(segment.segment_id)
            track.notes.append(
                f"segment {segment.segment_id} is {result.status} ({', '.join(result.flags) or 'no detail'}) "
                "and was left out of the track"
            )
            continue
        clip = result.clip
        audio = trim_silence(resample(_decode(clip), clip.sample_rate, sample_rate), sample_rate)
        planned = max(0, int(segment.start_ms))
        start = planned
        overlap = 0
        flags: list[str] = []
        if start < cursor_ms:
            # The previous clip is still speaking. Move this one later; silence is recoverable, lost words
            # are not, and the shift is reported so the edit can be fixed at the picture end instead.
            overlap = cursor_ms - start
            start = cursor_ms
            flags.append("shifted_for_overlap")
        elif start > planned + SHIFT_TOLERANCE_MS:
            flags.append("late_start")
        if start > cursor_ms:
            track.gaps.append((cursor_ms, start))
            track.samples = concat([track.samples, silence(start - cursor_ms, sample_rate)])
        track.samples = concat([track.samples, audio])
        end = start + int(round(len(audio) * 1000 / sample_rate))
        slot = max(0, int(segment.end_ms) - int(segment.start_ms))
        if slot and end > int(segment.end_ms) + SHIFT_TOLERANCE_MS:
            flags.append("overruns_slot")
        cursor_ms = end
        track.placements.append(
            Placement(
                segment_id=segment.segment_id,
                planned_start_ms=planned,
                start_ms=start,
                end_ms=end,
                slot_ms=slot,
                overlap_prevented_ms=overlap,
                flags=tuple(flags),
            )
        )
    if track.omitted:
        report.notes.append(
            f"{len(track.omitted)} segment(s) were not placed in the track: {track.omitted[:10]}"
        )
    report.checks.append(
        {
            "check": "track",
            "executed": True,
            "detail": (
                f"{len(track.placements)} clip(s) placed over {track.duration_ms} ms; "
                f"{len(track.gaps)} gap(s), {len(track.omitted)} omitted"
            ),
            "flagged": sum(1 for placement in track.placements if placement.flags),
        }
    )
    return track


def _decode(clip: Any) -> np.ndarray:
    """A clip carries the exact WAV bytes; the track is assembled from those, not from a copy of the array."""
    if clip.wav_bytes is None:
        raise ValueError(f"clip for segment {clip.segment_id} has neither samples nor WAV bytes")
    samples, _rate = decode_wav(clip.wav_bytes)
    return samples
