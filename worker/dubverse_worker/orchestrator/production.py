"""The production wiring for the twelve stages.

Each function here is deliberately thin: it calls a module that already exists (media probe/extract, the
render engine and verifier, the audio alignment/mastering engine, the provider adapters) and turns the result
into the checkpoint JSON the orchestrator stores. Two rules hold throughout:

* **No fake output.** A stage whose provider or model is missing raises `StageUnavailable`, so the job waits
  for a deployment that can run it. That is the same rule the earlier phases enforced; this file must not be
  the place where it is quietly broken to make the pipeline look complete.
* **Outputs are referenced, not copied.** A checkpoint records paths and digests, never megabytes of PCM.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from .stages import StageContext, StageFailed, StageRegistry, StageUnavailable


def _digest(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            hasher.update(block)
    return hasher.hexdigest()


def _require_file(context: StageContext, key: str) -> Path:
    raw = context.payload.get(key)
    if not raw:
        raise StageFailed("validate", f"the job payload has no {key}", code="MISSING_SOURCE", retryable=False)
    path = Path(str(raw))
    if not path.exists():
        raise StageFailed("validate", f"{key} does not exist: {path.name}", code="MISSING_SOURCE", retryable=False)
    return path


# ------------------------------------------------------------------ stages


def upload(context: StageContext) -> dict:
    """Confirm the source object is where the payload says it is.

    In production this is the storage hand-off that already happened through a signed upload; the pipeline's
    first job is to refuse to start on a key it cannot read. A local path is accepted so the worker can be
    exercised against real files without a bucket.
    """
    source = _require_file(context, "source_path")
    size = source.stat().st_size
    if size == 0:
        raise StageFailed("upload", "the source file is empty", code="EMPTY_SOURCE", retryable=False)
    return {
        "source_path": str(source),
        "bytes": size,
        "sha256": _digest(source),
        "storage": context.payload.get("storage", "local"),
        "object_key": context.payload.get("object_key"),
    }


def validate(context: StageContext) -> dict:
    """Probe the file: duration, codecs and stream presence come from the media itself."""
    from ..media.probe import probe_media

    source = Path(context.output("upload")["source_path"])
    probe = probe_media(source)
    if getattr(probe, "duration_seconds", 0) <= 0:
        raise StageFailed("validate", "the source media has no duration", code="UNREADABLE_MEDIA", retryable=False)
    has_audio = bool(getattr(probe, "audio_codec", None)) or bool(getattr(probe, "has_audio", False))
    if not has_audio:
        raise StageFailed("validate", "the source has no audio track to dub", code="NO_AUDIO_TRACK", retryable=False)
    return {
        "source_path": str(source),
        "duration_seconds": float(getattr(probe, "duration_seconds", 0.0)),
        "container": getattr(probe, "container", None),
        "video_codec": getattr(probe, "video_codec", None),
        "audio_codec": getattr(probe, "audio_codec", None),
        "width": getattr(probe, "width", None),
        "height": getattr(probe, "height", None),
        "sample_rate": getattr(probe, "sample_rate", None),
        "probed_by": getattr(probe, "backend", None),
    }


def extract(context: StageContext) -> dict:
    """Extract 16 kHz mono PCM for recognition, and keep the original track for the mix."""
    from ..media.extract import extract_audio

    source = Path(context.output("upload")["source_path"])
    destination = context.work_dir / "source.wav"
    context.report_progress(10)
    result = extract_audio(source, destination)
    context.report_progress(90)
    if not destination.exists() or destination.stat().st_size == 0:
        raise StageFailed("extract", "audio extraction produced no samples", code="EXTRACTION_EMPTY")
    return {
        "audio_path": str(destination),
        "sha256": _digest(destination),
        "sample_rate": getattr(result, "sample_rate", None),
        "duration_seconds": getattr(result, "duration_seconds", None),
        "backend": getattr(result, "backend", None),
    }


def _adapter(context: StageContext, provider: str):
    """Load a configured provider adapter, or report precisely why this deployment cannot run the stage."""
    from ..adapters import adapter_set_for_environment

    adapters = adapter_set_for_environment()
    from ..adapters import MissingAdapter

    adapter = getattr(adapters, provider, None)
    if adapter is None or isinstance(adapter, MissingAdapter):
        raise StageUnavailable(provider, f"no {provider} adapter is configured on this worker", needs=[provider])
    return adapter


def asr(context: StageContext) -> dict:
    adapter = _adapter(context, "asr")
    audio = context.output("extract")["audio_path"]
    language = str(context.payload.get("source_language") or "en")
    context.report_progress(5)
    segments = adapter.transcribe(audio, language=language)
    context.report_progress(95)
    if not segments:
        raise StageFailed("asr", "recognition returned no speech", code="NO_SPEECH")
    return {
        "segment_count": len(segments),
        "language": language,
        "segments": [
            {
                "index": int(getattr(segment, "index", position)),
                "start_ms": int(getattr(segment, "start_ms", 0)),
                "end_ms": int(getattr(segment, "end_ms", 0)),
                "text": str(getattr(segment, "text", "")),
                "speaker": getattr(segment, "speaker", None),
            }
            for position, segment in enumerate(segments)
        ],
    }


def diarize(context: StageContext) -> dict:
    adapter = _adapter(context, "diarize")
    audio = context.output("extract")["audio_path"]
    speakers = adapter.diarize(audio, segments=context.output("asr").get("segments", []))
    return {"speakers": speakers}


def translate(context: StageContext) -> dict:
    adapter = _adapter(context, "mt")
    target = str(context.payload.get("target_language") or "")
    if not target:
        raise StageFailed("translate", "the job payload has no target language", code="MISSING_TARGET", retryable=False)
    source = str(context.payload.get("source_language") or "en")
    context.report_progress(10)
    translated = adapter.translate(context.output("asr").get("segments", []), source=source, target=target)
    context.report_progress(90)
    return {
        "target_language": target,
        "segment_count": len(translated),
        "segments": translated,
    }


def synthesize(context: StageContext) -> dict:
    adapter = _adapter(context, "tts")
    target = str(context.payload.get("target_language") or "")
    voice = str(context.payload.get("voice_id") or "default")
    clips: list[dict] = []
    segments = list(context.output("translate").get("segments", []))
    if not segments:
        raise StageFailed("synthesize", "there is nothing to speak", code="NO_SEGMENTS")
    for position, segment in enumerate(segments):
        destination = context.work_dir / f"segment-{position:04d}.wav"
        adapter.synthesize(str(segment), language=target, voice=voice, destination=destination)
        if not destination.exists():
            raise StageFailed("synthesize", f"no audio was written for segment {position}", code="SYNTHESIS_EMPTY")
        clips.append({"index": position, "path": str(destination)})
        context.report_progress(int(round(100.0 * (position + 1) / len(segments))))
    return {"clip_count": len(clips), "clips": clips, "voice": voice}


def align(context: StageContext) -> dict:
    from ..audio.align import plan_alignment  # type: ignore[attr-defined]

    clips = context.output("synthesize").get("clips", [])
    segments = context.output("translate").get("segments", [])
    plan = plan_alignment(clips=clips, segments=segments)
    return {"placements": plan}


def mix(context: StageContext) -> dict:
    from ..audio.master import master_track  # type: ignore[attr-defined]

    placements = context.output("align").get("placements", [])
    source_audio = context.output("extract")["audio_path"]
    destination = context.work_dir / "dubbed_master.wav"
    result = master_track(placements=placements, original=source_audio, destination=destination)
    return {
        "mastered_path": str(destination),
        "sha256": _digest(destination),
        "loudness_lufs": getattr(result, "loudness_lufs", None),
        "true_peak_dbtp": getattr(result, "true_peak_dbtp", None),
    }


def render(context: StageContext) -> dict:
    """Render the dubbed media with the Phase 07 engine: real FFmpeg, real verification expectations."""
    from ..render import engine as render_engine
    from ..render import plan as render_plan

    source = Path(context.output("upload")["source_path"])
    mastered = Path(context.output("mix")["mastered_path"])
    spec = render_plan.RenderSpec(**context.payload.get("render_spec", {}))
    segments = context.output("translate").get("segments", [])
    context.report_progress(5)
    outcome = render_engine.render(
        render_engine.RenderInputs(
            project_id=context.project_id,
            source=source,
            dubbed_audio=mastered,
            segments=[segment for segment in segments if isinstance(segment, dict)],
            language=str(context.payload.get("target_language") or "en"),
            spec=spec,
            output_dir=context.work_dir / "render",
            duration_seconds=context.output("validate").get("duration_seconds"),
        )
    )
    context.report_progress(95)
    if not outcome.passed:
        failing = sorted(name for name, gate in outcome.verification["gates"].items() if not gate["passed"])
        raise StageFailed("render", f"the render failed verification: {', '.join(failing)}", code="RENDER_UNVERIFIED")
    return {
        "video": outcome.files["video"],
        "files": {name: entry for name, entry in outcome.files.items()},
        "decision": outcome.report.get("decision"),
        "soft_tracks": int((outcome.report.get("subtitles") or {}).get("soft_tracks") or 0),
        "language": str(context.payload.get("target_language") or "en"),
        "gates": {name: gate["passed"] for name, gate in outcome.verification["gates"].items()},
        "seconds": outcome.seconds,
    }


def verify(context: StageContext) -> dict:
    """Re-open the rendered file and re-run the gates, independently of the render stage's own report.

    The expectation is built from what was *rendered* — the decision's target frame size, the duration the mux
    was clipped to, the tracks the render says it wrote — and from the source probe, never from the job's
    wishes. A mismatch is the point: this stage exists to disagree with `render` when the file is wrong.
    """
    from ..render import bin as bin_module
    from ..render import verify as verify_module

    rendered: dict[str, Any] = context.output("render")
    video = Path(rendered["video"]["path"])
    if not video.exists():
        raise StageFailed("verify", "the rendered video is missing", code="ARTIFACT_MISSING", retryable=False)
    decision = rendered.get("decision") or {}
    probe = context.output("validate")
    soft_tracks = int(rendered.get("soft_tracks") or 0)
    expectation = verify_module.Expectation(
        duration_seconds=float(probe.get("duration_seconds") or 0.0) or None,
        width=int(decision.get("target_width") or probe.get("width") or 0) or None,
        height=int(decision.get("target_height") or probe.get("height") or 0) or None,
        fps=None,  # frame rate is preserved or re-timed by the render; `codec_and_resolution` checks the size
        audio_channels=1,
        audio_languages=(str(rendered.get("language") or "en"),),
        subtitle_tracks=soft_tracks,
        subtitle_files={},
        duration_tolerance_seconds=0.5,
    )
    tools = bin_module.resolve()
    result = verify_module.verify(video, expectation, tools=tools, workdir=context.work_dir / "verify")
    if not result["passed"]:
        problems = {name: gate.get("problems") for name, gate in result["gates"].items() if not gate.get("passed")}
        raise StageFailed(
            "verify",
            "independent verification failed: " + json.dumps(problems, default=str)[:800],
            code="VERIFY_FAILED",
        )
    return {
        "passed": True,
        "gates": {name: gate["passed"] for name, gate in result["gates"].items()},
        "probe": result["probe"],
        "reader": result["probe"].get("reader"),
    }


def export(context: StageContext) -> dict:
    """Hand the verified artefacts over: the file list and digests the API records as export rows."""
    rendered = context.output("render")
    verified = context.output("verify")
    if not verified.get("passed"):
        raise StageFailed(
            "export", "refusing to export an unverified render", code="EXPORT_UNVERIFIED", retryable=False
        )
    artifacts = []
    for name, entry in (rendered.get("files") or {}).items():
        path = Path(str(entry.get("path", "")))
        if not path.exists():
            raise StageFailed("export", f"artifact {name} is missing", code="ARTIFACT_MISSING", retryable=False)
        artifacts.append(
            {
                "name": name,
                "path": str(path),
                "bytes": path.stat().st_size,
                "sha256": entry.get("sha256") or _digest(path),
            }
        )
    if not any(artifact["name"] == "video" for artifact in artifacts):
        raise StageFailed("export", "there is no video to export", code="ARTIFACT_MISSING", retryable=False)
    return {"artifacts": artifacts, "gates": verified.get("gates", {})}


PRODUCTION_STAGES: StageRegistry = {
    "upload": upload,
    "validate": validate,
    "extract": extract,
    "asr": asr,
    "diarize": diarize,
    "translate": translate,
    "synthesize": synthesize,
    "align": align,
    "mix": mix,
    "render": render,
    "verify": verify,
    "export": export,
}
