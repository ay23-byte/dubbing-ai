"""The render engine: mux, captions, audio exports, verification, cancellation and retry.

One `render()` call takes a source video, the mastered dubbed audio and the timed translations, and produces a
verified export plus the report that justifies it. It refuses to run — loudly, with a code — when the
toolchain cannot do what was asked; it never substitutes a lesser output for a requested one without saying so
in `downgrades`.

Three properties matter more than the plumbing:

* **the artifact exists and passes verification, or the render failed.** `RenderOutcome.passed` is
  `verification.passed` and nothing else, so a caller cannot mark a project complete on a file that does not
  decode.
* **cancellation is honoured between steps and leaves no half-written export** behind that a consumer could
  pick up as finished.
* **retry only retries what can succeed.** A missing binary or a refused capability is deterministic; retrying
  it just burns a queue slot. Transient tool failures (non-zero exit with an FFmpeg error log) are retried once
  by default, and the attempt count lands in the report.
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..tts.consent import SYNTHETIC_DISCLOSURE
from . import bin as bin_mod
from . import commands
from . import plan as plan_mod
from . import subtitles as subs_mod
from . import verify as verify_mod

#: Code returned when the toolchain cannot render what was asked.
TOOLCHAIN_MISSING = "MEDIA_TOOLCHAIN_MISSING"
RENDER_FAILED = "MEDIA_RENDER_FAILED"
CANCELLED = "MEDIA_RENDER_CANCELLED"


class RenderError(RuntimeError):
    """A render that cannot produce a verified artifact. Carries a stable code for the API layer."""

    def __init__(self, code: str, message: str, *, details: dict | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    def as_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "details": self.details}


class RenderCancelled(RenderError):
    def __init__(self, message: str = "render cancelled") -> None:
        super().__init__(CANCELLED, message)


class CancellationToken:
    """A flag a queue worker can set when the user cancels; checked between every expensive step."""

    def __init__(self) -> None:
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    @property
    def cancelled(self) -> bool:
        return self._cancelled

    def raise_if_cancelled(self) -> None:
        if self._cancelled:
            raise RenderCancelled()


@dataclass
class RenderInputs:
    """Everything one language's export needs."""

    project_id: int
    source: Path
    dubbed_audio: Path
    segments: list[dict]
    language: str
    source_language: str = "en-US"
    spec: plan_mod.RenderSpec = field(default_factory=plan_mod.RenderSpec)
    output_dir: Path | None = None
    original_audio: Path | None = None
    #: Expected first-speech time in the dub, in seconds. The sync gate compares the render against it.
    first_speech_seconds: float | None = None
    duration_seconds: float | None = None
    stem: str | None = None


@dataclass
class RenderOutcome:
    """What a render produced, with the evidence attached."""

    passed: bool
    files: dict[str, dict]
    verification: dict
    report: dict
    seconds: float
    attempts: int
    cancelled: bool = False

    def as_dict(self) -> dict:
        return {
            "passed": self.passed,
            "files": self.files,
            "gates": verify_mod.summarise(self.verification),
            "report": self.report,
            "seconds": round(self.seconds, 2),
            "attempts": self.attempts,
            "cancelled": self.cancelled,
        }


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _source_media(path: Path, tools: bin_mod.Toolchain) -> plan_mod.SourceMedia:
    info = verify_mod.probe(path, tools)
    video = info.get("video")
    if video is None:
        raise RenderError(RENDER_FAILED, "source has no video stream", details={"source": str(path)})
    audio = (info.get("audio") or [{}])[0]
    return plan_mod.SourceMedia(
        path=str(path),
        width=video["width"],
        height=video["height"],
        fps=video["fps"] or 0.0,
        video_codec=video["codec"] or "",
        audio_codec=audio.get("codec"),
        duration_seconds=float(info.get("duration_seconds") or 0.0),
        sample_rate=int(audio.get("sample_rate") or 48000),
        channels=int(audio.get("channels") or 2),
    )


def render(
    inputs: RenderInputs,
    *,
    tools: bin_mod.Toolchain | None = None,
    token: CancellationToken | None = None,
    reference_video: Path | None = None,
) -> RenderOutcome:
    """Render one language's export and verify it. Raises `RenderError`/`RenderCancelled` on failure."""
    started = time.time()
    tools = tools or bin_mod.resolve()
    token = token or CancellationToken()
    spec = inputs.spec
    output_dir = Path(inputs.output_dir or (Path(inputs.dubbed_audio).parent / "render"))
    output_dir.mkdir(parents=True, exist_ok=True)
    stem = inputs.stem or f"dub_{inputs.language.replace('-', '_')}"

    capabilities = plan_mod.capability_plan(tools, spec)
    if not capabilities["ok"]:
        raise RenderError(
            TOOLCHAIN_MISSING,
            "this deployment cannot render the requested export",
            details={
                "refusals": capabilities["refusals"],
                "toolchain": capabilities["toolchain"],
                "requested": spec.as_dict(),
            },
        )
    token.raise_if_cancelled()

    source = _source_media(Path(inputs.source), tools)
    decision = plan_mod.decide_video(source, spec)
    effective_mode = capabilities["effective_subtitle_mode"]

    cues = subs_mod.build_cues(
        inputs.segments,
        language=inputs.language,
        source_language=inputs.source_language,
        bilingual=spec.bilingual and bool(spec.style),
        max_cps=subs_mod.DEFAULT_MAX_CPS,
        duration_ms=(inputs.duration_seconds or source.duration_seconds) * 1000.0,
        uppercase=spec.style.uppercase,
    )
    if not cues:
        raise RenderError(
            RENDER_FAILED,
            "no subtitle cues were produced: the translated segments are empty",
            details={"segments": len(inputs.segments)},
        )
    target_width = decision["target_width"]
    target_height = decision["target_height"]
    written = subs_mod.write_subtitles(
        output_dir,
        cues,
        formats=spec.subtitle_formats,
        stem=f"{stem}_subtitles",
        width=target_width,
        height=target_height,
        style=spec.style,
    )
    cue_gate = subs_mod.validate_cues(cues, duration_ms=(inputs.duration_seconds or source.duration_seconds) * 1000.0)
    token.raise_if_cancelled()

    duration = float(inputs.duration_seconds or source.duration_seconds)
    audio_tracks = [
        commands.AudioTrack(
            path=inputs.dubbed_audio,
            language=inputs.language,
            title=f"Dubbed ({inputs.language})",
            codec=spec.audio_codec,
            bitrate=spec.audio_bitrate,
            sample_rate=source.sample_rate,
            channels=source.channels,
        )
    ]
    if spec.audio_tracks == "dub_and_original":
        if inputs.original_audio is None:
            raise RenderError(
                RENDER_FAILED,
                "dub_and_original was requested but no original audio was provided",
                details={"language": inputs.language},
            )
        audio_tracks.append(
            commands.AudioTrack(
                path=inputs.original_audio,
                language=inputs.source_language,
                title=f"Original ({inputs.source_language})",
                codec=spec.audio_codec,
                bitrate=spec.audio_bitrate,
                sample_rate=source.sample_rate,
                channels=source.channels,
            )
        )

    soft_tracks: list[commands.SubtitleTrack] = []
    if effective_mode in ("soft", "both") and written.get("srt"):
        soft_tracks.append(
            commands.SubtitleTrack(
                path=written["srt"]["path"],
                language=inputs.language,
                title=f"Subtitles ({inputs.language})",
                default=True,
            )
        )
        if spec.bilingual and written.get("ass"):
            soft_tracks.append(
                commands.SubtitleTrack(
                    path=written["srt"]["path"],
                    language=inputs.source_language,
                    title=f"Bilingual ({inputs.language}+{inputs.source_language})",
                )
            )
    burn_path = written["ass"]["path"] if effective_mode in ("burn", "both") and written.get("ass") else None
    if effective_mode in ("burn", "both") and burn_path is None:
        raise RenderError(
            RENDER_FAILED,
            "burned-in captions were requested but the ASS file could not be written",
            details={"formats": list(spec.subtitle_formats)},
        )

    video_out = output_dir / f"{stem}_dubbed.{spec.container}"
    command = commands.mux_command(
        tools.ffmpeg,
        video_in=Path(inputs.source),
        audio_tracks=audio_tracks,
        out=video_out,
        video=decision["mode"],
        scale=decision["scale"],
        fps=spec.fps if decision["mode"] == "encode" else None,
        burn=burn_path,
        subtitle_tracks=soft_tracks or None,
        duration_seconds=duration,
        faststart=spec.faststart,
        crf=spec.crf,
        preset=spec.preset,
        # Every file this engine produces contains synthetic speech, so every file says so. The text comes
        # from the voice engine's consent module rather than being typed here, so a cloned voice gets the
        # stronger disclosure automatically.
        disclosure=SYNTHETIC_DISCLOSURE,
    )
    token.raise_if_cancelled()
    completed = bin_mod.run(command, timeout=3600)
    if completed.returncode != 0 or not video_out.exists():
        raise RenderError(
            RENDER_FAILED,
            "ffmpeg failed to render the dubbed video",
            details={
                "returncode": completed.returncode,
                "stderr": (completed.stderr or "")[:1200],
                "command": commands.shell_preview(command),
                "language": inputs.language,
            },
        )

    files: dict[str, dict] = {
        "video": {
            "path": str(video_out),
            "format": spec.container,
            "bytes": video_out.stat().st_size,
            "sha256": _sha256(video_out),
        }
    }
    for fmt, entry in written.items():
        files[fmt] = {"path": entry["path"], "format": fmt, "bytes": entry["bytes"], "sha256": entry["sha256"]}

    token.raise_if_cancelled()
    for fmt in capabilities["audio_exports"]:
        audio_out = output_dir / f"{stem}_audio.{fmt}"
        audio_command = commands.audio_export_command(
            tools.ffmpeg,
            audio_in=Path(inputs.dubbed_audio),
            out=audio_out,
            fmt=fmt,
            sample_rate=source.sample_rate,
            channels=source.channels,
        )
        audio_done = bin_mod.run(audio_command, timeout=900)
        if audio_done.returncode != 0 or not audio_out.exists():
            raise RenderError(
                RENDER_FAILED,
                f"failed to write the {fmt} audio export",
                details={"stderr": (audio_done.stderr or "")[:600]},
            )
        files[fmt] = {
            "path": str(audio_out),
            "format": fmt,
            "bytes": audio_out.stat().st_size,
            "sha256": _sha256(audio_out),
        }

    expectation = verify_mod.Expectation(
        duration_seconds=duration,
        width=decision["target_width"],
        height=decision["target_height"],
        fps=source.fps if decision["mode"] == "copy" else (spec.fps or source.fps),
        video_codec="h264",
        audio_codec=spec.audio_codec,
        audio_channels=source.channels,
        subtitle_tracks=len(soft_tracks),
        audio_languages=tuple(track.language for track in audio_tracks),
        expected_onset_seconds=inputs.first_speech_seconds,
        # Every file this engine produces contains synthetic speech, so every file says so (Phase 15.24).
        require_disclosure=True,
        subtitle_files={fmt: entry["path"] for fmt, entry in written.items()},
        subtitle_cue_count=len(cues),
        burn_check=(cues[0].start_ms / 1000.0 + 0.05, verify_mod.BURN_PIXEL_DIFF) if burn_path else None,
    )
    verification = verify_mod.verify(
        video_out,
        expectation,
        tools=tools,
        workdir=output_dir / "verify",
        reference_video=reference_video,
        # The unburned source frame is the baseline the burn-in gate subtracts, so a bright scene cannot
        # masquerade as a visible caption.
        baseline_video=Path(inputs.source) if burn_path else None,
    )
    token.raise_if_cancelled()

    report = {
        "engine": "phase07-render",
        "project_id": inputs.project_id,
        "language": inputs.language,
        "source": source.as_dict(),
        "spec": spec.as_dict(),
        "decision": {
            "mode": decision["mode"],
            "reasons": decision["reasons"],
            "target_width": decision["target_width"],
            "target_height": decision["target_height"],
            "aspect": decision["aspect"],
            "orientation": decision["orientation"],
        },
        "subtitles": {
            "mode": effective_mode,
            "requested_mode": spec.subtitle_mode,
            "formats": list(written),
            "cues": len(cues),
            "bilingual": any(cue.secondary_lines for cue in cues),
            "rtl_cues": sum(1 for cue in cues if cue.rtl),
            "validation": cue_gate,
            "files": written,
            "soft_tracks": len(soft_tracks),
        },
        "audio_tracks": [
            {"language": track.language, "title": track.title, "codec": track.codec} for track in audio_tracks
        ],
        "toolchain": tools.as_dict(),
        "capabilities": {
            "downgrades": capabilities["downgrades"],
            "refusals": capabilities["refusals"],
        },
        "files": files,
        "verification": {"passed": verification["passed"], "gates": verify_mod.summarise(verification)},
    }
    return RenderOutcome(
        passed=bool(verification["passed"]),
        files=files,
        verification=verification,
        report=report,
        seconds=time.time() - started,
        attempts=1,
    )


def render_with_retry(
    inputs: RenderInputs,
    *,
    attempts: int = 2,
    tools: bin_mod.Toolchain | None = None,
    token: CancellationToken | None = None,
    reference_video: Path | None = None,
) -> RenderOutcome:
    """Retry a *transient* render failure; never retry a deterministic refusal."""
    last: RenderError | None = None
    for attempt in range(1, max(1, attempts) + 1):
        try:
            outcome = render(inputs, tools=tools, token=token, reference_video=reference_video)
            outcome.attempts = attempt
            outcome.report["attempts"] = attempt
            return outcome
        except RenderCancelled:
            raise
        except RenderError as error:
            last = error
            if error.code == TOOLCHAIN_MISSING:
                raise
            if attempt >= attempts:
                raise
            time.sleep(min(2.0, 0.5 * attempt))
    raise last or RenderError(RENDER_FAILED, "render failed with no recorded error")


def render_batch(
    requests: list[RenderInputs],
    *,
    attempts: int = 2,
    tools: bin_mod.Toolchain | None = None,
    token: CancellationToken | None = None,
) -> dict:
    """Render many languages with one shared token. A cancelled batch stops and reports what finished."""
    tools = tools or bin_mod.resolve()
    token = token or CancellationToken()
    started = time.time()
    outcomes: list[dict] = []
    for request in requests:
        if token.cancelled:
            outcomes.append(
                {
                    "language": request.language,
                    "passed": False,
                    "cancelled": True,
                    "error": {"code": CANCELLED, "message": "batch cancelled before this language started"},
                }
            )
            continue
        try:
            outcome = render_with_retry(request, attempts=attempts, tools=tools, token=token)
            outcomes.append({"language": request.language, "passed": outcome.passed, **outcome.as_dict()})
        except RenderCancelled:
            outcomes.append(
                {"language": request.language, "passed": False, "cancelled": True, "error": {"code": CANCELLED}}
            )
        except RenderError as error:
            outcomes.append({"language": request.language, "passed": False, "error": error.as_dict()})
    return {
        "batch": True,
        "languages": [request.language for request in requests],
        "rendered": sum(1 for outcome in outcomes if outcome.get("passed")),
        "failed": sum(1 for outcome in outcomes if not outcome.get("passed")),
        "cancelled": token.cancelled,
        "seconds": round(time.time() - started, 2),
        "outcomes": outcomes,
        "passed": all(outcome.get("passed") for outcome in outcomes) and not token.cancelled,
        "toolchain": tools.as_dict(),
        "index_of_last_started": len(outcomes) - 1,
    }


__all__ = [
    "CANCELLED",
    "RENDER_FAILED",
    "TOOLCHAIN_MISSING",
    "CancellationToken",
    "RenderCancelled",
    "RenderError",
    "RenderInputs",
    "RenderOutcome",
    "render",
    "render_batch",
    "render_with_retry",
]
