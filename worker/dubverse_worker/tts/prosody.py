"""Pacing, pauses, emphasis and slot fitting.

A dubbing engine does not get to speak at whatever pace it likes: the clip has to land inside the time the
original speaker used, or the dub drifts away from the picture. Everything here is about that constraint and
about the parts of prosody a model without a pitch or emotion interface can still honour.

What is honest about this module:

  * **Emotion and tone are mapped to rate and pausing, nothing else.** Kokoro has no emotion embedding, so
    "excited" means *slightly faster with shorter pauses*. The mapping is explicit, testable, and recorded in
    the run report; nothing claims the model felt anything.
  * **Emphasis is approximated** by slowing the emphasised span and pausing around it. The span is real (the
    normaliser produced it), the audible result is a slower, separated phrase — not a stressed syllable.
  * **Slot fitting is bounded.** If a clip is too long the engine asks for a faster re-render up to a cap,
    then accepts the overflow and flags it. It never time-stretches silently, and it never truncates speech
    to hit a number.
"""

from __future__ import annotations

from dataclasses import dataclass

#: (rate multiplier, sentence pause ms, clause pause ms) per emotional register.
EMOTION_PROFILES: dict[str, tuple[float, int, int]] = {
    "neutral": (1.00, 250, 110),
    "warm": (0.98, 280, 125),
    "friendly": (1.00, 260, 115),
    "excited": (1.08, 200, 90),
    "calm": (0.94, 320, 140),
    "serious": (0.96, 300, 130),
    "urgent": (1.10, 180, 80),
    "sad": (0.92, 340, 150),
}

#: Tone is the register a *script* asks for; it nudges the same two knobs.
TONE_PROFILES: dict[str, tuple[float, int, int]] = {
    "neutral": (1.00, 250, 110),
    "formal": (0.98, 290, 120),
    "casual": (1.04, 220, 100),
    "educational": (0.96, 300, 130),
    "documentary": (0.97, 310, 135),
}

#: A provider's usable rate range. Below it speech sounds drugged, above it words collide.
MIN_RATE = 0.80
MAX_RATE = 1.20

#: How much faster we may re-synthesise to fit a slot before accepting an overflow. 1.25 was the Phase 14
#: value and it is a rate no listener mistakes for the same speaker: at a quarter faster the consonants start
#: colliding. 1.12 is the most this pipeline will ask a voice to hurry, and it is a *re-render*, not a
#: time-stretch, so the formants move with the rate instead of being resampled behind it.
MAX_FIT_RATE = 1.12


@dataclass(frozen=True)
class ProsodyPlan:
    """The concrete knobs to hand the provider, plus why they were chosen."""

    rate: float
    sentence_pause_ms: int
    clause_pause_ms: int
    emotion: str
    tone: str
    reason: str

    def to_dict(self) -> dict[str, object]:
        return {
            "rate": round(self.rate, 4),
            "sentence_pause_ms": self.sentence_pause_ms,
            "clause_pause_ms": self.clause_pause_ms,
            "emotion": self.emotion,
            "tone": self.tone,
            "reason": self.reason,
        }


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def plan(*, rate: float = 1.0, emotion: str = "neutral", tone: str = "neutral",
         sentence_pause_ms: int | None = None, clause_pause_ms: int | None = None) -> ProsodyPlan:
    """Combine a caller's rate with the tone and emotion profiles.

    The caller's rate multiplies the profile's rate; tone and emotion each contribute half of their own
    deviation so that "formal + excited" does not cancel itself out.
    """
    emotion_rate, emotion_sentence, emotion_clause = EMOTION_PROFILES.get(emotion, EMOTION_PROFILES["neutral"])
    tone_rate, tone_sentence, tone_clause = TONE_PROFILES.get(tone, TONE_PROFILES["neutral"])
    combined = _clamp(rate * (1 + (emotion_rate - 1) * 0.5 + (tone_rate - 1) * 0.5), MIN_RATE, MAX_RATE)
    return ProsodyPlan(
        rate=round(combined, 4),
        sentence_pause_ms=int(
            sentence_pause_ms if sentence_pause_ms is not None else (emotion_sentence + tone_sentence) / 2
        ),
        clause_pause_ms=int(
            clause_pause_ms if clause_pause_ms is not None else (emotion_clause + tone_clause) / 2
        ),
        emotion=emotion,
        tone=tone,
        reason=(
            "rate from caller × tone/emotion profile (half weight each), pauses averaged from the profiles; "
            "no pitch, energy or emotion embedding is available, so only pacing and pauses express them"
        ),
    )


@dataclass(frozen=True)
class FitDecision:
    """Whether a clip lands inside its slot, and what to do about it if it does not."""

    duration_ms: int
    slot_ms: int
    target_rate: float | None
    overflow: bool
    action: str

    @property
    def ratio(self) -> float:
        return 0.0 if self.slot_ms <= 0 else self.duration_ms / self.slot_ms

    def to_dict(self) -> dict[str, object]:
        return {
            "duration_ms": self.duration_ms,
            "slot_ms": self.slot_ms,
            "ratio": round(self.ratio, 4),
            "target_rate": None if self.target_rate is None else round(self.target_rate, 4),
            "overflow": self.overflow,
            "action": self.action,
        }


def fit_to_slot(duration_ms: int, slot_ms: int, current_rate: float, *, tolerance: float = 0.06) -> FitDecision:
    """Decide whether to re-render faster, accept, or accept-and-flag.

    A slot of 0 means the caller has no timing constraint (a plain voice-over) and nothing is fitted.
    """
    if slot_ms <= 0:
        return FitDecision(duration_ms, slot_ms, None, False, "no slot: nothing to fit")
    if duration_ms <= slot_ms * (1 + tolerance):
        return FitDecision(duration_ms, slot_ms, None, False, "fits the slot")
    needed = current_rate * (duration_ms / slot_ms)
    if needed <= MAX_FIT_RATE:
        return FitDecision(duration_ms, slot_ms, round(needed, 4), False, "re-render faster to fit the slot")
    return FitDecision(duration_ms, slot_ms, None, True, "cannot fit inside the slot at a sane rate: overflow flagged")


def pause_for_punctuation(text: str, sentence_pause_ms: int, clause_pause_ms: int) -> int:
    """The silence implied by the punctuation the span ends with (a comma is not a full stop)."""
    stripped = text.rstrip()
    if not stripped:
        return 0
    if stripped[-1] in ".!?।。":
        return sentence_pause_ms
    if stripped[-1] in ",;:":
        return clause_pause_ms
    return 0
