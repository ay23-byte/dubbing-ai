"""FFmpeg command construction — pure functions, so the arguments can be tested without a binary.

Every command here is a list of argv strings. Nothing goes through a shell, so a filename containing `;` or
`$(...)` is a filename, not a command. Filtergraphs are the one place where a value is embedded into a string
FFmpeg itself parses, so paths inside a filter are escaped by `escape_filter_value` and that function has its
own tests: a subtitle file at `/tmp/my dub: v2/captions.ass` must survive.

The two rules that govern which commands exist:

* **never re-encode for no reason.** `mux()` takes an explicit `video` decision (`copy` or a scale/encode
  spec). A same-resolution dub that needs no burn-in is a stream copy — seconds instead of minutes, and no
  generational loss. `plan.py` makes that decision and records why.
* **the audio that plays by default is the dub.** The dubbed track is mapped first and tagged with its
  language and title; the original is an optional second track. A container that cannot carry multiple
  tracks (MP3, WAV) refuses the second one rather than dropping it silently.
"""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from pathlib import Path

#: Everything FFmpeg is allowed to read a filename from is normalised to a string here.
Pathish = str | Path


def _s(value: Pathish) -> str:
    return str(value)


def escape_filter_value(value: Pathish) -> str:
    """Escape a path for use *inside* an FFmpeg filtergraph argument.

    FFmpeg parses the filtergraph twice: once to split filters, once to split options. A `:` ends an option, a
    `'` toggles quoting, `\\` escapes, and `,`/`[`/`]` are filtergraph syntax. The portable answer is to wrap
    the value in single quotes and escape the characters that remain special inside them.
    """
    text = _s(value)
    for character in ("\\", "'", ":", ",", "[", "]", ";"):
        text = text.replace(character, "\\" + character)
    return f"'{text}'"


@dataclass(frozen=True)
class ScaleSpec:
    """A target frame size and how to fit the source into it."""

    width: int
    height: int
    #: `fit` letterboxes to keep the aspect ratio (the only mode offered: cropping a dub destroys the frame).
    mode: str = "fit"
    pad_colour: str = "black"

    def filter_chain(self) -> str:
        if self.mode != "fit":  # pragma: no cover - defensive
            raise ValueError(f"unsupported scale mode {self.mode!r}")
        return (
            f"scale={self.width}:{self.height}:force_original_aspect_ratio=decrease:flags=lanczos,"
            # `color`, not `colour`: FFmpeg 9 dropped the British spelling of this option on `pad`.
            f"pad={self.width}:{self.height}:(ow-iw)/2:(oh-ih)/2:color={self.pad_colour},"
            "setsar=1"
        )


# ------------------------------------------------------------------ probing and checking


def probe_command(ffprobe: Pathish, path: Pathish) -> list[str]:
    """`ffprobe -show_streams -show_format -print_format json` — the ground truth for verification."""
    return [
        _s(ffprobe),
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        "-show_chapters",
        _s(path),
    ]


def decode_check_command(ffmpeg: Pathish, path: Pathish) -> list[str]:
    """Decode every frame and every audio sample to null. A non-zero exit or any stderr is a defect."""
    return [_s(ffmpeg), "-v", "error", "-nostdin", "-i", _s(path), "-f", "null", "-"]


def audio_extract_check_command(ffmpeg: Pathish, path: Pathish, out_wav: Pathish) -> list[str]:
    """Extract the *audio* of a rendered file, so sync can be measured on what a viewer would hear."""
    return [
        _s(ffmpeg),
        "-v",
        "error",
        "-nostdin",
        "-y",
        "-i",
        _s(path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
        _s(out_wav),
    ]


def frame_extract_command(ffmpeg: Pathish, path: Pathish, at_seconds: float, out_png: Pathish) -> list[str]:
    """Grab one frame — used to prove that burned-in captions are actually visible on screen."""
    return [
        _s(ffmpeg),
        "-v",
        "error",
        "-nostdin",
        "-y",
        "-ss",
        f"{max(0.0, at_seconds):.3f}",
        "-i",
        _s(path),
        "-frames:v",
        "1",
        "-q:v",
        "2",
        _s(out_png),
    ]


# ------------------------------------------------------------------ muxing video + dubbed audio


#: ISO 639-1 → ISO 639-2/B. MP4/MOV store the three-letter form; FFmpeg **silently drops** a two-letter
#: `language=` tag when muxing MP4, which is exactly the kind of failure that looks like success (the file has
#: no language metadata and nobody notices until a player picks the wrong track). Verified by
#: `verify.py::streams_present`, which failed on the first render until this mapping existed.
ISO639_2 = {
    "ar": "ara", "cs": "cze", "da": "dan", "de": "ger", "el": "gre", "en": "eng", "es": "spa", "fi": "fin",
    "fr": "fre", "he": "heb", "hi": "hin", "hu": "hun", "id": "ind", "it": "ita", "ja": "jpn", "ko": "kor",
    "ms": "may", "nl": "dut", "no": "nor", "pl": "pol", "pt": "por", "ro": "rum", "ru": "rus", "sv": "swe",
    "ta": "tam", "te": "tel", "th": "tha", "tr": "tur", "uk": "ukr", "ur": "urd", "vi": "vie", "zh": "chi",
}


def iso639_2(language: str) -> str:
    """`hi` → `hin`, `en-US` → `eng`, `hi-Latn` → `hin`, unknown → `und`."""
    if not language:
        return "und"
    base = language.replace("_", "-").split("-")[0].lower()
    if len(base) == 3 and base.isalpha():
        return base
    return ISO639_2.get(base, "und")


#: Reverse of `ISO639_2`, so a container tag written as `hin` can be recognised as `hi`.
_ISO639_1_FROM_2 = {three: two for two, three in ISO639_2.items()}


def _normalise_language(tag: str) -> str:
    """Reduce a language tag to ISO 639-2/B, whichever of the two forms it arrived in."""
    base = tag.strip().lower().replace("_", "-").split("-")[0]
    if base in _ISO639_1_FROM_2:
        return base
    return iso639_2(base)


def language_matches(tag: str | None, language: str) -> bool:
    """Whether a container tag identifies `language`, accepting either ISO form.

    FFmpeg keeps a `language=` metadata tag in whatever form it was given on some containers and rewrites it on
    others, so a verifier that only accepts the two-letter form reads a correctly tagged track as untagged.
    """
    if not tag:
        return False
    return _normalise_language(tag) == _normalise_language(language)


@dataclass(frozen=True)
class SubtitleTrack:
    """A sidecar subtitle file attached to the container (soft subtitles)."""

    path: Pathish
    language: str
    title: str
    codec: str = "mov_text"
    default: bool = False


@dataclass(frozen=True)
class AudioTrack:
    """An audio input. The first one passed to `mux()` is the dub and becomes the default track."""

    path: Pathish
    language: str
    title: str
    codec: str = "aac"
    bitrate: str = "192k"
    channels: int = 2
    sample_rate: int = 48000


def mux_command(
    ffmpeg: Pathish,
    *,
    video_in: Pathish,
    audio_tracks: list[AudioTrack],
    out: Pathish,
    video: str = "copy",
    scale: ScaleSpec | None = None,
    fps: float | None = None,
    burn: Pathish | None = None,
    fonts_dir: Pathish | None = None,
    subtitle_tracks: list[SubtitleTrack] | None = None,
    duration_seconds: float | None = None,
    faststart: bool = True,
    crf: int = 18,
    preset: str = "medium",
    video_bitrate: str | None = None,
    extra_video_args: list[str] | None = None,
    disclosure: str | None = None,
) -> list[str]:
    """Build the command that combines original video with dubbed audio (and optional captions).

    `video="copy"` keeps the source bitstream untouched; anything else re-encodes, and the caller must say
    why (`plan.py` records the reason). Burning captions *forces* a re-encode, because the pixels change.
    """
    if not audio_tracks:
        raise ValueError("a mux needs at least one audio track: the dub is not optional")
    if video not in ("copy", "encode"):
        raise ValueError(f"unknown video mode {video!r}")
    if burn is not None and video == "copy":
        raise ValueError("burning subtitles changes pixels, so the video cannot be stream-copied")

    args: list[str] = [_s(ffmpeg), "-v", "error", "-nostdin", "-y", "-i", _s(video_in)]
    for track in audio_tracks:
        args += ["-i", _s(track.path)]
    subtitle_inputs: list[int] = []
    if subtitle_tracks:
        for track in subtitle_tracks:
            subtitle_inputs.append(1 + len(audio_tracks) + len(subtitle_inputs))
            args += ["-i", _s(track.path)]

    if disclosure:
        # A synthetic-media disclosure in the container, so the file itself says what it is after it leaves
        # the product. It is metadata, not a watermark: it survives re-muxing with `-map_metadata 0` but not
        # a re-encode through a tool that drops tags, and the landing page says exactly that.
        args += ["-metadata", f"comment={disclosure}", "-metadata", "description=" + disclosure]

    args += ["-map", "0:v:0"]
    for index in range(len(audio_tracks)):
        args += ["-map", f"{1 + index}:a:0"]
    for offset, _track in enumerate(subtitle_tracks or []):
        args += ["-map", f"{subtitle_inputs[offset]}:s:0"]

    if video == "copy" and scale is None and burn is None and fps is None:
        args += ["-c:v", "copy"]
    else:
        filters: list[str] = []
        if scale is not None:
            filters.append(scale.filter_chain())
        if burn is not None:
            burn_filter = f"subtitles=filename={escape_filter_value(burn)}"
            if fonts_dir is not None:
                burn_filter += f":fontsdir={escape_filter_value(fonts_dir)}"
            filters.append(burn_filter)
        if filters:
            args += ["-vf", ",".join(filters)]
        args += ["-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p"]
        if video_bitrate:
            args += ["-maxrate", video_bitrate, "-bufsize", video_bitrate]
        if fps is not None:
            args += ["-r", f"{fps:g}"]
        if extra_video_args:
            args += extra_video_args

    for index, track in enumerate(audio_tracks):
        args += [
            f"-c:a:{index}",
            track.codec,
            f"-b:a:{index}",
            track.bitrate,
            f"-ac:a:{index}",
            str(track.channels),
            f"-ar:a:{index}",
            str(track.sample_rate),
            f"-metadata:s:a:{index}",
            f"language={iso639_2(track.language)}",
            f"-metadata:s:a:{index}",
            f"title={track.title}",
        ]
    args += ["-disposition:a:0", "default"]
    for index in range(1, len(audio_tracks)):
        args += [f"-disposition:a:{index}", "0"]

    for index, track in enumerate(subtitle_tracks or []):
        args += [
            f"-c:s:{index}",
            track.codec,
            f"-metadata:s:s:{index}",
            f"language={iso639_2(track.language)}",
            f"-metadata:s:s:{index}",
            f"title={track.title}",
        ]

    if duration_seconds is not None and duration_seconds > 0:
        args += ["-t", f"{duration_seconds:.3f}"]
    if faststart and str(out).lower().endswith((".mp4", ".m4v", ".mov")):
        args += ["-movflags", "+faststart"]
    args += ["-max_muxing_queue_size", "1024", _s(out)]
    return args


# ------------------------------------------------------------------ audio-only exports


AUDIO_EXPORTS = {
    "wav": ("pcm_s16le", None),
    "mp3": ("libmp3lame", "192k"),
    "m4a": ("aac", "192k"),
    "flac": ("flac", None),
}


def audio_export_command(
    ffmpeg: Pathish,
    *,
    audio_in: Pathish,
    out: Pathish,
    fmt: str,
    sample_rate: int = 48000,
    channels: int = 2,
) -> list[str]:
    """Export the dubbed audio alone as a listening deliverable."""
    if fmt not in AUDIO_EXPORTS:
        raise ValueError(f"unsupported audio export {fmt!r}; choose one of {sorted(AUDIO_EXPORTS)}")
    codec, bitrate = AUDIO_EXPORTS[fmt]
    args = [
        _s(ffmpeg),
        "-v",
        "error",
        "-nostdin",
        "-y",
        "-i",
        _s(audio_in),
        "-vn",
        "-c:a",
        codec,
        "-ar",
        str(sample_rate),
        "-ac",
        str(channels),
    ]
    if bitrate:
        args += ["-b:a", bitrate]
    args.append(_s(out))
    return args


# ------------------------------------------------------------------ fixtures (evaluation only)


def synthetic_video_command(
    ffmpeg: Pathish,
    *,
    out: Pathish,
    width: int,
    height: int,
    fps: int,
    seconds: float,
    audio_in: Pathish | None = None,
    tone_hz: float | None = 440.0,
    crf: int = 26,
    pad_to_seconds: float | None = None,
) -> list[str]:
    """Build a source clip with FFmpeg's own `testsrc2` and (optionally) a real audio file.

    Phase 07 has to be evaluated on real renders, and there is no camera or corpus here, so the *source* is a
    generated test pattern. It is a genuine H.264 file that FFmpeg writes and FFmpeg reads back, which is what
    the renderer is exercised against; the words on screen come from burned-in captions later, and the audio is
    the Phase 05/06 fixture mix where a case needs speech.

    `pad_to_seconds` pads the audio with silence (`apad -t`) instead of cutting the clip to the shortest input.
    Phase 13 needs it: with a 6.4 s voice take and a 7.0 s plan, `-shortest` produced a 6.4 s source, so the
    duration gate compared a 7.0 s render against a 6.4 s source — a 0.6 s difference manufactured by the fixture,
    which only showed up once the same evidence ran with ffprobe inside the image.
    """
    args: list[str] = [_s(ffmpeg), "-v", "error", "-nostdin", "-y"]
    args += ["-f", "lavfi", "-i", f"testsrc2=size={width}x{height}:rate={fps}:duration={seconds:.3f}"]
    if audio_in is not None:
        args += ["-i", _s(audio_in), "-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac", "-b:a", "160k"]
        if pad_to_seconds is None:
            args += ["-shortest"]
        else:
            args += ["-af", "apad", "-t", f"{float(pad_to_seconds):.3f}"]
    elif tone_hz is not None:
        args += [
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency={tone_hz}:sample_rate=48000:duration={seconds:.3f}",
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:a",
            "aac",
            "-b:a",
            "160k",
            "-shortest",
        ]
    args += ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf), "-pix_fmt", "yuv420p", _s(out)]
    return args


def shell_preview(args: list[str]) -> str:
    """The command as a copy-pasteable line. Used in reports so a reader can reproduce a render."""
    return " ".join(shlex.quote(part) for part in args)


__all__ = [
    "AUDIO_EXPORTS",
    "ISO639_2",
    "AudioTrack",
    "ScaleSpec",
    "SubtitleTrack",
    "audio_export_command",
    "audio_extract_check_command",
    "decode_check_command",
    "escape_filter_value",
    "frame_extract_command",
    "iso639_2",
    "language_matches",
    "mux_command",
    "probe_command",
    "shell_preview",
    "synthetic_video_command",
]
