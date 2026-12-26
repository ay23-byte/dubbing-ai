"""Media ingestion: one function that turns a downloaded file into speech-ready audio.

Order matters, and each step exists to reject a different lie:

  1. **signature** — the bytes must be a container we recognise; a renamed ZIP is not an MP4;
  2. **probe** — a real demuxer reports codec, sample rate, channels and duration;
  3. **limits** — duration (≤ 60 min), size, and the presence of an audio stream;
  4. **extract** — decode to 16 kHz mono PCM with normalisation, under a resource ceiling.

The result is a record of what happened (backend names, measured duration vs container duration,
loudness, silence ratio) so the transcript row can explain itself later. Nothing here guesses: every
failure is a `MediaError` with a code and the offending value.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..errors import MediaError
from .extract import ExtractedAudio, extract_audio
from .limits import DEFAULT_LIMITS, MediaLimits, check_limits
from .probe import MediaProbe, probe_media
from .signatures import ContainerSignature, verify_signature

#: Duration mismatch beyond this is treated as a container that lied about its own length.
DURATION_TOLERANCE_SECONDS = 1.5
#: Relative tolerance, because a container rounds and a decoder counts samples exactly.
DURATION_TOLERANCE_RATIO = 0.02


@dataclass(frozen=True)
class IngestedMedia:
    source: Path
    signature: ContainerSignature
    probe: MediaProbe
    extraction: ExtractedAudio

    def as_record(self) -> dict:
        return {
            "signature": self.signature.as_record(),
            "probe": self.probe.as_record(),
            "extraction": self.extraction.as_record(),
            "duration_delta_seconds": round(
                self.extraction.duration_seconds - self.probe.duration_seconds, 3
            ),
        }


def ingest_media(
    source: str | Path,
    *,
    destination: str | Path,
    mime_type: str | None = None,
    declared_size: int | None = None,
    limits: MediaLimits = DEFAULT_LIMITS,
    prefer: str | None = None,
    normalize: bool = True,
) -> IngestedMedia:
    """Validate `source` and extract speech-ready audio to `destination`."""
    path = Path(source)
    if not path.is_file():
        raise MediaError("the uploaded file is not on disk", details={"code": "MEDIA_MISSING"})

    size = path.stat().st_size
    if size == 0:
        raise MediaError("the uploaded file is empty", details={"code": "MEDIA_EMPTY"})

    if declared_size is not None and size != declared_size:
        raise MediaError(
            "the uploaded file does not match the size the client declared",
            details={"code": "MEDIA_SIZE_MISMATCH", "declared": declared_size, "actual": size},
        )

    signature = verify_signature(path, declared_mime=mime_type, actual_bytes=size)
    probe = probe_media(path, prefer=prefer)
    check_limits(probe, size_bytes=size, limits=limits)

    extraction = extract_audio(path, destination, prefer=prefer, normalize=normalize)

    tolerance = max(DURATION_TOLERANCE_SECONDS, probe.duration_seconds * DURATION_TOLERANCE_RATIO)
    if abs(extraction.duration_seconds - probe.duration_seconds) > tolerance:
        raise MediaError(
            "the decoded audio length does not match the container's declared duration",
            details={
                "code": "MEDIA_DURATION_MISMATCH",
                "container_seconds": round(probe.duration_seconds, 3),
                "decoded_seconds": round(extraction.duration_seconds, 3),
                "tolerance_seconds": round(tolerance, 3),
            },
        )

    return IngestedMedia(source=path, signature=signature, probe=probe, extraction=extraction)
