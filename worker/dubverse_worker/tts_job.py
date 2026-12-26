"""The `synthesize` job: translated segments → verified WAV clips → a run row that explains them.

Job payload (`dubbing_jobs.payload`):

```json
{
  "language": "hi",                     // required: the language to speak
  "tone": "formal",                      // optional, default neutral
  "emotion": "warm",                     // optional, default neutral
  "rate": 1.0,                           // optional, 0.8-1.2
  "voices": {"SPK_1": "kokoro:hf_alpha"},// optional per-speaker preference
  "segment_ids": [3, 8],                 // optional: re-render only these
  "only_flagged": true,                  // optional: re-render what QA flagged
  "regeneration_rounds": 1,              // optional, bounded
  "pronunciations": true                 // optional: use the workspace dictionary
}
```

Failure semantics, deliberately the same as the transcription and translation jobs:

  * **no provider configured / no model on disk** → the job is **released** back to `queued`, no run row
    claims success, and the reason names what is missing (`TTS_PROVIDER_NOT_CONFIGURED`);
  * **a segment fails QA after regeneration** → the job fails with `TTS_SEGMENTS_UNRESOLVED` and the run row
    lists the unresolved segment ids. A track with a silent or hallucinated line is not a successful dub;
  * **the language has no voice** → the job fails immediately with `TTS_UNSUPPORTED_LANGUAGE`, before any
    model is loaded, because rendering one line in the wrong language to "see how it sounds" wastes time and
    produces audio somebody might ship.

What this job will *not* do: mark a language verified. Verification is a measurement recorded in
`docs/phase05/`, and `--asr` here only gives the QA stage something to listen with.
"""

from __future__ import annotations

import contextlib
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .asr.providers.pocketsphinx_provider import PocketsphinxProvider
from .errors import ProviderNotConfigured, WorkerError
from .log import log_event
from .queue import QueuedJob
from .tts.audio import encode_wav
from .tts.cache import SynthesisCache
from .tts.capabilities import DEFAULT_REGISTRY, require_language
from .tts.consent import ConsentRegistry
from .tts.qa import resample_for_asr
from .tts.regenerate import regenerate_defects, unresolved_summary
from .tts.registry import ProviderChain
from .tts.synth import EngineOptions, SynthSegment, VoiceEngine
from .tts.text import PronunciationDictionary
from .tts.types import TtsError
from .tts_store import VoiceRunStore, WrittenVoiceRun

#: Languages a PocketSphinx acoustic model in this repository can actually recognise. Used only for QA; a
#: language outside this set is reported `asr_unavailable`, never silently treated as passing.
PS_LANGUAGES = ("en-US", "en-GB")


class VoiceJobError(WorkerError):
    code = "TTS_JOB_FAILED"


def pocket_sphinx_transcriber() -> Callable[[Any, int, str], tuple[str, str] | None]:
    """A QA transcriber backed by PocketSphinx, or one that reports "unavailable" for other languages.

    Building it lazily matters: a deployment without the wheel must still be able to synthesise, with lexical
    QA honestly reported as not executed.
    """
    provider = PocketsphinxProvider()

    def transcribe(samples: Any, sample_rate: int, language: str) -> tuple[str, str] | None:
        if language not in PS_LANGUAGES:
            return None
        audio, _rate = resample_for_asr(samples, sample_rate, 16000)
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as handle:
            handle.write(encode_wav(audio, 16000))
            path = handle.name
        try:
            result = provider.transcribe(path)
        finally:
            with contextlib.suppress(OSError):
                Path(path).unlink()
        text = " ".join(segment.text for segment in result.segments).strip()
        return (text, result.provider) if text else None

    return transcribe


@dataclass
class SynthesizeJobRunner:
    """Runs `kind = 'synthesize'` jobs. Everything is injected, so this is unit-testable."""

    chain: ProviderChain
    store: VoiceRunStore
    work_dir: Path | str = "."
    cache: SynthesisCache | None = None
    transcribe: Callable[[Any, int, str], tuple[str, str] | None] | None = None
    consents: ConsentRegistry | None = None
    log: object | None = None
    stage: str = "synthesize"
    object_prefix: str = "voice"
    #: True once a QA transcriber has been built (PocketSphinx import is not free).
    _transcriber_ready: bool = field(default=False, init=False, repr=False)

    # ------------------------------------------------------------------ entry point
    def run(self, job: QueuedJob, *, queue) -> WrittenVoiceRun | None:
        payload = dict(job.payload or {})
        try:
            language = self._language(payload)
            segments = self._segments(job, language, payload)
        except TtsError as error:
            # A job that names no language, or one this deployment has no voice for, fails now with a code
            # rather than sitting `running` until its lease expires.
            self._record_failure(job, str(payload.get("language") or "und"), error)
            queue.fail(job, stage=self.stage, code=error.code, message=error.message)
            raise
        if not segments:
            # Nothing to say is a result: complete cleanly and say why, rather than fail.
            queue.complete(job)
            if self.log:
                log_event(self.log, "warn", "synthesize.empty", jobId=job.id, language=language)
            return None

        options = self._options(job, payload, language)
        engine = VoiceEngine(
            self.chain,
            cache=self.cache,
            transcribe=self._transcriber(),
        )
        queue.progress(job, stage=self.stage, percent=10)
        try:
            report = engine.run(segments, options)
        except ProviderNotConfigured as error:
            # Release rather than fail: a deployment with no voice provider has not attempted anything, and
            # burning a retry on a missing model would exhaust the job's attempts without changing the cause.
            _release(queue, job, self.stage, error.code, str(error))
            raise
        except TtsError as error:
            self._record_failure(job, language, error)
            queue.fail(job, stage=self.stage, code=error.code, message=error.message)
            raise

        rounds = int(payload.get("regeneration_rounds", 1) or 0)
        if rounds and any(result.status != "ok" for result in report.segments):
            queue.progress(job, stage=self.stage, percent=60)
            report, log = regenerate_defects(engine, report, segments, options, rounds=rounds,
                                             include_warnings=True)
            report.checks.append({"check": "regeneration_policy", "executed": True,
                                  "detail": f"{log.rounds} round(s)", "flagged": len(log.unresolved)})
        else:
            log = None

        queue.progress(job, stage=self.stage, percent=80)
        object_keys = self._write_clips(job, report, segments)
        written = self.store.write_run(
            job.project_id,
            report,
            segments,
            language=language,
            spoken_language=_spoken_language(language),
            tone=options.tone,
            emotion=options.emotion,
            rate=options.rate,
            object_keys=object_keys,
            voice_row_ids=payload.get("voice_row_ids") or {},
            cost_usd=None,
            cost_status="free" if not _is_metered(self.chain.primary()) else "unknown",
            consistency=_consistency(report),
        )

        if report.unresolved:
            summary = unresolved_summary(report, log) if log else {"unresolved": report.unresolved}
            error = VoiceJobError(
                f"{len(report.unresolved)} segment(s) still fail QA after regeneration: {report.unresolved}",
                details={"code": "TTS_SEGMENTS_UNRESOLVED", "run_id": written.run_id, **summary},
            )
            queue.fail(job, stage=self.stage, code=error.code, message=error.message)
            raise error

        queue.complete(job)
        if self.log:
            log_event(
                self.log,
                "info",
                "synthesize.completed",
                jobId=job.id,
                projectId=job.project_id,
                runId=written.run_id,
                language=language,
                segments=written.clips,
                status=written.status,
                cacheHits=report.usage.cache_hits,
            )
        return written

    # ------------------------------------------------------------------ pieces
    def _language(self, payload: dict[str, Any]) -> str:
        raw = str(payload.get("language") or payload.get("target_language") or "").strip()
        if not raw:
            raise TtsError(
                "the synthesize job names no language",
                details={"code": "TTS_UNSUPPORTED_LANGUAGE", "value": raw},
            )
        spoken = _spoken_language(raw)
        # Refuse before loading a model: a language with no voice cannot be rendered "approximately".
        capability = DEFAULT_REGISTRY.get(self.chain.primary().name)
        if capability is not None:
            require_language(capability, spoken)
        return raw

    def _segments(self, job: QueuedJob, language: str, payload: dict[str, Any]) -> list[SynthSegment]:
        rows = self.store.load_speech_segments(job.project_id, language)
        wanted = payload.get("segment_ids")
        keep = {int(value) for value in wanted} if wanted else None
        segments: list[SynthSegment] = []
        for row in rows:
            segment_id = int(row["segment_id"])
            if keep is not None and segment_id not in keep:
                continue
            text = (row.get("text") or "").strip()
            if not text:
                continue
            segments.append(
                SynthSegment(
                    segment_id=segment_id,
                    text=text,
                    speaker=row.get("speaker_label") or "SPK_1",
                    start_ms=int(row.get("start_ms") or 0),
                    end_ms=int(row.get("end_ms") or 0),
                )
            )
        return segments

    def _options(self, job: QueuedJob, payload: dict[str, Any], language: str) -> EngineOptions:
        dictionary = PronunciationDictionary()
        if payload.get("pronunciations"):
            with contextlib.suppress(Exception):
                dictionary = self.store.load_pronunciations(
                    self._workspace_id(job, payload), [_spoken_language(language)]
                )
        return EngineOptions(
            language=language,
            tone=str(payload.get("tone") or "neutral"),
            emotion=str(payload.get("emotion") or "neutral"),
            rate=float(payload.get("rate") or 1.0),
            max_attempts=int(payload.get("max_attempts") or 2),
            voice_preference={str(k): str(v) for k, v in (payload.get("voices") or {}).items()},
            pronunciation=dictionary,
            workspace_id=self._workspace_id(job, payload),
            purpose=str(payload.get("purpose") or "dubbing"),
            project_id=job.project_id,
        )

    def _workspace_id(self, job: QueuedJob, payload: dict[str, Any]) -> str:
        """Resolve the tenant for cache and dictionary scoping, from the payload or from the project row."""
        declared = str(payload.get("workspace_id") or "").strip()
        if declared:
            return declared
        with contextlib.suppress(Exception):
            found = self.store.workspace_id_for_project(job.project_id)
            if found:
                return found
        # A visible, non-secret fallback: cache entries scoped to a project are still isolated per project.
        return f"project-{job.project_id}"

    def _transcriber(self) -> Callable[[Any, int, str], tuple[str, str] | None] | None:
        """The QA recogniser, built on first use. Absent a recogniser, lexical QA reports not-executed."""
        if self.transcribe is not None or self._transcriber_ready:
            return self.transcribe
        self._transcriber_ready = True
        try:
            self.transcribe = pocket_sphinx_transcriber()
        except Exception as error:  # a missing recogniser degrades QA, it does not fail synthesis
            if self.log:
                log_event(self.log, "warn", "synthesize.asr_unavailable", reason=str(error)[:200])
        return self.transcribe

    def _write_clips(
        self, job: QueuedJob, report: Any, segments: Sequence[SynthSegment]
    ) -> dict[int, str]:
        """Write each clip's WAV bytes to the job's artefact directory and return its object key."""
        directory = Path(self.work_dir) / self.object_prefix / str(job.project_id) / str(job.id)
        directory.mkdir(parents=True, exist_ok=True)
        keys: dict[int, str] = {}
        for result in report.segments:
            if result.clip is None or result.clip.wav_bytes is None:
                continue
            path = directory / f"{result.segment_id:06d}.wav"
            path.write_bytes(result.clip.wav_bytes)
            keys[result.segment_id] = str(path.relative_to(Path(self.work_dir)))
        return keys

    def _record_failure(self, job: QueuedJob, language: str, error: TtsError) -> None:
        """Record the failure so review can explain it; never let bookkeeping mask the real error."""
        with contextlib.suppress(Exception):
            self.store.record_failure(job.project_id, error.code, error.message, language=language)


def _release(queue: Any, job: QueuedJob, stage: str, code: str, message: str) -> None:
    """Put the job back in the queue when the queue supports it; otherwise record the failure honestly."""
    release = getattr(queue, "release", None)
    if callable(release):
        release(job, stage=stage, code=code, message=message)
        return
    queue.fail(job, stage=stage, code=code, message=message)


def _is_metered(provider: Any) -> bool:
    """Hosted providers charge per character; local ones do not. Unknown counts as metered (no false "free")."""
    entry = getattr(provider, "capability_entry", None)
    if entry is None:
        entry = DEFAULT_REGISTRY.get(getattr(provider, "name", ""))
    return bool(getattr(entry, "metered", True)) if entry is not None else True


def _spoken_language(language: str) -> str:
    return "hi" if language == "hi-Latn" else language


def _consistency(report: Any) -> dict[int, float]:
    for check in report.checks:
        if check.get("check") == "speaker_consistency":
            similarity = check.get("similarity") or {}
            return {int(key): float(value) for key, value in similarity.items()}
    return {}


def is_synthesize_job(job: QueuedJob) -> bool:
    """`dubbing_jobs.kind` is authoritative; the payload is only a fallback for old rows."""
    if str(getattr(job, "kind", "") or "") == "synthesize":
        return True
    return str((job.payload or {}).get("kind") or "") == "synthesize"
