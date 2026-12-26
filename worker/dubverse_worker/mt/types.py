"""Types for the translation engine (Phase 04).

The shapes here are small on purpose. Everything the pipeline needs to be *provable* about a
translation is a field:

  * the segment ids and timings it was given (they must come back unchanged — a translation never
    re-times speech),
  * the exact source text it was given (`source_hash`, so a later edit or a re-transcription cannot be
    confused with the text that was actually translated),
  * which provider, model, tone and prompt version produced the text,
  * what the quality checks found (`flags`, `qa`), and
  * what it cost (`usage`).

`status` is the only place a UI should look for "can I trust this?": `machine` output that passed every
check is one value; anything uncertain is `flagged` with the reasons attached. There is no "probably
fine" state (rule R1 — never present unverified output as verified).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Literal

from ..errors import WorkerError

#: Values `TranslationSegment.status` can carry, in increasing order of human attention required.
STATUSES = ("machine", "flagged", "rejected", "edited")

Status = Literal["machine", "flagged", "rejected", "edited"]


class MtError(WorkerError):
    """A translation failure with a stable code.

    Every code below is a *refusal*: the pipeline raised instead of emitting text it could not justify.
    """

    code = "MT_ERROR"


def _mt_code(code: str) -> type[MtError]:
    return type(code.title().replace("_", "") + "Error", (MtError,), {"code": code})


#: Named for readability at the raise site; all subclass `MtError`, so `except MtError` catches them.
InvalidStructuredOutput = _mt_code("MT_INVALID_STRUCTURED_OUTPUT")
UnsupportedLanguage = _mt_code("MT_UNSUPPORTED_LANGUAGE")
UnsupportedPair = _mt_code("MT_UNSUPPORTED_PAIR")
UnsupportedTone = _mt_code("MT_UNSUPPORTED_TONE")
UnknownModel = _mt_code("MT_MODEL_UNKNOWN")
GlossaryInvalid = _mt_code("MT_GLOSSARY_INVALID")
ProviderTimeout = _mt_code("MT_PROVIDER_TIMEOUT")
ProviderRateLimited = _mt_code("MT_RATE_LIMITED")
ProviderFailed = _mt_code("MT_PROVIDER_ERROR")
BudgetExceeded = _mt_code("MT_BUDGET_EXCEEDED")
EmptyOutput = _mt_code("MT_EMPTY_OUTPUT")
AllSegmentsRejected = _mt_code("MT_ALL_SEGMENTS_REJECTED")


def _require(condition: bool, message: str, *, code: str = "MT_INVALID_INPUT", **details: Any) -> None:
    if not condition:
        raise MtError(message, details={"code": code, **details})


@dataclass(frozen=True)
class TranslationSegment:
    """One transcript segment to translate. Timings are integer milliseconds, carried, never derived."""

    segment_id: int
    sequence: int
    start_ms: int
    end_ms: int
    source_text: str
    source_language: str
    speaker_label: str | None = None

    def __post_init__(self) -> None:
        _require(self.segment_id >= 0, "segment_id must be non-negative")
        _require(self.end_ms > self.start_ms, f"segment {self.segment_id} has a non-positive duration")
        _require(self.start_ms >= 0, f"segment {self.segment_id} starts before zero")

    @property
    def duration_ms(self) -> int:
        return self.end_ms - self.start_ms

    @property
    def source_hash(self) -> str:
        """SHA-256 of the exact source text, so provenance cannot drift from what was translated."""
        return hashlib.sha256(self.source_text.encode("utf-8")).hexdigest()

    @property
    def source_chars(self) -> int:
        return len(self.source_text)


@dataclass(frozen=True)
class LengthDecision:
    """Whether a translation fits the time available to speak it.

    `advice` is advisory only: the engine never truncates translated text. A segment that does not fit
    is returned intact and flagged, so a human (or the Phase 05 TTS length controller) decides what to
    do. Silently shortening a sentence is how meaning gets lost.
    """

    budget_chars: int
    actual_chars: int
    ratio: float
    over_budget: bool
    severity: Literal["none", "warn", "severe"]
    advice: Literal["none", "tighten", "expand"]

    def as_dict(self) -> dict[str, Any]:
        return {
            "budget_chars": self.budget_chars,
            "actual_chars": self.actual_chars,
            "ratio": round(self.ratio, 4),
            "over_budget": self.over_budget,
            "severity": self.severity,
            "advice": self.advice,
        }


@dataclass
class TranslatedSegment:
    """The unit that reaches the database and the UI."""

    segment_id: int
    sequence: int
    start_ms: int
    end_ms: int
    speaker_label: str | None
    source_text: str
    source_hash: str
    text: str
    language: str
    provider: str
    model: str
    tone: str
    prompt_version: str
    status: Status = "machine"
    flags: list[str] = field(default_factory=list)
    qa: dict[str, Any] = field(default_factory=dict)
    confidence: float | None = None
    length: LengthDecision | None = None
    transliteration: str | None = None
    pronunciation: str | None = None
    glossary_terms: list[str] = field(default_factory=list)

    @property
    def output_chars(self) -> int:
        return len(self.text)

    def as_row(self) -> dict[str, Any]:
        """The persisted shape. `source_hash` is here so a later re-run can tell 'same text' from 'edited'."""
        return {
            "segment_id": self.segment_id,
            "sequence": self.sequence,
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "speaker_label": self.speaker_label,
            "source_hash": self.source_hash,
            "text": self.text,
            "language": self.language,
            "provider": self.provider,
            "model": self.model,
            "tone": self.tone,
            "prompt_version": self.prompt_version,
            "status": self.status,
            "flags": list(self.flags),
            "qa": self.qa,
            "confidence": self.confidence,
            "length": self.length.as_dict() if self.length else None,
            "transliteration": self.transliteration,
            "pronunciation": self.pronunciation,
        }


@dataclass(frozen=True)
class Usage:
    """Metered facts about one provider call. Costs are derived, never guessed (see `usage.py`)."""

    requests: int = 0
    retries: int = 0
    input_chars: int = 0
    output_chars: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    latency_ms: float = 0.0

    def merge(self, other: Usage) -> Usage:
        return Usage(
            requests=self.requests + other.requests,
            retries=self.retries + other.retries,
            input_chars=self.input_chars + other.input_chars,
            output_chars=self.output_chars + other.output_chars,
            input_tokens=_add_optional(self.input_tokens, other.input_tokens),
            output_tokens=_add_optional(self.output_tokens, other.output_tokens),
            latency_ms=self.latency_ms + other.latency_ms,
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "requests": self.requests,
            "retries": self.retries,
            "input_chars": self.input_chars,
            "output_chars": self.output_chars,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "latency_ms": round(self.latency_ms, 2),
        }


def _add_optional(left: int | None, right: int | None) -> int | None:
    if left is None and right is None:
        return None
    return (left or 0) + (right or 0)


@dataclass(frozen=True)
class BatchRequest:
    """What a provider adapter receives: segments plus the document-level context around them."""

    segments: tuple[TranslationSegment, ...]
    context_before: tuple[TranslationSegment, ...]
    context_after: tuple[TranslationSegment, ...]
    source_language: str
    target_language: str
    tone: str
    glossary_block: str
    length_notes: str
    max_chars_per_segment: int

    @property
    def input_chars(self) -> int:
        """Characters actually sent, context included — the number a cost estimate must use."""
        context = sum(len(s.source_text) for s in (*self.context_before, *self.context_after))
        return sum(s.source_chars for s in self.segments) + context


@dataclass
class ProviderResponse:
    """A provider's answer, already paired back to segment ids by the adapter."""

    translations: dict[int, str]
    usage: Usage
    model: str
    raw: dict[str, Any] | None = None
    detected_source_language: str | None = None


@dataclass(frozen=True)
class Attempt:
    """One call in the retry/fallback chain. Recorded so a cost or latency report can explain itself."""

    provider: str
    model: str
    attempt: int
    ok: bool
    error_code: str | None = None
    detail: str | None = None
    latency_ms: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "attempt": self.attempt,
            "ok": self.ok,
            "error_code": self.error_code,
            "detail": self.detail,
            "latency_ms": round(self.latency_ms, 2),
        }
