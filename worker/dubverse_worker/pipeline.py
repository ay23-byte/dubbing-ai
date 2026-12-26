"""The dubbing pipeline.

Stage order is fixed and each stage records progress *before* doing the work, so a crashed job can
be diagnosed from the last recorded stage (`job_events` + `jobs.stage`).

Nothing here invents data:

  * the media is probed with ffprobe — duration, codecs and stream presence come from the file;
  * transcripts and translations come from adapters or the job fails with
    `PROVIDER_NOT_CONFIGURED`;
  * there is no fallback transcript, no fixed split of the duration, no placeholder audio (rule R1).
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .adapters import AdapterSet, MissingAdapter, Segment
from .errors import MediaError, ProviderNotConfigured
from .ffmpeg import Ffmpeg, MediaInfo
from .log import log_event
from .queue import JobQueue, QueuedJob

STAGES: tuple[tuple[str, str], ...] = (
    ("ingest", "Validating the source media"),
    ("separate", "Separating vocals from background audio"),
    ("transcribe", "Transcribing the original speech"),
    ("translate", "Translating into the target language"),
    ("synthesize", "Generating the dubbed speech"),
    ("mux", "Muxing the dubbed audio back into the video"),
)


@dataclass
class JobResult:
    media: MediaInfo
    segments: list[Segment] = field(default_factory=list)
    dubbed_video: str | None = None
    dubbed_audio: str | None = None


def required_stages(adapters: AdapterSet) -> tuple[str, ...]:
    """Which pipeline stages this job needs, given what the deployment can do."""
    stages = ["ingest", "transcribe", "translate", "synthesize", "mux"]
    if not isinstance(adapters.separation, MissingAdapter):
        stages.insert(1, "separate")
    return tuple(stages)


def assert_can_process(adapters: AdapterSet) -> None:
    """Fail *before* mutating anything if any metered stage lacks an adapter (rule R3)."""
    missing = [stage for stage in ("asr", "mt", "tts") if isinstance(getattr(adapters, stage), MissingAdapter)]
    if missing:
        raise ProviderNotConfigured(
            "pipeline",
            "no adapter is available for: "
            + ", ".join(missing)
            + " — the job stays queued instead of producing placeholder output",
        )


@dataclass
class Pipeline:
    ffmpeg: Ffmpeg
    adapters: AdapterSet
    work_dir: Path
    on_stage: Callable[[str, int], None] = lambda stage, percent: None

    def run(self, job: QueuedJob) -> JobResult:
        assert_can_process(self.adapters)

        source_url = str(job.payload.get("video_url") or "")
        if not source_url.startswith("https://"):
            raise MediaError("the job payload has no https source URL", details={"video_url": source_url})

        target_language = str(job.payload.get("target_language") or "")
        source_language = str(job.payload.get("source_language") or "en")
        voice = job.payload.get("voice_id")

        job_dir = self.work_dir / job.id
        job_dir.mkdir(parents=True, exist_ok=True)

        self.on_stage("ingest", 5)
        media = self.ffmpeg.probe(source_url)
        if not media.has_audio:
            raise MediaError("the source media has no audio track to dub")

        self.on_stage("transcribe", 20)
        audio = self.ffmpeg.extract_audio(source_url, str(job_dir / "source.wav"))
        segments = self.adapters.asr.transcribe(audio, language=source_language)
        if not segments:
            raise MediaError("transcription returned no speech segments")

        self.on_stage("translate", 45)
        translated = self.adapters.mt.translate(segments, source=source_language, target=target_language)

        self.on_stage("synthesize", 65)
        dubbed_segments: list[Path] = []
        for segment in translated:
            destination = job_dir / f"segment-{segment.index:04d}.wav"
            dubbed_segments.append(
                self.adapters.tts.synthesize(
                    segment.translated_text,
                    language=target_language,
                    voice=str(voice) if voice else "default",
                    destination=destination,
                )
            )

        self.on_stage("mux", 85)
        dubbed_audio = self._concat(dubbed_segments, job_dir / "dubbed.wav")
        dubbed_video = self.ffmpeg.mux(str(source_url), str(dubbed_audio), str(job_dir / "dubbed.mp4"))

        return JobResult(
            media=media,
            segments=translated,
            dubbed_video=str(dubbed_video),
            dubbed_audio=str(dubbed_audio),
        )

    def _concat(self, parts: list[Path], destination: Path) -> Path:
        """Concatenate segment audio losslessly using ffmpeg's concat demuxer."""
        if not parts:
            raise MediaError("no synthesized audio to concatenate")
        list_file = destination.with_suffix(".txt")
        list_file.write_text("".join(f"file '{part.as_posix()}'\n" for part in parts), encoding="utf-8")
        self.ffmpeg._run(
            ["-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(list_file), "-c", "copy", str(destination)],
            stage="audio concatenation",
        )
        return destination

    def cleanup(self, job: QueuedJob) -> None:
        shutil.rmtree(self.work_dir / job.id, ignore_errors=True)


def run_job(job: QueuedJob, *, queue: JobQueue, pipeline: Pipeline, log=None) -> JobResult | None:
    """Execute one job and record the outcome. Returns the result, or `None` when it failed.

    Failure semantics: the error code and stage are written to the job row so the API can show the
    user *why* nothing was produced. A failure never marks a job succeeded.
    """
    stage = "ingest"
    try:
        result = pipeline.run(job)
        queue.complete(job)
        if log:
            log_event(
                log,
                "info",
                "job.completed",
                jobId=job.id,
                correlationId=job.correlation_id,
                segments=len(result.segments),
            )
        return result
    except Exception as error:
        code = getattr(error, "code", "WORKER_ERROR")
        stage = getattr(error, "stage", stage)
        status = queue.fail(job, stage=stage, code=code, message=str(error))
        if log:
            log_event(
                log,
                "error",
                "job.failed",
                jobId=job.id,
                correlationId=job.correlation_id,
                stage=stage,
                code=code,
                status=status,
                error=str(error),
            )
        return None
    finally:
        pipeline.cleanup(job)
