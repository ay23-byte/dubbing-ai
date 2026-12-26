"""The ASR contract.

Every provider returns the same shapes, so downstream stages (translation, synthesis, subtitles) never
learn a vendor's vocabulary. Timings are seconds relative to the **extracted audio**, always measured
from the audio itself — never derived from a container duration or a fixed split (rule R1).
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class AsrWord:
    """One recognised word with its measured span."""

    text: str
    start: float
    end: float
    confidence: float | None = None

    def as_record(self) -> dict:
        record = {"text": self.text, "start": round(self.start, 3), "end": round(self.end, 3)}
        if self.confidence is not None:
            record["confidence"] = round(self.confidence, 4)
        return record


@dataclass(frozen=True)
class AsrSegment:
    """A sentence-sized unit of speech."""

    index: int
    start: float
    end: float
    text: str
    words: tuple[AsrWord, ...] = ()
    confidence: float | None = None
    speaker: str | None = None

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)

    def as_record(self) -> dict:
        record = {
            "index": self.index,
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "text": self.text,
            "words": [word.as_record() for word in self.words],
        }
        if self.confidence is not None:
            record["confidence"] = round(self.confidence, 4)
        if self.speaker:
            record["speaker"] = self.speaker
        return record


@dataclass(frozen=True)
class AsrResult:
    """The complete transcription of one file."""

    provider: str
    model: str
    language: str
    segments: tuple[AsrSegment, ...]
    duration_seconds: float
    language_probability: float | None = None
    chunked: bool = False
    chunks: int = 1
    metadata: dict = field(default_factory=dict)

    @property
    def words(self) -> tuple[AsrWord, ...]:
        return tuple(word for segment in self.segments for word in segment.words)

    @property
    def text(self) -> str:
        return " ".join(segment.text.strip() for segment in self.segments if segment.text.strip())

    def as_record(self) -> dict:
        return {
            "provider": self.provider,
            "model": self.model,
            "language": self.language,
            "language_probability": self.language_probability,
            "duration_seconds": round(self.duration_seconds, 3),
            "chunked": self.chunked,
            "chunks": self.chunks,
            "segments": [segment.as_record() for segment in self.segments],
        }


class AsrError(Exception):
    """A provider-level failure with a stable code (never a silent empty transcript)."""

    code = "ASR_FAILED"

    def __init__(self, message: str, *, details: dict | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}
