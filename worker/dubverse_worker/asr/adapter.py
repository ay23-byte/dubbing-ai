"""The ASR adapter the pipeline sees.

`pipeline.py` knows only `AsrAdapter.transcribe(audio_path, language=...) -> list[Segment]`. This
module satisfies that protocol with a real engine and keeps the rich result (words, confidences,
speaker labels, provenance) alongside it, so persistence can write genuine transcript segments
without widening the pipeline's interface.

`Segment` is deliberately the smallest possible carrier: index, measured start/end, source text.
Speaker labels and word timings travel in `last_report`, which the transcript writer consumes.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..adapters import Segment
from ..errors import ProviderNotConfigured
from .transcribe import TranscriptionReport, transcribe_file


@dataclass
class SpeechRecognitionAdapter:
    """Adapter over any configured engine, with the report from the last call kept for persistence."""

    provider: object
    name: str = "asr"
    diarize: bool = True
    max_speakers: int = 2
    work_dir: Path | None = None
    last_report: TranscriptionReport | None = None
    #: True when the last call found no speech (a legitimate outcome, not an error).
    last_silent: bool = False

    def transcribe(self, audio_path: Path, *, language: str | None = None) -> list[Segment]:
        report = transcribe_file(
            audio_path,
            self.provider,
            language=language,
            diarize=self.diarize,
            max_speakers=self.max_speakers,
            work_dir=self.work_dir,
        )
        self.last_report = report
        self.last_silent = not report.result.segments

        return [
            Segment(
                index=segment.index,
                start_seconds=segment.start,
                end_seconds=segment.end,
                source_text=segment.text,
                speaker=getattr(segment, "speaker", None),
            )
            for segment in report.result.segments
        ]

    def provenance(self) -> dict:
        """What produced the last transcript — stored with it so it can never be anonymous."""
        if self.last_report is None:
            raise ProviderNotConfigured("asr", "no transcription has been performed yet")
        result = self.last_report.result
        return {
            "provider": result.provider,
            "model": result.model,
            "language": result.language,
            "language_probability": result.language_probability,
            "chunks": result.chunks,
            "chunked": result.chunked,
            "duration_seconds": result.duration_seconds,
            "words": sum(len(segment.words) for segment in result.segments),
            "segments": len(result.segments),
            "speakers": result.metadata.get("speakers", 0),
            "vad_detector": self.last_report.vad_detector,
            "speech_seconds": round(self.last_report.speech_seconds, 3),
            "silent_ratio": round(self.last_report.silent_ratio, 4),
            "realtime_factor": round(self.last_report.realtime_factor, 4),
        }
