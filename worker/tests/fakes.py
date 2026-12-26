"""TEST-ONLY doubles (rule R2).

Nothing in this module is importable from the production package: it lives under `tests/` and is
never referenced by `dubverse_worker/*`. The queue, FFmpeg wrapper and provider adapters are all
injected into the pipeline, which is why these can substitute for the real ones without weakening it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from dubverse_worker.adapters import Segment
from dubverse_worker.ffmpeg import MediaInfo
from dubverse_worker.queue import QueuedJob


class FakeQueue:
    """Records every call. `jobs` is the script of what `claim()` will return, in order."""

    def __init__(self, jobs: list[QueuedJob] | None = None, *, ready_error: Exception | None = None) -> None:
        self.jobs = list(jobs or [])
        self.calls: list[tuple[str, dict]] = []
        self.ready_error = ready_error
        self.fail_status = "queued"

    # --- JobQueue protocol -------------------------------------------------------------------
    def claim(self, kind: str | None = None) -> QueuedJob | None:
        """`kind` is recorded: a typed claim is how a translate-only worker avoids taking ASR work."""
        self.calls.append(("claim", {"kind": kind}))
        if kind is None:
            return self.jobs.pop(0) if self.jobs else None
        for index, job in enumerate(self.jobs):
            if getattr(job, "kind", "") == kind:
                return self.jobs.pop(index)
        return None

    def progress(self, job: QueuedJob, *, stage: str, percent: int) -> None:
        self.calls.append(("progress", {"job": job.id, "stage": stage, "percent": percent}))

    def complete(self, job: QueuedJob) -> None:
        self.calls.append(("complete", {"job": job.id}))

    def fail(self, job: QueuedJob, *, stage: str, code: str, message: str) -> str:
        self.calls.append(("fail", {"job": job.id, "stage": stage, "code": code, "message": message}))
        return self.fail_status

    def ready(self) -> str:
        if self.ready_error:
            raise self.ready_error
        self.calls.append(("ready", {}))
        return "jobs table present"

    def named(self, name: str) -> list[dict]:
        return [args for call, args in self.calls if call == name]


@dataclass
class FakeFfmpeg:
    media: MediaInfo = field(
        default_factory=lambda: MediaInfo(
            duration_seconds=12.5, format_name="mov,mp4", video_codec="h264", audio_codec="aac", width=1920, height=1080
        )
    )
    calls: list[tuple[str, str]] = field(default_factory=list)

    def probe(self, source: str) -> MediaInfo:
        self.calls.append(("probe", source))
        return self.media

    def extract_audio(self, source: str, destination: str) -> Path:
        self.calls.append(("extract_audio", source))
        Path(destination).write_bytes(b"RIFFfake")
        return Path(destination)

    def mux(self, video: str, audio: str, destination: str) -> Path:
        self.calls.append(("mux", video))
        Path(destination).write_bytes(b"fake-mp4")
        return Path(destination)

    def _run(self, args: list[str], *, stage: str) -> None:
        self.calls.append((f"run:{stage}", " ".join(args)))

    def availability(self) -> str:
        self.calls.append(("availability", ""))
        return "ffmpeg version fake"


class FakeAsr:
    name = "fake-asr"

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def transcribe(self, audio_path: Path, *, language: str) -> list[Segment]:
        self.calls.append({"path": str(audio_path), "language": language})
        return [
            Segment(index=1, start_seconds=0.0, end_seconds=1.5, source_text="Hello"),
            Segment(index=2, start_seconds=1.5, end_seconds=3.0, source_text="world"),
        ]


class FakeMt:
    name = "fake-mt"

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def translate(self, segments: list[Segment], *, source: str, target: str) -> list[Segment]:
        self.calls.append({"count": len(segments), "source": source, "target": target})
        return [
            Segment(
                index=segment.index,
                start_seconds=segment.start_seconds,
                end_seconds=segment.end_seconds,
                source_text=segment.source_text,
                translated_text=f"[{target}] {segment.source_text}",
            )
            for segment in segments
        ]


class FakeTts:
    name = "fake-tts"

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def synthesize(self, text: str, *, language: str, voice: str, destination: Path) -> Path:
        self.calls.append({"text": text, "language": language, "voice": voice})
        destination.write_bytes(b"RIFFsegment")
        return destination


def make_job(**overrides) -> QueuedJob:
    payload = {
        "project_id": 7,
        "target_language": "hi",
        "source_language": "en",
        "voice_id": 3,
        "video_url": "https://example.com/source.mp4",
    }
    payload.update(overrides.pop("payload", {}))
    return QueuedJob(
        id=overrides.pop("id", "11111111-1111-1111-1111-111111111111"),
        project_id=overrides.pop("project_id", 7),
        owner_email=overrides.pop("owner_email", "a@example.com"),
        correlation_id=overrides.pop("correlation_id", "req-123"),
        attempts=overrides.pop("attempts", 1),
        payload=payload,
        kind=overrides.pop("kind", "dub"),
    )
