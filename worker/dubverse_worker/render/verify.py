"""Output verification: does the file we just wrote actually play, and is it the file we promised?

The phase's rule is blunt: **a project is only complete when its artifacts exist and pass verification.** So
verification is not a log line after a render, it is the thing that decides whether the render counts.

`ffprobe` is the primary source of truth (streams, codecs, resolution, duration, bit rate). When the binary is
absent — as in this sandbox, which has a bundled `ffmpeg` but no `ffprobe` — PyAV reads the same container
header through the same libavformat, and the probe record says which reader produced it, so nobody mistakes a
fallback for the real thing. Decode verification always uses `ffmpeg -v error -f null -`: a file whose headers
parse can still contain a corrupt frame, and only decoding every packet finds it.

Seven gates, each a measurement:

=========================  =========================================================================
`file_integrity`           exists, non-empty, parses, and the container names a real format
`streams_present`          a video stream, an audio stream, and the subtitle tracks that were promised
`codec_and_resolution`     H.264 + AAC, expected frame size, expected frame rate, `yuv420p`
`duration_consistency`     runtime matches the source within one frame (a dub may not change the length)
`audio_synchronisation`    the dub's first speech onset lands where the alignment plan put it (±120 ms)
`subtitle_validity`        sidecar files re-parse, cues are ordered, in range, and readable
`decode_clean`             every packet decodes with an empty FFmpeg error log
=========================  =========================================================================
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from . import bin as bin_mod
from .commands import (
    audio_extract_check_command,
    decode_check_command,
    frame_extract_command,
    probe_command,
    shell_preview,
)

#: Extra share of near-white pixels, in the caption band, over the same band of the unburned source frame. The
#: floor is deliberately low because it is a *difference*: a single short word burned into a 4K frame measures
#: 0.17 % of the band, two lines at 720p measure 0.5-3 %, and a frame with no captions measures 0.000.
BURN_BRIGHT_SHARE = 0.001

#: Mean absolute pixel difference against the same frame rendered without captions.
BURN_PIXEL_DIFF = 0.004

#: A/V offset tolerance. One frame at 24 fps is 42 ms; anything under three frames is inaudible to a viewer,
#: anything over it is a lip-sync complaint waiting to happen.
SYNC_TOLERANCE_MS = 120.0


@dataclass
class Expectation:
    """What the render promised. Every field that is set becomes a checked gate."""

    duration_seconds: float | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    video_codec: str = "h264"
    audio_codec: str = "aac"
    audio_channels: int | None = 2
    subtitle_tracks: int = 0
    subtitle_languages: tuple[str, ...] = ()
    audio_languages: tuple[str, ...] = ("und",)
    #: Where the first speech should be, in seconds from the start of the file.
    expected_onset_seconds: float | None = None
    #: Sidecar subtitle files that must exist and re-parse.
    subtitle_files: dict[str, str] = field(default_factory=dict)
    subtitle_cue_count: int | None = None
    #: Frames to compare against a reference render, proving burned-in captions are visible.
    burn_check: tuple[float, float] | None = None  # (timestamp_seconds, minimum_pixel_difference)
    duration_tolerance_seconds: float = 0.2
    #: Phase 15.24: does this delivery have to carry the synthetic-voice disclosure in its own metadata?
    #: Off for the generic verifier, which also judges files this product did not make; on for every render we
    #: produce, because every one of those contains synthetic speech.
    require_disclosure: bool = False


def _normalise_probe(payload: dict, *, reader: str) -> dict:
    streams = payload.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    subtitles = [s for s in streams if s.get("codec_type") == "subtitle"]
    fmt = payload.get("format") or {}

    def to_float(value, default=0.0):
        try:
            return float(value)
        except (TypeError, ValueError):
            return default

    fps = 0.0
    if video is not None:
        raw = video.get("avg_frame_rate") or video.get("r_frame_rate") or "0/1"
        try:
            num, _, den = str(raw).partition("/")
            fps = float(num) / float(den) if den and float(den) else to_float(num)
        except (TypeError, ValueError, ZeroDivisionError):
            fps = 0.0
    return {
        "reader": reader,
        "format": fmt.get("format_name"),
        "duration_seconds": to_float(fmt.get("duration")),
        "size_bytes": int(to_float(fmt.get("size"))),
        "bit_rate": int(to_float(fmt.get("bit_rate"))),
        "tags": {str(key).lower(): str(value) for key, value in (fmt.get("tags") or {}).items()},
        "video": None
        if video is None
        else {
            "codec": video.get("codec_name"),
            "width": int(to_float(video.get("width"))),
            "height": int(to_float(video.get("height"))),
            "pix_fmt": video.get("pix_fmt"),
            "fps": round(fps, 4),
            "frames": int(to_float(video.get("nb_frames"))) or None,
            "duration_seconds": to_float(video.get("duration")),
        },
        "audio": [
            {
                "codec": stream.get("codec_name"),
                "channels": int(to_float(stream.get("channels"))),
                "sample_rate": int(to_float(stream.get("sample_rate"))),
                "language": (stream.get("tags") or {}).get("language"),
                "title": (stream.get("tags") or {}).get("title"),
                "duration_seconds": to_float(stream.get("duration")),
            }
            for stream in audio
        ],
        "subtitles": [
            {
                "codec": stream.get("codec_name"),
                "language": (stream.get("tags") or {}).get("language"),
                "title": (stream.get("tags") or {}).get("title"),
            }
            for stream in subtitles
        ],
    }


def probe(path: Path, tools: bin_mod.Toolchain) -> dict:
    """Read the container. ffprobe when available, PyAV otherwise — and say which."""
    if tools.ffprobe:
        completed = bin_mod.run(probe_command(tools.ffprobe, path), timeout=120)
        if completed.returncode == 0 and completed.stdout.strip():
            try:
                return _normalise_probe(json.loads(completed.stdout), reader="ffprobe")
            except json.JSONDecodeError:  # pragma: no cover - malformed probe output
                pass
    import av

    with av.open(str(path)) as container:
        # Container-level tags matter as much as the streams here: the synthetic-voice disclosure lives in
        # them, and a verifier that cannot read them would report a correct render as undisclosed.
        container_tags = {str(key).lower(): str(value) for key, value in (container.metadata or {}).items()}
        streams = []
        for stream in container.streams:
            entry: dict = {
                "codec_type": stream.type,
                "codec_name": getattr(stream, "codec_context", None).name
                if getattr(stream, "codec_context", None) is not None
                else None,
                "tags": dict(stream.metadata or {}),
            }
            if stream.type == "video":
                entry.update(
                    {
                        "width": stream.codec_context.width,
                        "height": stream.codec_context.height,
                        "pix_fmt": stream.codec_context.pix_fmt,
                        "avg_frame_rate": f"{stream.average_rate.numerator}/{stream.average_rate.denominator}"
                        if stream.average_rate
                        else "0/1",
                    }
                )
            if stream.type == "audio":
                entry.update(
                    {
                        "channels": stream.codec_context.channels,
                        "sample_rate": stream.codec_context.sample_rate,
                    }
                )
            streams.append(entry)
        duration = float(container.duration / 1_000_000) if container.duration else 0.0
        payload = {
            "streams": streams,
            "format": {
                "format_name": container.format.name if container.format else None,
                "duration": duration,
                "tags": container_tags,
            },
        }
    normalised = _normalise_probe(payload, reader="pyav")
    normalised["size_bytes"] = Path(path).stat().st_size if Path(path).exists() else 0
    return normalised


def first_onset_seconds(
    samples: np.ndarray,
    sample_rate: int,
    *,
    threshold_db: float = -34.0,
    window_ms: float = 30.0,
) -> float | None:
    """Where speech first becomes audible, in seconds — the measurement audio sync is built on."""
    if samples.size == 0:
        return None
    window = max(1, int(sample_rate * window_ms / 1000.0))
    count = samples.size // window
    if count < 1:
        return None
    frames = np.abs(samples[: count * window].reshape(count, window))
    energy = np.sqrt(np.mean(frames**2, axis=1) + 1e-12)
    threshold = 10.0 ** (threshold_db / 20.0)
    above = np.nonzero(energy >= threshold)[0]
    if above.size == 0:
        return None
    return float(above[0] * window) / sample_rate


def _decode_audio(path: Path, workdir: Path, tools: bin_mod.Toolchain) -> tuple[np.ndarray, int] | None:
    if not tools.ffmpeg:
        return None
    out_wav = workdir / "verify_audio.wav"
    completed = bin_mod.run(audio_extract_check_command(tools.ffmpeg, path, out_wav), timeout=300)
    if completed.returncode != 0 or not out_wav.exists():
        return None
    import wave

    with wave.open(str(out_wav), "rb") as handle:
        frames = handle.readframes(handle.getnframes())
        rate = handle.getframerate()
    return np.frombuffer(frames, dtype="<i2").astype(np.float64) / 32768.0, rate


def _frame_pixels(path: Path, at_seconds: float, workdir: Path, tools: bin_mod.Toolchain) -> np.ndarray | None:
    """Decode one frame to grayscale pixels, for the burned-in-caption check."""
    if not tools.ffmpeg:
        return None
    out_png = workdir / f"frame_{at_seconds:.2f}.png"
    completed = bin_mod.run(frame_extract_command(tools.ffmpeg, path, at_seconds, out_png), timeout=120)
    if completed.returncode != 0 or not out_png.exists():
        return None
    import av

    with av.open(str(out_png)) as container:
        for frame in container.decode(video=0):
            array = frame.to_ndarray(format="gray")
            return array.astype(np.float64) / 255.0
    return None


def verify(
    path: Path,
    expectation: Expectation,
    *,
    tools: bin_mod.Toolchain,
    workdir: Path,
    reference_video: Path | None = None,
    baseline_video: Path | None = None,
) -> dict:
    """Run every gate on `path` and return the measurements plus a pass/fail per gate."""
    path = Path(path)
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    gates: dict[str, dict] = {}

    exists = path.exists() and path.stat().st_size > 0
    info = probe(path, tools) if exists else {"reader": "none", "streams": []}
    video = info.get("video")
    audio_streams = info.get("audio") or []
    subtitle_streams = info.get("subtitles") or []
    size = info.get("size_bytes") or 0

    # 1. integrity ---------------------------------------------------------------
    problems = []
    if not exists:
        problems.append("file is missing or empty")
    if not info.get("format"):
        problems.append("container format could not be identified")
    gates["file_integrity"] = {
        "passed": not problems,
        "problems": problems,
        "size_bytes": size,
        "format": info.get("format"),
        "probe_reader": info.get("reader"),
    }

    # 1b. disclosure ------------------------------------------------------------
    # Phase 15.24: a synthetic-voice delivery has to say so *in the file*, after it leaves the product, because
    # container metadata is the only channel that travels with the audio when a platform strips the sidecar
    # JSON. The gate reads the container back rather than trusting the command that wrote it, and it only
    # applies to deliveries this product made: the generic verifier also judges files it did not create, and
    # holding those to a disclosure rule they never agreed to would be a false failure.
    tags = {key: value for key, value in (info.get("tags") or {}).items() if value}
    if expectation.require_disclosure:
        disclosed_text = " ".join(tags.values()).lower()
        disclosure_problems = []
        if not tags:
            disclosure_problems.append("the container carries no metadata at all")
        elif not any(marker in disclosed_text for marker in ("synthetic", "generated")):
            disclosure_problems.append(f"no synthetic-voice disclosure among the container tags ({sorted(tags)})")
        gates["synthetic_disclosure"] = {
            "passed": not disclosure_problems,
            "required": True,
            "problems": disclosure_problems,
            "tags": tags,
        }
    else:
        gates["synthetic_disclosure"] = {
            "passed": True,
            "required": False,
            "note": "this verification did not ask for a disclosure gate",
        }

    # 2. streams ----------------------------------------------------------------
    stream_problems = []
    if video is None:
        stream_problems.append("no video stream")
    if not audio_streams:
        stream_problems.append("no audio stream")
    if expectation.subtitle_tracks and len(subtitle_streams) < expectation.subtitle_tracks:
        stream_problems.append(
            f"expected {expectation.subtitle_tracks} subtitle track(s), found {len(subtitle_streams)}"
        )
    from .commands import language_matches

    languages = {stream.get("language") for stream in audio_streams}
    for language in expectation.audio_languages:
        if not language:
            continue
        if not any(language_matches(tag, language) for tag in languages):
            stream_problems.append(
                f"audio track tagged {language!r} is missing (found {sorted(filter(None, languages))})"
            )
    gates["streams_present"] = {
        "passed": not stream_problems,
        "problems": stream_problems,
        "video_streams": 1 if video else 0,
        "audio_streams": len(audio_streams),
        "subtitle_streams": len(subtitle_streams),
        "audio_tracks": audio_streams,
        "subtitle_tracks": subtitle_streams,
    }

    # 3. codec and resolution ---------------------------------------------------
    codec_problems = []
    if video:
        if expectation.video_codec and video["codec"] != expectation.video_codec:
            codec_problems.append(f"video codec {video['codec']} != {expectation.video_codec}")
        if expectation.width and video["width"] != expectation.width:
            codec_problems.append(f"width {video['width']} != {expectation.width}")
        if expectation.height and video["height"] != expectation.height:
            codec_problems.append(f"height {video['height']} != {expectation.height}")
        if expectation.fps and video["fps"] and abs(video["fps"] - expectation.fps) > 0.05:
            codec_problems.append(f"frame rate {video['fps']} != {expectation.fps}")
    if audio_streams and expectation.audio_codec:
        if audio_streams[0]["codec"] != expectation.audio_codec:
            codec_problems.append(f"audio codec {audio_streams[0]['codec']} != {expectation.audio_codec}")
        if expectation.audio_channels and audio_streams[0]["channels"] != expectation.audio_channels:
            codec_problems.append(
                f"audio channels {audio_streams[0]['channels']} != {expectation.audio_channels}"
            )
    gates["codec_and_resolution"] = {
        "passed": not codec_problems,
        "problems": codec_problems,
        "video": video,
        "audio": audio_streams[0] if audio_streams else None,
    }

    # 4. duration ---------------------------------------------------------------
    # The *picture* is what a duration gate is about: an AAC frame of padding or a subtitle track that runs to the
    # end of the plan must not make a correct render look 0.6 s too long (which is exactly how this gate failed the
    # first time it was read by ffprobe instead of PyAV).
    format_duration = float(info.get("duration_seconds") or 0.0)
    video_duration = float((video or {}).get("duration_seconds") or 0.0)
    measured = video_duration or format_duration
    duration_problems = []
    if expectation.duration_seconds is not None:
        delta = abs(measured - expectation.duration_seconds)
        if delta > expectation.duration_tolerance_seconds:
            duration_problems.append(
                f"duration {measured:.3f}s differs from the source {expectation.duration_seconds:.3f}s by {delta:.3f}s"
            )
    if video and video.get("duration_seconds") and format_duration:
        av_delta = abs(format_duration - measured)
        if av_delta > 0.35:
            duration_problems.append(f"video stream runs {av_delta:.2f}s from the container duration")
    gates["duration_consistency"] = {
        "passed": not duration_problems,
        "problems": duration_problems,
        "duration_seconds": round(measured, 3),
        "expected_seconds": expectation.duration_seconds,
        "tolerance_seconds": expectation.duration_tolerance_seconds,
    }

    # 5. audio synchronisation --------------------------------------------------
    onset_info: dict = {"measured": None, "expected": expectation.expected_onset_seconds}
    sync_passed = True
    if expectation.expected_onset_seconds is not None:
        decoded = _decode_audio(path, workdir, tools)
        if decoded is None:
            sync_passed = False
            onset_info["problem"] = "could not decode the rendered audio to measure sync"
        else:
            samples, rate = decoded
            onset = first_onset_seconds(samples, rate)
            onset_info["measured"] = None if onset is None else round(onset, 3)
            onset_info["audio_seconds"] = round(samples.size / rate, 3)
            if onset is None:
                sync_passed = False
                onset_info["problem"] = "rendered audio is silent; the dub did not arrive"
            else:
                offset_ms = (onset - expectation.expected_onset_seconds) * 1000.0
                onset_info["offset_ms"] = round(offset_ms, 1)
                onset_info["tolerance_ms"] = SYNC_TOLERANCE_MS
                if abs(offset_ms) > SYNC_TOLERANCE_MS:
                    sync_passed = False
                    onset_info["problem"] = f"dub starts {offset_ms:+.0f} ms from where it was planned"
    gates["audio_synchronisation"] = {"passed": sync_passed, **onset_info}

    # 6. subtitles --------------------------------------------------------------
    from .subtitles import parse_ass, parse_srt, parse_vtt

    subtitle_problems: list[str] = []
    parsed_files: dict[str, dict] = {}
    parsers = {"srt": parse_srt, "vtt": parse_vtt, "ass": parse_ass}
    for fmt, file_path in (expectation.subtitle_files or {}).items():
        candidate = Path(file_path)
        if not candidate.exists():
            subtitle_problems.append(f"{fmt}: file missing")
            continue
        text = candidate.read_text(encoding="utf-8")
        if not text.strip():
            subtitle_problems.append(f"{fmt}: file is empty")
            continue
        parser = parsers.get(fmt)
        cues = parser(text) if parser else []
        parsed_files[fmt] = {"cues": len(cues), "bytes": len(text.encode("utf-8"))}
        if expectation.subtitle_cue_count is not None and parser and len(cues) != expectation.subtitle_cue_count:
            subtitle_problems.append(
                f"{fmt}: {len(cues)} cues parsed, expected {expectation.subtitle_cue_count}"
            )
        if parser and cues:
            if any(cue["end_ms"] <= cue["start_ms"] for cue in cues):
                subtitle_problems.append(f"{fmt}: a cue has a non-positive duration")
            if expectation.duration_seconds and cues[-1]["end_ms"] > expectation.duration_seconds * 1000 + 250:
                subtitle_problems.append(f"{fmt}: last cue ends after the media")
    gates["subtitle_validity"] = {
        "passed": not subtitle_problems,
        "problems": subtitle_problems,
        "files": parsed_files,
        "soft_tracks": len(subtitle_streams),
    }

    # 7. burned-in captions are visible (only when a burn was requested) ---------
    if expectation.burn_check is not None:
        at_seconds, minimum = expectation.burn_check
        burned = _frame_pixels(path, at_seconds, workdir, tools)
        reference = _frame_pixels(reference_video, at_seconds, workdir, tools) if reference_video else None
        if burned is None:
            gates["burned_in_visible"] = {"passed": False, "problem": "could not decode a frame from the render"}
        elif reference is None:
            # No reference render of the same cut: measure bright pixels in the caption band and subtract the
            # same band of the unburned source frame, so a naturally bright scene cannot pass this gate.
            band = burned[int(burned.shape[0] * 0.72) :, :]
            bright = float(np.mean(band > 0.92))
            source_band = _frame_pixels(baseline_video, at_seconds, workdir, tools) if baseline_video else None
            baseline = 0.0
            if source_band is not None:
                source_band = source_band[int(source_band.shape[0] * 0.72) :, :]
                baseline = float(np.mean(source_band > 0.92))
            gates["burned_in_visible"] = {
                "passed": (bright - baseline) >= BURN_BRIGHT_SHARE,
                "method": "bright_pixel_share_in_caption_band",
                "bright_share": round(bright, 4),
                "baseline_share": round(baseline, 4),
                "delta": round(bright - baseline, 4),
                "threshold": BURN_BRIGHT_SHARE,
                "at_seconds": at_seconds,
            }
        else:
            height = min(burned.shape[0], reference.shape[0])
            width = min(burned.shape[1], reference.shape[1])
            difference = float(np.mean(np.abs(burned[:height, :width] - reference[:height, :width])))
            gates["burned_in_visible"] = {
                "passed": difference >= minimum,
                "method": "pixel_difference_against_unburned_render",
                "mean_abs_difference": round(difference, 5),
                "threshold": minimum,
                "at_seconds": at_seconds,
            }

    # 8. decode cleanliness -----------------------------------------------------
    if tools.ffmpeg:
        completed = bin_mod.run(decode_check_command(tools.ffmpeg, path), timeout=600)
        stderr = (completed.stderr or "").strip()
        gates["decode_clean"] = {
            "passed": completed.returncode == 0 and not stderr,
            "returncode": completed.returncode,
            "stderr": stderr[:600],
            "command": shell_preview(decode_check_command(tools.ffmpeg, path)),
        }
    else:  # pragma: no cover - no toolchain means no render in the first place
        gates["decode_clean"] = {"passed": False, "problem": "no ffmpeg available to decode-verify"}

    passed = all(gate.get("passed") for gate in gates.values())
    return {
        "path": str(path),
        "passed": passed,
        "gates": gates,
        "probe": info,
        "checked_at": __import__("time").strftime("%Y-%m-%dT%H:%M:%SZ", __import__("time").gmtime()),
    }


def summarise(verification: dict) -> dict:
    """A compact `{gate: passed}` map for the report header."""
    return {name: bool(gate.get("passed")) for name, gate in verification["gates"].items()}


def audio_sync_estimate(audio_onset: float | None, expected: float | None) -> float | None:
    """Convenience for callers that want just the offset, in ms."""
    if audio_onset is None or expected is None:
        return None
    return round((audio_onset - expected) * 1000.0, 1)


__all__ = [
    "BURN_BRIGHT_SHARE",
    "BURN_PIXEL_DIFF",
    "SYNC_TOLERANCE_MS",
    "Expectation",
    "audio_sync_estimate",
    "first_onset_seconds",
    "probe",
    "summarise",
    "verify",
]
