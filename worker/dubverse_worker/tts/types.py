"""Types for the voice engine (Phase 05).

The shapes are small for the same reason the translation types are: everything the pipeline has to be
*able to prove* about a synthesised clip is a field.

  * the segment it belongs to and the timings it must live inside (`start_ms`, `end_ms`),
  * who is speaking (`speaker`, `voice_id`) so a long recording cannot drift between voices,
  * the exact text that was spoken and a hash of it (`text_hash`), so a later transcript or translation
    edit cannot be mistaken for the text that was actually synthesised,
  * what the audio really is — sample rate, duration, peak, RMS, clipping and silence ratios — measured
    from the samples, never estimated from the text,
  * what the quality checks found (`flags`, `qa`), and
  * whether it was reused from the cache and which attempt produced it.

`status` is the only place a UI should look for "can I trust this clip?": `ok` means every check that
could be executed passed, `flagged` means it is audible but a human should look, `failed` means it must
not be used in a final render. There is no "probably fine" state.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Literal

from ..errors import WorkerError

#: Values `SegmentResult.status` can carry, in increasing order of repair needed.
STATUSES = ("ok", "flagged", "failed", "skipped")

Status = Literal["ok", "flagged", "failed", "skipped"]

#: Voice kinds. `stock` is a licensed, published voice; `cloned` is a personalised voice that may only
#: exist alongside a verified consent record.
VOICE_KINDS = ("stock", "cloned")


class TtsError(WorkerError):
    """A synthesis failure with a stable code.

    Every code below is a refusal: the engine raised instead of returning audio it could not justify, or
    instead of returning audio at all when no licensed provider could produce it.
    """

    code = "TTS_ERROR"


def _tts_code(code: str) -> type[TtsError]:
    return type(code.title().replace("_", "") + "Error", (TtsError,), {"code": code})


#: Named for readability at the raise site; all subclass `TtsError`, so `except TtsError` catches them.
UnsupportedLanguage = _tts_code("TTS_UNSUPPORTED_LANGUAGE")
UnsupportedVoice = _tts_code("TTS_VOICE_UNKNOWN")
ModelUnavailable = _tts_code("TTS_MODEL_UNAVAILABLE")
ProviderFailed = _tts_code("TTS_PROVIDER_ERROR")
ProviderTimeout = _tts_code("TTS_PROVIDER_TIMEOUT")
RateLimited = _tts_code("TTS_RATE_LIMITED")
BudgetExceeded = _tts_code("TTS_BUDGET_EXCEEDED")
EmptyOutput = _tts_code("TTS_EMPTY_OUTPUT")
TextTooLong = _tts_code("TTS_TEXT_TOO_LONG")
EmptyInput = _tts_code("TTS_EMPTY_INPUT")
PreservedTiming = _tts_code("TTS_TIMELINE_CHANGED")
ConsentRequired = _tts_code("TTS_CONSENT_REQUIRED")
ConsentRevoked = _tts_code("TTS_CONSENT_REVOKED")
ConsentScope = _tts_code("TTS_CONSENT_SCOPE")
CloningDisabled = _tts_code("TTS_CLONING_DISABLED")
ImpersonationRefused = _tts_code("TTS_IMPERSONATION_REFUSED")
LicenceIncompatible = _tts_code("TTS_LICENCE_INCOMPATIBLE")
RegenerationExhausted = _tts_code("TTS_REGENERATION_EXHAUSTED")


@dataclass(frozen=True)
class VoiceSpec:
    """One usable voice, with the licence facts a commercial deployment needs.

    `commercial_use` is a judgement recorded per voice, not per model: a model whose *code* is MIT can
    still ship a voice dataset that is research-only, which is exactly the trap this field exists to stop.
    """

    id: str
    provider: str
    name: str
    language: str
    gender: str
    licence: str
    commercial_use: Literal["allowed", "requires_review", "not_allowed"] = "allowed"
    kind: Literal["stock", "cloned"] = "stock"
    sample_rate: int = 24000
    styles: tuple[str, ...] = ()
    licence_url: str | None = None
    notes: str = ""

    @property
    def usable(self) -> bool:
        return self.commercial_use == "allowed"


@dataclass(frozen=True)
class SynthesisOptions:
    """Everything a reviewer or a caller can ask for, short of new text."""

    language: str
    voice_id: str | None = None
    #: Speaking rate multiplier (1.0 = the voice's natural pace). Clamped by the provider.
    rate: float = 1.0
    #: Pause inserted after a full stop, in milliseconds.
    sentence_pause_ms: int = 250
    clause_pause_ms: int = 110
    #: Extra pause inserted between segments of the same speaker, in milliseconds.
    segment_pause_ms: int = 0
    #: Named emotional register. Providers without a pitch or emotion model express it through pacing.
    emotion: str = "neutral"
    tone: str = "neutral"
    #: Pronunciation dictionary entries and inline prosody markup are applied before phonemisation.
    pronunciation: tuple[tuple[str, str], ...] = ()
    #: Style prompt for providers that accept one (Kokoro ignores it; hosted providers may not).
    style: str = ""
    max_chars: int = 4000

    def cache_token(self) -> str:
        """The part of the request that changes the audio, in a stable order."""
        return "|".join(
            [
                self.language,
                self.voice_id or "",
                f"{self.rate:.4f}",
                str(self.sentence_pause_ms),
                str(self.clause_pause_ms),
                str(self.segment_pause_ms),
                self.emotion,
                self.style,
                ";".join(f"{k}={v}" for k, v in self.pronunciation),
            ]
        )


@dataclass(frozen=True)
class SynthesisRequest:
    """One segment to speak. `segment_id` is the transcript segment, so ids survive regeneration."""

    segment_id: int
    text: str
    options: SynthesisOptions
    start_ms: int = 0
    end_ms: int = 0
    speaker: str | None = None
    #: True when the text came from a translation and therefore may be in the target language.
    translated: bool = True

    @property
    def slot_ms(self) -> int:
        return max(0, self.end_ms - self.start_ms)


@dataclass(frozen=True)
class AudioClip:
    """Measured audio. Every number here was computed from the samples, not from the text."""

    segment_id: int
    sample_rate: int
    samples: int
    duration_ms: int
    peak: float
    rms: float
    clipping_ratio: float
    silence_ratio: float
    dc_offset: float
    sha256: str
    path: str | None = None
    wav_bytes: bytes | None = None
    voice_id: str = ""
    provider: str = ""
    model: str = ""

    @property
    def duration_s(self) -> float:
        return self.duration_ms / 1000.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "segment_id": self.segment_id,
            "sample_rate": self.sample_rate,
            "samples": self.samples,
            "duration_ms": self.duration_ms,
            "peak": round(self.peak, 5),
            "rms": round(self.rms, 5),
            "clipping_ratio": round(self.clipping_ratio, 6),
            "silence_ratio": round(self.silence_ratio, 6),
            "dc_offset": round(self.dc_offset, 6),
            "sha256": self.sha256,
            "voice_id": self.voice_id,
            "provider": self.provider,
            "model": self.model,
        }


@dataclass
class SegmentResult:
    """What the engine decided about one segment, and why."""

    segment_id: int
    status: Status
    clip: AudioClip | None = None
    flags: list[str] = field(default_factory=list)
    detail: dict[str, Any] = field(default_factory=dict)
    attempts: int = 0
    cached: bool = False
    text: str = ""
    speaker: str | None = None

    def flag(self, name: str) -> None:
        if name not in self.flags:
            self.flags.append(name)

    def to_dict(self) -> dict[str, Any]:
        return {
            "segment_id": self.segment_id,
            "status": self.status,
            "flags": list(self.flags),
            "attempts": self.attempts,
            "cached": self.cached,
            "detail": self.detail,
            "clip": self.clip.to_dict() if self.clip else None,
        }


@dataclass(frozen=True)
class Usage:
    """Resource use for a run. `characters` is the billable unit for every hosted provider."""

    characters: int = 0
    requests: int = 0
    retries: int = 0
    cache_hits: int = 0
    audio_ms: int = 0
    latency_ms: int = 0


@dataclass
class RunReport:
    """The run-level verdict a reviewer reads before a render is allowed to use the audio."""

    provider: str
    model: str
    voice_ids: tuple[str, ...]
    status: Literal["ok", "flagged", "failed"] = "ok"
    segments: list[SegmentResult] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    unresolved: list[int] = field(default_factory=list)
    checks: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def add_check(self, name: str, executed: bool, detail: str, flagged: int = 0) -> None:
        self.checks.append({"check": name, "executed": executed, "detail": detail, "flagged": flagged})

    @property
    def counts(self) -> dict[str, int]:
        return {
            "segments": len(self.segments),
            "ok": sum(1 for s in self.segments if s.status == "ok"),
            "flagged": sum(1 for s in self.segments if s.status == "flagged"),
            "failed": sum(1 for s in self.segments if s.status == "failed"),
            "skipped": sum(1 for s in self.segments if s.status == "skipped"),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "voice_ids": list(self.voice_ids),
            "status": self.status,
            "counts": self.counts,
            "unresolved": list(self.unresolved),
            "checks": list(self.checks),
            "notes": list(self.notes),
            "usage": {
                "characters": self.usage.characters,
                "requests": self.usage.requests,
                "retries": self.usage.retries,
                "cache_hits": self.usage.cache_hits,
                "audio_ms": self.usage.audio_ms,
                "latency_ms": self.usage.latency_ms,
            },
            "segments": [segment.to_dict() for segment in self.segments],
        }


def text_hash(text: str) -> str:
    """SHA-256 of the exact text, hex — the identity of the words that were spoken."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def cache_key(provider: str, model: str, voice_id: str, normalized_text: str, options: SynthesisOptions) -> str:
    """Content address for one synthesised clip.

    The key covers everything that changes the audio and nothing that does not: the provider and model
    version (a model upgrade must invalidate old audio), the voice, the normalised text that is actually
    spoken, and the prosody parameters. It deliberately does *not* cover the project or workspace — the
    cache row carries those, and lookups are scoped by them, so a key collision across tenants is not a
    way to read someone else's text.
    """
    digest = hashlib.sha256()
    digest.update(b"tts-cache-v1\0")
    for part in (provider, model, voice_id, options.cache_token(), normalized_text):
        digest.update(part.encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()
