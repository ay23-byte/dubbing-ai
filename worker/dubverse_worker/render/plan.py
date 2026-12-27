"""What to render, at what size, and — crucially — whether the video can be stream-copied.

Two decisions live here, both of which have expensive consequences if made carelessly:

**Resolution.** A dub must not quietly change the frame. `target_size` fits the source *inside* the requested
box (never crops), keeps the aspect exactly, rounds to even dimensions (H.264 with 4:2:0 chroma cannot encode
an odd width), and refuses to upscale unless the caller explicitly asks — upscaling a 480p source to "4K"
produces a bigger file with no more detail, and a product should not sell that as a quality tier.

**Copy or encode.** Re-encoding costs minutes of CPU and a generation of quality, so it happens only when
something actually changes the pixels or the container:

===================  ==========================================================================
no re-encode         same resolution, no burned-in captions, frame rate kept, source codec already
                     plays in the target container (H.264 in MP4)
re-encode            burning captions (pixels change), rescaling to a profile, changing frame rate,
                     or a source codec MP4/web players cannot decode (e.g. MPEG-4 Part 2, VP9 in MP4)
===================  ==========================================================================

`decide_video` returns the mode *and the reasons*, so a report can explain a 40-second render instead of just
showing one, and a reviewer can see that a fast export really was a copy.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .bin import Toolchain
from .commands import ScaleSpec
from .subtitles import SubtitleStyle

#: Profile → the box a dub must fit inside. `source` keeps whatever the original is.
PROFILES: dict[str, tuple[int, int] | None] = {
    "source": None,
    "720p": (1280, 720),
    "1080p": (1920, 1080),
    "4k": (3840, 2160),
    "vertical_720p": (720, 1280),
    "vertical_1080p": (1080, 1920),
    "square_1080p": (1080, 1080),
}

#: Codecs that a browser plays inside MP4 without re-encoding. Anything else must be transcoded for preview.
WEB_SAFE_VIDEO_CODECS = ("h264", "hevc", "av1", "vp9")
CONTAINER_VIDEO_CODECS = {"mp4": ("h264", "hevc", "av1"), "mov": ("h264", "hevc", "prores"), "webm": ("vp9", "av1")}

SUBTITLE_MODES = ("none", "soft", "burn", "both")
AUDIO_EXPORT_FORMATS = ("wav", "mp3", "m4a", "flac")
VIDEO_EXPORT_FORMATS = ("mp4", "mov")


def aspect_ratio(width: int, height: int) -> str:
    """A human label for the frame: `16:9`, `9:16`, `1:1`, or a computed ratio."""
    if not width or not height:
        return "unknown"
    from math import gcd

    divisor = gcd(int(width), int(height))
    w, h = int(width) // divisor, int(height) // divisor
    if w > 40 or h > 40:  # awkward ratios read better as decimals
        return f"{(width / height):.3f}:1"
    return f"{w}:{h}"


def orientation(width: int, height: int) -> str:
    if width > height:
        return "horizontal"
    if height > width:
        return "vertical"
    return "square"


def _even(value: int) -> int:
    return max(2, int(round(value / 2.0)) * 2)


def target_size(width: int, height: int, profile: str, *, allow_upscale: bool = False) -> tuple[int, int, str]:
    """Fit the source inside the profile box. Returns (width, height, action) with action in
    `same | downscale | upscale | kept`."""
    if profile not in PROFILES:
        raise ValueError(f"unknown profile {profile!r}; choose one of {sorted(PROFILES)}")
    box = PROFILES[profile]
    if box is None:
        return _even(width), _even(height), "same"
    box_w, box_h = box
    scale = min(box_w / width, box_h / height)
    if scale >= 1.0 and not allow_upscale:
        return _even(width), _even(height), "kept"
    target_w = _even(width * scale)
    target_h = _even(height * scale)
    target_w = min(target_w, box_w)
    target_h = min(target_h, box_h)
    unchanged = (target_w, target_h) == (_even(width), _even(height))
    action = "same" if unchanged else ("upscale" if scale > 1.0 else "downscale")
    return target_w, target_h, action


@dataclass(frozen=True)
class RenderSpec:
    """One output configuration. The same spec is used for every language in a batch."""

    profile: str = "source"
    container: str = "mp4"
    video_codec: str = "h264"
    crf: int = 18
    preset: str = "medium"
    fps: float | None = None
    audio_codec: str = "aac"
    audio_bitrate: str = "192k"
    audio_tracks: str = "dub"  # `dub` or `dub_and_original`
    subtitle_mode: str = "soft"
    subtitle_formats: tuple[str, ...] = ("srt", "vtt", "ass", "txt")
    bilingual: bool = True
    style: SubtitleStyle = field(default_factory=SubtitleStyle)
    allow_upscale: bool = False
    faststart: bool = True
    audio_exports: tuple[str, ...] = ("mp3",)

    def __post_init__(self) -> None:
        if self.profile not in PROFILES:
            raise ValueError(f"unknown profile {self.profile!r}")
        if self.subtitle_mode not in SUBTITLE_MODES:
            raise ValueError(f"unknown subtitle_mode {self.subtitle_mode!r}")
        if self.container not in VIDEO_EXPORT_FORMATS:
            raise ValueError(f"unsupported container {self.container!r}")
        if self.audio_tracks not in ("dub", "dub_and_original"):
            raise ValueError("audio_tracks must be 'dub' or 'dub_and_original'")

    def as_dict(self) -> dict:
        return {
            "profile": self.profile,
            "container": self.container,
            "video_codec": self.video_codec,
            "crf": self.crf,
            "preset": self.preset,
            "fps": self.fps,
            "audio_codec": self.audio_codec,
            "audio_bitrate": self.audio_bitrate,
            "audio_tracks": self.audio_tracks,
            "subtitle_mode": self.subtitle_mode,
            "subtitle_formats": list(self.subtitle_formats),
            "bilingual": self.bilingual,
            "style": self.style.as_dict(),
            "allow_upscale": self.allow_upscale,
            "audio_exports": list(self.audio_exports),
        }


@dataclass(frozen=True)
class SourceMedia:
    """The facts about the original file that a render plan depends on."""

    path: str
    width: int
    height: int
    fps: float
    video_codec: str
    audio_codec: str | None
    duration_seconds: float
    sample_rate: int = 48000
    channels: int = 2

    @property
    def aspect(self) -> str:
        return aspect_ratio(self.width, self.height)

    @property
    def shape(self) -> str:
        return orientation(self.width, self.height)

    def as_dict(self) -> dict:
        return {
            "path": self.path,
            "width": self.width,
            "height": self.height,
            "aspect": self.aspect,
            "orientation": self.shape,
            "fps": round(self.fps, 4),
            "video_codec": self.video_codec,
            "audio_codec": self.audio_codec,
            "duration_seconds": round(self.duration_seconds, 3),
        }


def decide_video(source: SourceMedia, spec: RenderSpec) -> dict:
    """Whether this render can copy the video stream, and why not when it cannot."""
    reasons: list[str] = []
    width, height, action = target_size(source.width, source.height, spec.profile, allow_upscale=spec.allow_upscale)
    needs_scale = (width, height) != (_even(source.width), _even(source.height))
    if needs_scale:
        reasons.append(f"scaling to {width}x{height} ({action})")
    if spec.subtitle_mode in ("burn", "both"):
        reasons.append("burning subtitles changes pixels")
    if spec.fps is not None and abs(spec.fps - source.fps) > 1e-3:
        reasons.append(f"frame rate {source.fps:g} → {spec.fps:g}")
    allowed = CONTAINER_VIDEO_CODECS.get(spec.container, ())
    if source.video_codec not in allowed:
        reasons.append(f"source codec {source.video_codec} is not allowed in .{spec.container}")
    elif source.video_codec not in WEB_SAFE_VIDEO_CODECS:  # pragma: no cover - defensive
        reasons.append(f"source codec {source.video_codec} does not play in a browser")
    mode = "encode" if reasons else "copy"
    scale = None
    if mode == "encode" and needs_scale:
        scale = ScaleSpec(width, height)
    return {
        "mode": mode,
        "reasons": reasons or ["resolution, frame rate and codec already match the target"],
        "scale": scale,
        "target_width": width if mode == "encode" else _even(source.width),
        "target_height": height if mode == "encode" else _even(source.height),
        "aspect": aspect_ratio(width, height),
        "orientation": orientation(width, height),
        "profile": spec.profile,
    }


def capability_plan(toolchain: Toolchain, spec: RenderSpec) -> dict:
    """What this toolchain can and cannot do for this spec, with downgrades made explicit."""
    burn = spec.subtitle_mode in ("burn", "both")
    soft = spec.subtitle_mode in ("soft", "both")
    refusals: list[str] = []
    downgrades: list[str] = []
    if not toolchain.available:
        refusals.append("no ffmpeg binary available")
    # Burn-in and MP3 are asked about below, because both can be *downgraded* rather than refused; asking the
    # toolchain about them here would turn every downgrade into a refusal before it could be considered.
    missing = toolchain.missing_capabilities(burn_in=False, soft_subs=soft, mp3=False)
    refusals.extend(missing)
    effective_mode = spec.subtitle_mode
    if burn and not toolchain.can_burn_subtitles:
        if soft and toolchain.can_embed_soft_subtitles:
            effective_mode = "soft"
            downgrades.append("no libass: burned-in captions downgraded to a soft subtitle track")
        else:
            refusals.append("burned-in captions requested but this ffmpeg has no libass")
    audio_exports = list(spec.audio_exports)
    if "mp3" in audio_exports and not toolchain.can_encode_mp3:
        audio_exports.remove("mp3")
        downgrades.append("no libmp3lame: MP3 audio export skipped")
    return {
        "ok": not refusals,
        "refusals": refusals,
        "downgrades": downgrades,
        "effective_subtitle_mode": effective_mode,
        "audio_exports": tuple(audio_exports),
        "toolchain": toolchain.as_dict(),
    }


__all__ = [
    "AUDIO_EXPORT_FORMATS",
    "CONTAINER_VIDEO_CODECS",
    "PROFILES",
    "SUBTITLE_MODES",
    "VIDEO_EXPORT_FORMATS",
    "WEB_SAFE_VIDEO_CODECS",
    "RenderSpec",
    "SourceMedia",
    "aspect_ratio",
    "capability_plan",
    "decide_video",
    "orientation",
    "target_size",
]
