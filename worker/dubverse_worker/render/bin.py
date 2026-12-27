"""Finding a real FFmpeg and FFprobe, and knowing what they can actually do.

Phase 07 renders media. That is impossible without binaries, and a dubbing product that *claims* to render
without them would be the most damaging lie in the repository — so this module's job is to answer honestly:

    which ffmpeg am I using, where did it come from, and does it have the pieces it needs?

Resolution order (first hit wins):

1. `FFMPEG_BIN` / `FFPROBE_BIN` — an operator pinning a specific build (the deployment image ships an
   LGPL build, which is what the licence policy requires);
2. `ffmpeg` / `ffprobe` on `PATH`;
3. the binary bundled by the `imageio-ffmpeg` wheel, if that development package is installed.

Step 3 exists because this evaluation environment has no FFmpeg on `PATH`. It is **development only**: that
wheel ships a GPL build (it includes libx264), which is fine for producing evidence locally and wrong for a
product image, so the toolchain record says `bundled_gpl` and `docs/PHASE_07_RENDER_REPORT.md` repeats it.
Nothing in the product path imports `imageio_ffmpeg`; if it is absent and nothing is on `PATH`, the toolchain
reports `available: False` and every render refuses with `MEDIA_TOOLCHAIN_MISSING` instead of crashing.

Capabilities are probed rather than assumed: `libass` (burned-in subtitles), `libx264`/`aac`/`libmp3lame`
(encoders) and the `subtitles`/`ass`/`drawtext` filters. A build without libass can still mux soft subtitle
tracks; it cannot burn them in, and the render plan downgrades with a recorded reason instead of emitting a
file that silently has no visible captions.
"""

from __future__ import annotations

import functools
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

#: Which encoders and filters a render needs. Names are FFmpeg's, not ours.
REQUIRED_ENCODERS = ("libx264", "aac")
OPTIONAL_ENCODERS = ("libmp3lame", "mov_text", "ass", "subrip", "webvtt")
BURN_IN_FILTERS = ("subtitles", "ass")


@dataclass(frozen=True)
class Toolchain:
    """A resolved pair of binaries plus what they can do."""

    ffmpeg: str | None
    ffprobe: str | None
    ffmpeg_version: str | None
    ffprobe_version: str | None
    source: str
    encoders: tuple[str, ...] = ()
    filters: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    _probes: dict = field(default_factory=dict, repr=False, compare=False)

    @property
    def available(self) -> bool:
        return self.ffmpeg is not None

    @property
    def can_encode_video(self) -> bool:
        return "libx264" in self.encoders

    @property
    def can_encode_aac(self) -> bool:
        return "aac" in self.encoders

    @property
    def can_burn_subtitles(self) -> bool:
        """Burned-in captions need libass, exposed to the CLI as the `subtitles`/`ass` filters."""
        return any(name in self.filters for name in BURN_IN_FILTERS)

    @property
    def can_embed_soft_subtitles(self) -> bool:
        return "mov_text" in self.encoders

    @property
    def can_encode_mp3(self) -> bool:
        return "libmp3lame" in self.encoders

    def missing_capabilities(self, *, burn_in: bool = False, soft_subs: bool = False, mp3: bool = False) -> list[str]:
        missing: list[str] = []
        if not self.available:
            missing.append("ffmpeg binary")
            return missing
        if not self.can_encode_video:
            missing.append("libx264 encoder")
        if not self.can_encode_aac:
            missing.append("aac encoder")
        if burn_in and not self.can_burn_subtitles:
            missing.append("libass (subtitles filter)")
        if soft_subs and not self.can_embed_soft_subtitles:
            missing.append("mov_text encoder")
        if mp3 and not self.can_encode_mp3:
            missing.append("libmp3lame encoder")
        return missing

    def as_dict(self) -> dict:
        return {
            "available": self.available,
            "source": self.source,
            "ffmpeg": self.ffmpeg,
            "ffprobe": self.ffprobe,
            "ffmpeg_version": self.ffmpeg_version,
            "ffprobe_version": self.ffprobe_version,
            "encoders": list(self.encoders),
            "filters": list(self.filters),
            "can_encode_video": self.can_encode_video,
            "can_encode_aac": self.can_encode_aac,
            "can_burn_subtitles": self.can_burn_subtitles,
            "can_embed_soft_subtitles": self.can_embed_soft_subtitles,
            "can_encode_mp3": self.can_encode_mp3,
            "notes": list(self.notes),
        }


def _version_line(binary: str) -> str | None:
    try:
        completed = subprocess.run(
            [binary, "-version"],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):  # pragma: no cover - depends on the host
        return None
    first = (completed.stdout or "").splitlines()
    return first[0].strip() if first else None


def _capabilities(binary: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    def listing(flag: str) -> tuple[str, ...]:
        try:
            out = subprocess.run(
                [binary, flag], capture_output=True, text=True, timeout=20, check=False
            ).stdout
        except (OSError, subprocess.SubprocessError):  # pragma: no cover
            return ()
        names = []
        for line in out.splitlines():
            line = line.strip()
            if not line or line.startswith(("Encoders:", "Filters:", "-", " ", "=")):
                continue
            parts = line.split()
            # `ffmpeg -encoders` rows are `V..... name description`; `-filters` rows are `T.. name in->out`.
            for token in parts[1:3]:
                if token and token[0].isalpha() and "-" not in token and "->" not in token:
                    names.append(token)
                    break
        return tuple(sorted(set(names)))

    return listing("-encoders"), listing("-filters")


def _bundled_ffmpeg() -> tuple[str | None, str | None]:
    """The development-only binary from `imageio-ffmpeg`, if that package is installed."""
    try:
        import imageio_ffmpeg
    except Exception:  # pragma: no cover - import guard
        return None, None
    try:
        return str(imageio_ffmpeg.get_ffmpeg_exe()), "bundled_gpl"
    except Exception:  # pragma: no cover
        return None, None


@functools.lru_cache(maxsize=1)
def resolve() -> Toolchain:
    """Resolve the toolchain once per process (probing `-encoders` twice is pointless)."""
    notes: list[str] = []
    ffmpeg = os.environ.get("FFMPEG_BIN") or shutil.which("ffmpeg")
    ffprobe = os.environ.get("FFPROBE_BIN") or shutil.which("ffprobe")
    source = "env" if os.environ.get("FFMPEG_BIN") else ("path" if ffmpeg else "none")
    if not ffmpeg:
        bundled, bundled_source = _bundled_ffmpeg()
        if bundled:
            ffmpeg, source = bundled, bundled_source or "bundled"
            notes.append(
                "ffmpeg came from the imageio-ffmpeg development wheel: a GPL build, used for evaluation "
                "only and never shipped in the product image"
            )
    if ffmpeg and not os.path.isabs(ffmpeg):
        ffmpeg = shutil.which(ffmpeg) or ffmpeg
    if ffprobe and not os.path.isabs(ffprobe):
        ffprobe = shutil.which(ffprobe) or ffprobe
    if not ffmpeg:
        return Toolchain(
            ffmpeg=None,
            ffprobe=ffprobe,
            ffmpeg_version=None,
            ffprobe_version=None,
            source="none",
            notes=("no ffmpeg on PATH, in FFMPEG_BIN, or bundled by imageio-ffmpeg",),
        )
    encoders, filters = _capabilities(ffmpeg)
    missing = [name for name in REQUIRED_ENCODERS if name not in encoders]
    if missing:
        notes.append(f"this build lacks required encoder(s): {', '.join(missing)}")
    if not any(name in filters for name in BURN_IN_FILTERS):
        notes.append("no libass: burned-in subtitles are refused and the plan downgrades to soft tracks")
    return Toolchain(
        ffmpeg=ffmpeg,
        ffprobe=ffprobe,
        ffmpeg_version=_version_line(ffmpeg),
        ffprobe_version=_version_line(ffprobe) if ffprobe else None,
        source=source,
        encoders=encoders,
        filters=filters,
        notes=tuple(notes),
    )


def reset_cache() -> None:
    """Tests point the resolver at different binaries; this drops the memoised toolchain."""
    resolve.cache_clear()


def run(
    args: list[str],
    *,
    timeout: float = 900.0,
    cwd: str | Path | None = None,
) -> subprocess.CompletedProcess:
    """Execute a command built by `render.commands` — never a shell, always a timeout."""
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=str(cwd) if cwd else None,
        check=False,
    )


__all__ = [
    "BURN_IN_FILTERS",
    "OPTIONAL_ENCODERS",
    "REQUIRED_ENCODERS",
    "Toolchain",
    "reset_cache",
    "resolve",
    "run",
]
