"""Media policy: what this deployment will accept, stated once and enforced in one place.

Product limits are *configuration*, not opinions scattered through code:

  * duration — the product supports up to 60 minutes; the deployment may choose less;
  * size — 2 GiB per object (also enforced by the bucket limit);
  * channels/sample-rate — anything decodable is accepted, but extraction normalises to 16 kHz mono;
  * audio presence — a container with no audio stream cannot be dubbed and is rejected up front.

`check_limits` returns a typed error with the offending value, so the API can say "this file is
61 minutes, the limit is 60" instead of "invalid input".
"""

from __future__ import annotations

from dataclasses import dataclass

from ..errors import MediaError
from .probe import MediaProbe

#: Absolute product ceiling. Nothing above this is accepted, whatever the configuration says.
HARD_MAX_DURATION_SECONDS = 60 * 60
HARD_MAX_BYTES = 2 * 1024 * 1024 * 1024
#: Below this, a file is treated as "no speech worth processing" rather than as a failure.
MIN_DURATION_SECONDS = 0.05


@dataclass(frozen=True)
class MediaLimits:
    max_duration_seconds: int = HARD_MAX_DURATION_SECONDS
    max_bytes: int = HARD_MAX_BYTES
    min_duration_seconds: float = MIN_DURATION_SECONDS
    require_audio: bool = True

    def __post_init__(self) -> None:
        if not 0 < self.max_duration_seconds <= HARD_MAX_DURATION_SECONDS:
            raise ValueError(
                f"max_duration_seconds must be between 1 and {HARD_MAX_DURATION_SECONDS} "
                f"(the product handles up to 60 minutes); got {self.max_duration_seconds}"
            )
        if not 0 < self.max_bytes <= HARD_MAX_BYTES:
            raise ValueError(f"max_bytes must be between 1 and {HARD_MAX_BYTES}; got {self.max_bytes}")

    @classmethod
    def from_config(cls, *, max_duration_minutes: int | None = None, max_bytes: int | None = None) -> MediaLimits:
        """Build limits from environment values without ever exceeding the product ceiling."""
        minutes = HARD_MAX_DURATION_SECONDS // 60 if max_duration_minutes is None else int(max_duration_minutes)
        return cls(
            max_duration_seconds=max(1, min(minutes, HARD_MAX_DURATION_SECONDS // 60)) * 60,
            max_bytes=int(max_bytes) if max_bytes else HARD_MAX_BYTES,
        )


DEFAULT_LIMITS = MediaLimits()


def check_limits(probe: MediaProbe, *, size_bytes: int | None = None, limits: MediaLimits = DEFAULT_LIMITS) -> None:
    """Reject a probe result that violates policy. Raises `MediaError` with a specific code."""
    if limits.require_audio and not probe.has_audio:
        raise MediaError(
            "the file has no audio stream, so there is no speech to dub",
            details={"code": "MEDIA_NO_AUDIO_STREAM", "container": probe.container},
        )

    if probe.duration_seconds <= 0:
        raise MediaError(
            "the duration of the file could not be determined",
            details={"code": "MEDIA_DURATION_UNKNOWN", "container": probe.container},
        )

    if probe.duration_seconds < limits.min_duration_seconds:
        raise MediaError(
            "the file is too short to contain speech",
            details={
                "code": "MEDIA_TOO_SHORT",
                "duration_seconds": round(probe.duration_seconds, 3),
                "min_duration_seconds": limits.min_duration_seconds,
            },
        )

    if probe.duration_seconds > limits.max_duration_seconds:
        raise MediaError(
            f"the file is {probe.duration_seconds / 60:.1f} minutes long; this deployment accepts up to "
            f"{limits.max_duration_seconds // 60} minutes",
            details={
                "code": "MEDIA_TOO_LONG",
                "duration_seconds": round(probe.duration_seconds, 3),
                "max_duration_seconds": limits.max_duration_seconds,
            },
        )

    if size_bytes is not None and size_bytes > limits.max_bytes:
        raise MediaError(
            "the file is larger than this deployment accepts",
            details={
                "code": "MEDIA_TOO_LARGE",
                "bytes": size_bytes,
                "max_bytes": limits.max_bytes,
            },
        )

    if size_bytes is not None and size_bytes == 0:
        raise MediaError("the file is empty", details={"code": "MEDIA_EMPTY"})
