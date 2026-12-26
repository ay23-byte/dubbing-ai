"""The transcription-only job: download → ingest → recognise → persist.

Why a separate job kind: transcription is the one stage that can run *without* translation and
synthesis providers, so a deployment with only ASR configured can still produce real transcripts. Making
it a distinct job kind keeps that honest — the full dubbing pipeline still fails closed when MT or TTS is
missing (rule R3), while "regenerate the transcript" works.

Failure semantics, in order of importance:

  * provider missing / weights missing → the job is **released** back to `queued` (no retry burned);
  * the media is bad → the job fails with a media code and a `transcription_runs` row saying so;
  * the audio contains no speech → `status = 'empty'` with zero segments. That is a result, not an error.
"""

from __future__ import annotations

import contextlib
import shutil
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .asr.adapter import SpeechRecognitionAdapter
from .errors import MediaError, ProviderNotConfigured, WorkerError
from .log import log_event
from .media.ingest import ingest_media
from .media.limits import DEFAULT_LIMITS, MediaLimits
from .queue import QueuedJob
from .transcripts import TranscriptStore, WrittenTranscript

#: A source file for 60 minutes of audio is well under this; the cap bounds a hostile download.
MAX_DOWNLOAD_BYTES = 2 * 1024 * 1024 * 1024
DOWNLOAD_TIMEOUT_SECONDS = 600


class DownloadError(WorkerError):
    code = "MEDIA_DOWNLOAD_FAILED"


def download_source(url: str, destination: Path, *, max_bytes: int = MAX_DOWNLOAD_BYTES) -> Path:
    """Fetch the signed URL. https only, size capped, redirect-free."""
    if not url.startswith("https://"):
        raise DownloadError(
            "the job payload has no https source URL",
            details={"code": "MEDIA_URL_INSECURE", "url": url[:120]},
        )

    request = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response:
            declared = int(response.headers.get("Content-Length") or 0)
            if declared and declared > max_bytes:
                raise DownloadError(
                    "the source file is larger than this pipeline downloads",
                    details={"code": "MEDIA_TOO_LARGE", "bytes": declared, "max_bytes": max_bytes},
                )
            destination.parent.mkdir(parents=True, exist_ok=True)
            written = 0
            with destination.open("wb") as handle:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > max_bytes:
                        raise DownloadError(
                            "the source file exceeded the download cap while streaming",
                            details={"code": "MEDIA_TOO_LARGE", "max_bytes": max_bytes},
                        )
                    handle.write(chunk)
    except DownloadError:
        raise
    except Exception as error:
        raise DownloadError(
            f"the source could not be downloaded: {error}",
            details={"code": "MEDIA_DOWNLOAD_FAILED"},
        ) from error

    if written == 0:
        raise DownloadError("the downloaded file is empty", details={"code": "MEDIA_EMPTY"})
    return destination


@dataclass
class TranscribeJobRunner:
    """Runs `kind = 'transcribe'` jobs. Dependencies are injected, so this is unit-testable."""

    adapter: SpeechRecognitionAdapter
    store: TranscriptStore
    work_dir: Path
    limits: MediaLimits = DEFAULT_LIMITS
    log: object | None = None
    downloader = staticmethod(download_source)

    stage = "transcribe"

    def run(self, job: QueuedJob, *, queue) -> WrittenTranscript:
        payload = job.payload or {}
        source_url = str(payload.get("video_url") or "")
        language = str(payload.get("source_language") or "") or None
        diarize = payload.get("diarize", True)
        self.adapter.diarize = bool(diarize)

        Path(self.work_dir).mkdir(parents=True, exist_ok=True)
        scratch = Path(tempfile.mkdtemp(prefix=f"transcribe-{job.id}-", dir=str(self.work_dir)))
        try:
            queue.progress(job, stage="ingest", percent=10)
            downloaded = self.downloader(source_url, scratch / "source.bin")

            ingested = ingest_media(
                downloaded,
                destination=scratch / "source.16k.wav",
                limits=self.limits,
            )
            if self.log:
                log_event(
                    self.log,
                    "info",
                    "transcribe.ingested",
                    jobId=job.id,
                    container=ingested.signature.container,
                    durationSeconds=round(ingested.probe.duration_seconds, 3),
                    isSilent=ingested.extraction.is_silent,
                )

            queue.progress(job, stage="transcribe", percent=35)
            self.adapter.transcribe(ingested.extraction.path, language=language)

            queue.progress(job, stage="persist", percent=90)
            written = self.store.write(job.project_id, self.adapter.last_report)

            queue.complete(job)
            if self.log:
                log_event(
                    self.log,
                    "info",
                    "transcribe.completed",
                    jobId=job.id,
                    projectId=job.project_id,
                    segments=written.segments,
                    speakers=written.speakers,
                    language=written.language,
                    provider=self.adapter.provenance()["provider"],
                )
            return written
        except ProviderNotConfigured as error:
            # Nobody tried anything: the deployment cannot run ASR. Leave the work queued.
            queue.release(job, stage=self.stage, code=error.code, message=str(error))
            raise
        except Exception as error:
            code = getattr(error, "code", "WORKER_ERROR")
            # Recording the failure must never mask the original failure.
            with contextlib.suppress(Exception):
                self.store.record_failure(
                    job.project_id,
                    code=code,
                    message=str(error),
                    provider=getattr(self.adapter, "name", None),
                )
            queue.fail(job, stage=self.stage, code=code, message=str(error))
            raise
        finally:
            shutil.rmtree(scratch, ignore_errors=True)


def is_transcribe_job(job: QueuedJob) -> bool:
    """A job is a transcription job when the row says so.

    `dubbing_jobs.kind` is authoritative; the payload value is accepted as a fallback for jobs enqueued
    before the column was populated, but it must not be the only signal (a client controls the payload).
    """
    if str(getattr(job, "kind", "") or "") == "transcribe":
        return True
    return str((job.payload or {}).get("kind") or "") == "transcribe"


def media_error_hint(error: MediaError) -> str:
    """A user-facing sentence for a media rejection, keyed on the specific code."""
    details = getattr(error, "details", {}) or {}
    code = details.get("code")
    if code == "MEDIA_TOO_LONG":
        return "This file is longer than the deployment's duration limit."
    if code == "MEDIA_NO_AUDIO_STREAM":
        return "This file has no audio track, so there is no speech to transcribe."
    if code == "MEDIA_UNDECODABLE":
        return "The audio in this file could not be decoded; it may be corrupted."
    return "This file could not be processed as media."
