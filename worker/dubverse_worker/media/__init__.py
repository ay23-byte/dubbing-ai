"""Media ingestion: signatures, probing, extraction, limits.

The pipeline must never trust a filename, a `Content-Type` header or a duration supplied by a client.
Everything here derives from the bytes:

  * `signatures.py` — container detection from magic numbers, and rejection of the mismatch cases
    (an `.mp4` that is really a ZIP, a `.wav` whose RIFF body is truncated);
  * `probe.py` — metadata from a real demuxer (ffprobe CLI in production, PyAV's libavformat in
    environments without the binaries), never from a filename;
  * `extract.py` — decoding to the 16 kHz mono PCM that speech models expect, with loudness
    normalisation and a hard timeout/resource ceiling;
  * `limits.py` — duration/size/channel policy, configurable up to the 60-minute product limit.

Every failure raises a typed `MediaError` with a stable code, so the job row explains *why* a file was
rejected instead of failing vaguely at a later stage.
"""

from .extract import ExtractedAudio, extract_audio, measure_silence
from .ingest import IngestedMedia, ingest_media
from .limits import DEFAULT_LIMITS, MediaLimits, check_limits
from .probe import MediaProbe, ProbeBackend, probe_media
from .signatures import ContainerSignature, detect_container, verify_signature

__all__ = [
    "DEFAULT_LIMITS",
    "ContainerSignature",
    "ExtractedAudio",
    "IngestedMedia",
    "MediaLimits",
    "MediaProbe",
    "ProbeBackend",
    "check_limits",
    "detect_container",
    "extract_audio",
    "ingest_media",
    "measure_silence",
    "probe_media",
    "verify_signature",
]
