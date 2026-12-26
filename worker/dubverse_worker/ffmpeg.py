"""FFmpeg / ffprobe wrapper.

Argument construction is pure and unit-tested without the binaries; execution is a thin subprocess
call with a timeout and an explicit failure type. No shell is used, so a hostile filename or URL
cannot inject arguments.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .errors import MediaError

DEFAULT_TIMEOUT_SECONDS = 1800
TARGET_SAMPLE_RATE = 16000
TARGET_CHANNELS = 1


@dataclass(frozen=True)
class MediaInfo:
    duration_seconds: float
    format_name: str
    video_codec: str | None
    audio_codec: str | None
    width: int | None
    height: int | None

    @property
    def has_audio(self) -> bool:
        return bool(self.audio_codec)

    @property
    def has_video(self) -> bool:
        return bool(self.video_codec)


def probe_args(source: str) -> list[str]:
    return [
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        "-i",
        source,
    ]


def extract_audio_args(source: str, destination: str) -> list[str]:
    """Mono 16 kHz WAV — the format speech models expect, and small enough to keep in /tmp."""
    return [
        "-v",
        "error",
        "-y",
        "-i",
        source,
        "-vn",
        "-ac",
        str(TARGET_CHANNELS),
        "-ar",
        str(TARGET_SAMPLE_RATE),
        "-f",
        "wav",
        destination,
    ]


def mux_args(video: str, audio: str, destination: str) -> list[str]:
    """Replace the audio track, copy the video stream (no quality loss, no re-encode)."""
    return [
        "-v",
        "error",
        "-y",
        "-i",
        video,
        "-i",
        audio,
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-c:v",
        "copy",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-shortest",
        destination,
    ]


def parse_probe_json(raw: str) -> MediaInfo:
    """Parse `ffprobe -print_format json` output. Raises `MediaError` on anything unusable."""
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as error:
        raise MediaError("ffprobe did not return JSON", details={"reason": str(error)}) from error

    streams = payload.get("streams") or []
    if not streams:
        raise MediaError("the media has no streams", details={"format": payload.get("format", {}).get("format_name")})

    video = next((stream for stream in streams if stream.get("codec_type") == "video"), None)
    audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), None)

    duration_raw = (payload.get("format") or {}).get("duration")
    if duration_raw is None and audio is not None:
        duration_raw = audio.get("duration")
    try:
        duration = float(duration_raw)
    except (TypeError, ValueError) as error:
        raise MediaError("the media duration could not be determined", details={"duration": duration_raw}) from error

    if duration <= 0:
        raise MediaError("the media duration is not positive", details={"duration": duration})

    return MediaInfo(
        duration_seconds=duration,
        format_name=str((payload.get("format") or {}).get("format_name") or "unknown"),
        video_codec=(video or {}).get("codec_name"),
        audio_codec=(audio or {}).get("codec_name"),
        width=(video or {}).get("width"),
        height=(video or {}).get("height"),
    )


class Ffmpeg:
    """Subprocess wrapper. `probe`/`extract_audio`/`mux` each fail loudly, never silently."""

    def __init__(
        self,
        *,
        ffmpeg_bin: str = "ffmpeg",
        ffprobe_bin: str = "ffprobe",
        timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
        runner=subprocess.run,
    ) -> None:
        self.ffmpeg_bin = ffmpeg_bin
        self.ffprobe_bin = ffprobe_bin
        self.timeout_seconds = timeout_seconds
        self._runner = runner

    def availability(self) -> str:
        """Returns a human-readable version string, or raises `MediaError` when absent."""
        for binary in (self.ffmpeg_bin, self.ffprobe_bin):
            path = shutil.which(binary)
            if path is None:
                raise MediaError(
                    f"{binary} is not installed in this image",
                    details={"hint": "install ffmpeg (LGPL build) or set FFMPEG_BIN/FFPROBE_BIN"},
                )
        completed = self._runner(
            [self.ffmpeg_bin, "-version"], capture_output=True, text=True, timeout=30, check=False
        )
        if completed.returncode != 0:
            raise MediaError("ffmpeg -version failed", details={"stderr": completed.stderr[-400:]})
        return completed.stdout.splitlines()[0] if completed.stdout else "ffmpeg"

    def probe(self, source: str) -> MediaInfo:
        completed = self._runner(
            [self.ffprobe_bin, *probe_args(source)],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if completed.returncode != 0:
            raise MediaError(
                "the source media could not be read",
                details={"stderr": (completed.stderr or "")[-400:]},
            )
        return parse_probe_json(completed.stdout)

    def _run(self, args: list[str], *, stage: str) -> None:
        try:
            completed = self._runner(
                [self.ffmpeg_bin, *args],
                capture_output=True,
                text=True,
                timeout=self.timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired as error:
            raise MediaError(f"{stage} timed out after {self.timeout_seconds}s") from error
        if completed.returncode != 0:
            raise MediaError(f"{stage} failed", details={"stderr": (completed.stderr or "")[-400:]})

    def extract_audio(self, source: str, destination: str) -> Path:
        self._run(extract_audio_args(source, destination), stage="audio extraction")
        return Path(destination)

    def mux(self, video: str, audio: str, destination: str) -> Path:
        self._run(mux_args(video, audio, destination), stage="mux")
        return Path(destination)
