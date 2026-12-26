"""File-level transcription: VAD → chunk → decode → reconcile → segment → diarize → verify.

This is the layer the pipeline calls. It owns the decisions that must be identical whatever engine is
configured, and it records what it actually did so the transcript row can carry the provenance:

  * which engine and model produced the text (never a bare string);
  * the detected or requested language, and its probability where the engine reports one;
  * how many chunks, and the VAD detector used;
  * measured speech ratio and real-time factor.

Silence is handled by *not calling the model*: a file with no speech above the noise floor yields zero
segments and `speech_detected: false`. That is a fact about the audio, not a placeholder.
"""

from __future__ import annotations

import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from .chunking import MAX_CHUNK_SECONDS, Chunk, enforce_monotonic, plan_chunks, reconcile_chunks
from .diarization import DiarizationResult, classify_diarizer, diarize_segments
from .providers.audio_io import read_samples, write_slice
from .segmenter import DEFAULT_POLICY, SegmentPolicy, segment_words
from .types import AsrError, AsrResult, AsrSegment
from .vad import detect_regions, silence_ratio

#: Languages that the pipeline is expected to serve. Presence here does not imply the configured engine
#: supports them — the engine decides and the capability report states it.
TARGET_LANGUAGES = ("en", "hi", "es", "ja")


@dataclass
class TranscriptionReport:
    """Diagnostics for the evaluation harness and the job log."""

    result: AsrResult
    chunks: list[Chunk]
    vad_detector: str
    speech_seconds: float
    silent_ratio: float
    realtime_factor: float
    diarization: DiarizationResult | None = None
    timings: dict = field(default_factory=dict)

    def as_record(self) -> dict:
        record = self.result.as_record()
        record["diagnostics"] = {
            "vad_detector": self.vad_detector,
            "chunks": [chunk.as_record() for chunk in self.chunks],
            "speech_seconds": round(self.speech_seconds, 3),
            "silent_ratio": round(self.silent_ratio, 4),
            "realtime_factor": round(self.realtime_factor, 4),
            "timings": {name: round(value, 4) for name, value in self.timings.items()},
        }
        if self.diarization is not None:
            record["diagnostics"]["diarization"] = self.diarization.as_record()
        return record


def transcribe_file(
    audio_path: str | Path,
    provider,
    *,
    language: str | None = None,
    diarize: bool = False,
    max_speakers: int = 2,
    use_vad: bool = True,
    chunk_seconds: float = MAX_CHUNK_SECONDS,
    policy: SegmentPolicy = DEFAULT_POLICY,
    work_dir: str | Path | None = None,
) -> TranscriptionReport:
    """Transcribe one 16 kHz mono WAV end to end."""
    audio = Path(audio_path)
    if not audio.is_file():
        raise AsrError("the audio to transcribe does not exist", details={"code": "ASR_INPUT_MISSING"})

    started = time.perf_counter()
    samples, sample_rate = read_samples(audio)
    duration = len(samples) / sample_rate if sample_rate else 0.0
    if duration <= 0:
        raise AsrError("the audio is empty", details={"code": "ASR_EMPTY_AUDIO"})

    regions, detector = detect_regions(samples, sample_rate, prefer_silero=False) if use_vad else ([], "disabled")
    speech_seconds = sum(region.duration for region in regions)

    vad_finished = time.perf_counter()

    # No detected speech: no model call, no invented text.
    if use_vad and not regions:
        result = AsrResult(
            provider=getattr(provider, "name", "unknown"),
            model=getattr(provider, "model", "unknown"),
            language=language or getattr(provider, "language", "und"),
            segments=(),
            duration_seconds=duration,
            chunked=False,
            chunks=0,
            metadata={"speech_detected": False, "vad_detector": detector},
        )
        return TranscriptionReport(
            result=result,
            chunks=[],
            vad_detector=detector,
            speech_seconds=0.0,
            silent_ratio=1.0,
            realtime_factor=0.0,
            timings={"vad": vad_finished - started},
        )

    chunks = plan_chunks(regions, duration, max_chunk_seconds=chunk_seconds) if use_vad else [
        Chunk(index=0, start=0.0, end=duration)
    ]

    detected_language = language
    language_probability: float | None = None
    per_chunk: list[tuple[Chunk, list[AsrSegment]]] = []
    engine_model = getattr(provider, "model", "unknown")
    chunk_timings: list[float] = []

    with tempfile.TemporaryDirectory(prefix="asr-", dir=str(work_dir) if work_dir else None) as scratch:
        for chunk in chunks:
            slice_path = write_slice(audio, Path(scratch) / f"chunk-{chunk.index:03d}.wav", chunk.start, chunk.end)
            chunk_started = time.perf_counter()
            result = provider.transcribe(
                slice_path,
                language=detected_language,
                language_hint=detected_language,
            )
            chunk_timings.append(time.perf_counter() - chunk_started)

            if detected_language is None and getattr(result, "language", None) not in (None, "und"):
                # First real detection wins for the remainder of the file.
                detected_language = result.language
                language_probability = getattr(result, "language_probability", None)
            engine_model = getattr(result, "model", engine_model)
            per_chunk.append((chunk, list(result.segments)))

    decode_finished = time.perf_counter()

    reconciled = reconcile_chunks(per_chunk, duration)
    words = [word for segment in reconciled for word in segment.words]
    if words:
        segments = segment_words(words, language=detected_language or "en", policy=policy)
        # Keep speaker labels attached to the segments they came from when the provider supplied them.
        segments = enforce_monotonic(segments, duration)
    else:
        segments = enforce_monotonic(reconciled, duration)

    diarization: DiarizationResult | None = None
    if diarize and segments:
        method = classify_diarizer()
        if method == "none":
            diarization = None
        elif method == "clustered":
            diarization = diarize_segments(list(segments), samples, sample_rate, max_speakers=max_speakers)
            segments = list(diarization.segments)
        elif method == "pyannote":  # pragma: no cover - requires gated weights
            import os

            from .diarization import PyannoteDiarizer

            diarizer = PyannoteDiarizer(token=os.environ.get("HF_TOKEN"))
            diarization = diarizer.diarize(str(audio), list(segments))
            segments = list(diarization.segments)

    finished = time.perf_counter()

    result = AsrResult(
        provider=getattr(provider, "name", "unknown"),
        model=engine_model,
        language=detected_language or "und",
        language_probability=language_probability,
        segments=tuple(segments),
        duration_seconds=duration,
        chunked=len(chunks) > 1,
        chunks=len(chunks),
        metadata={
            "speech_detected": bool(segments),
            "vad_detector": detector,
            "vad_used": use_vad,
            "words": len(words),
            "speakers": diarization.speakers if diarization else 0,
            "diarization": diarization.method if diarization else "disabled",
        },
    )

    return TranscriptionReport(
        result=result,
        chunks=chunks,
        vad_detector=detector,
        speech_seconds=speech_seconds,
        silent_ratio=silence_ratio(regions, duration) if use_vad else 0.0,
        realtime_factor=finished - started,
        diarization=diarization,
        timings={
            "vad": vad_finished - started,
            "decode": decode_finished - vad_finished,
            "diarize": finished - decode_finished,
            "per_chunk": sum(chunk_timings),
            "total": finished - started,
        },
    )


def verify_timings(segments: list[AsrSegment] | tuple[AsrSegment, ...], duration: float) -> dict:
    """Check the invariants the product promises; used by tests and by the evaluation harness."""
    ordered = list(segments)
    problems: list[str] = []
    previous_end = -1.0

    for segment in ordered:
        if segment.start < 0:
            problems.append(f"segment {segment.index} starts before 0 ({segment.start})")
        if segment.end > duration + 1e-6:
            problems.append(f"segment {segment.index} ends after the audio ({segment.end} > {duration})")
        if segment.end <= segment.start:
            problems.append(f"segment {segment.index} is not positive length")
        if segment.start < previous_end - 1e-6:
            problems.append(f"segment {segment.index} starts before the previous one ends")
        previous_end = max(previous_end, segment.end)
        for word in segment.words:
            if word.end < word.start:
                problems.append(f"segment {segment.index} has a reversed word span")
            if word.start < segment.start - 0.25 or word.end > segment.end + 0.25:
                problems.append(f"segment {segment.index} has a word outside its span")

    return {
        "segments": len(ordered),
        "words": sum(len(segment.words) for segment in ordered),
        "monotonic": not any("starts before" in problem for problem in problems),
        "within_duration": not any("ends after the audio" in problem for problem in problems),
        "problems": problems,
        "duration_seconds": round(duration, 3),
    }
