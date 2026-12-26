"""Media probing: the file's real metadata, from a real demuxer.

Two backends implement the same contract:

  * `FfprobeCli` — `ffprobe -print_format json`, the production default (the worker container installs
    ffmpeg/ffprobe). Exact numbers, all stream fields, no Python decoding.
  * `PyAvProbe` — PyAV (libavformat via the `av` package). Same libav* family, same semantics, no
    external binary. Used in environments where the binaries are absent (this build sandbox) and in
    the hermetic test suite, so the ingestion code path is executed rather than merely inspected.

`probe_media()` chooses the CLI when it is available and falls back explicitly — the backend used is
recorded on the result and persisted with the asset, so a discrepancy is diagnosable after the fact.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from ..errors import MediaError
from .sandbox import bounded_run

#: Probing a file must be fast; a hung demuxer must not hold a worker slot.
PROBE_TIMEOUT_SECONDS = 60


@dataclass(frozen=True)
class MediaProbe:
    """Everything the pipeline is allowed to believe about the container."""

    container: str
    format_name: str
    duration_seconds: float
    backend: str
    audio_codec: str | None = None
    video_codec: str | None = None
    sample_rate: int | None = None
    channels: int | None = None
    bit_rate: int | None = None
    width: int | None = None
    height: int | None = None
    audio_streams: int = 0
    video_streams: int = 0
    raw: dict = field(default_factory=dict, repr=False)

    @property
    def has_audio(self) -> bool:
        return self.audio_streams > 0

    @property
    def has_video(self) -> bool:
        return self.video_streams > 0

    def as_record(self) -> dict:
        """The subset persisted on `media_assets` (JSONB `probe` holds the rest)."""
        return {
            "container": self.container,
            "format_name": self.format_name,
            "duration_seconds": round(self.duration_seconds, 6),
            "audio_codec": self.audio_codec,
            "video_codec": self.video_codec,
            "sample_rate": self.sample_rate,
            "channels": self.channels,
            "bit_rate": self.bit_rate,
            "width": self.width,
            "height": self.height,
            "audio_streams": self.audio_streams,
            "video_streams": self.video_streams,
            "backend": self.backend,
        }


class ProbeBackend(Protocol):
    name: str

    def available(self) -> bool: ...

    def probe(self, path: Path) -> MediaProbe: ...


def _parse_rate(value: str | int | None) -> int | None:
    if value is None:
        return None
    try:
        return int(str(value).split("/")[0])
    except (TypeError, ValueError):
        return None


class FfprobeCli:
    """`ffprobe` via subprocess: no shell, bounded time, JSON parsed strictly."""

    name = "ffprobe"

    def __init__(self, binary: str = "ffprobe") -> None:
        self.binary = binary

    def available(self) -> bool:
        return shutil.which(self.binary) is not None

    def probe(self, path: Path) -> MediaProbe:
        args = [
            self.binary,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ]
        completed = bounded_run(args, timeout=PROBE_TIMEOUT_SECONDS, stage="media probe")
        if completed.returncode != 0:
            raise MediaError(
                "ffprobe could not read the file",
                details={
                    "code": "MEDIA_UNDECODABLE",
                    "backend": self.name,
                    "stderr": completed.stderr.strip()[:500],
                },
            )
        try:
            payload = json.loads(completed.stdout)
        except json.JSONDecodeError as error:  # pragma: no cover - ffprobe emits valid JSON
            raise MediaError(
                "ffprobe returned unparseable output",
                details={"code": "MEDIA_PROBE_FAILED", "error": str(error)},
            ) from error
        return _probe_from_ffprobe_json(payload, container_hint=path.suffix.lstrip("."))


def _probe_from_ffprobe_json(payload: dict, *, container_hint: str) -> MediaProbe:
    streams = payload.get("streams") or []
    fmt = payload.get("format") or {}
    audio = [stream for stream in streams if stream.get("codec_type") == "audio"]
    video = [stream for stream in streams if stream.get("codec_type") == "video"]

    duration_raw = fmt.get("duration") or (audio[0].get("duration") if audio else None) or 0
    try:
        duration = float(duration_raw)
    except (TypeError, ValueError):
        duration = 0.0

    bit_rate = _parse_rate(fmt.get("bit_rate"))
    return MediaProbe(
        container=container_hint or fmt.get("format_name", "unknown"),
        format_name=str(fmt.get("format_name") or ""),
        duration_seconds=duration,
        backend="ffprobe",
        audio_codec=audio[0].get("codec_name") if audio else None,
        video_codec=video[0].get("codec_name") if video else None,
        sample_rate=_parse_rate(audio[0].get("sample_rate")) if audio else None,
        channels=audio[0].get("channels") if audio else None,
        bit_rate=bit_rate,
        width=video[0].get("width") if video else None,
        height=video[0].get("height") if video else None,
        audio_streams=len(audio),
        video_streams=len(video),
        raw={"format": fmt, "streams": streams},
    )


class PyAvProbe:
    """PyAV / libavformat. Same demuxer family as ffprobe, in-process."""

    name = "pyav"

    def available(self) -> bool:
        try:
            import av  # noqa: F401
        except Exception:  # pragma: no cover - optional dependency
            return False
        return True

    def probe(self, path: Path) -> MediaProbe:
        try:
            import av
        except Exception as error:  # pragma: no cover - guarded by `available()`
            raise MediaError(
                "PyAV is not installed",
                details={"code": "MEDIA_PROBE_BACKEND_MISSING", "backend": self.name},
            ) from error

        try:
            container = av.open(str(path))
        except Exception as error:
            raise MediaError(
                "the file could not be demuxed",
                details={"code": "MEDIA_UNDECODABLE", "backend": self.name, "error": str(error)[:300]},
            ) from error

        try:
            audio = [stream for stream in container.streams if stream.type == "audio"]
            video = [stream for stream in container.streams if stream.type == "video"]

            duration = 0.0
            if container.duration:
                duration = float(container.duration) / 1_000_000
            elif audio and audio[0].duration and audio[0].time_base:
                duration = float(audio[0].duration * audio[0].time_base)

            first_audio = audio[0] if audio else None
            first_video = video[0] if video else None
            return MediaProbe(
                container=path.suffix.lstrip(".").lower() or "unknown",
                format_name=str(getattr(container.format, "name", "unknown")),
                duration_seconds=duration,
                backend=self.name,
                audio_codec=first_audio.codec_context.name if first_audio else None,
                video_codec=first_video.codec_context.name if first_video else None,
                sample_rate=first_audio.codec_context.sample_rate if first_audio else None,
                channels=first_audio.codec_context.channels if first_audio else None,
                bit_rate=int(container.bit_rate) if container.bit_rate else None,
                width=first_video.codec_context.width if first_video else None,
                height=first_video.codec_context.height if first_video else None,
                audio_streams=len(audio),
                video_streams=len(video),
                raw={
                    "format_name": str(getattr(container.format, "name", "unknown")),
                    "streams": [
                        {
                            "type": stream.type,
                            "codec": stream.codec_context.name,
                            "sample_rate": getattr(stream.codec_context, "sample_rate", None),
                            "channels": getattr(stream.codec_context, "channels", None),
                        }
                        for stream in container.streams
                    ],
                },
            )
        finally:
            container.close()


def probe_media(path: str | Path, *, prefer: str | None = None) -> MediaProbe:
    """Probe `path` with the best available backend.

    `prefer` pins a backend (used by tests and by the CI job that exercises the CLI path); otherwise
    ffprobe is used when installed and PyAV otherwise.
    """
    target = Path(path)
    if not target.is_file():
        raise MediaError("the media file does not exist", details={"code": "MEDIA_MISSING"})
    if target.stat().st_size == 0:
        raise MediaError("the media file is empty", details={"code": "MEDIA_EMPTY"})

    cli = FfprobeCli()
    pyav = PyAvProbe()

    candidates: list[ProbeBackend]
    if prefer == "ffprobe":
        candidates = [cli]
    elif prefer == "pyav":
        candidates = [pyav]
    else:
        candidates = [cli, pyav]

    for backend in candidates:
        if backend.available():
            return backend.probe(target)

    raise MediaError(
        "no media probe backend is available (install ffmpeg/ffprobe or the `av` package)",
        details={"code": "MEDIA_PROBE_BACKEND_MISSING", "tried": [c.name for c in candidates]},
    )


def probe_available() -> dict[str, bool]:
    """Readiness helper: which backends this worker can actually use."""
    return {"ffprobe": FfprobeCli().available(), "pyav": PyAvProbe().available()}


def ffprobe_binary_dir() -> str | None:
    """Directory containing ffprobe, if present (for diagnostics in `/ready`)."""
    located = shutil.which("ffprobe")
    return str(Path(located).parent) if located else None


# Keep subprocess import referenced for type-checkers that inspect bounded_run usage.
_ = subprocess
