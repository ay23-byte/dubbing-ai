"""Length adaptation: does the translation fit the time the speaker had?

A dub is constrained by the original timing. A translation that is 40% longer than the slot does not
"just need a faster voice" — it needs fewer words, and choosing *which* words to lose is a semantic
decision that must be explicit.

So this module measures and advises; it never edits. The pipeline uses it to

  * tell the model the budget up front (a model that knows it has 42 characters does better than one
    that is told afterwards), and
  * flag segments that still do not fit, with the shortfall in characters,

and Phase 05's TTS length controller uses `advice="tighten"` to request a second, *targeted* pass for
exactly those segments. Truncating here would be the silent-meaning-loss failure this project exists to
avoid.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from .languages import resolve
from .types import LengthDecision

#: Fraction of the slot a translation may occupy before it counts as tight. A little slack absorbs the
#: difference between "characters" and "phonemes"; beyond this the voice has to be sped up, which is
#: audibly bad before it becomes impossible.
SAFETY = 0.9
#: Ratio of actual to budget above which a segment is a warning.
WARN_RATIO = 1.0
#: …and above which it is severe enough to block a "ready" status.
SEVERE_RATIO = 1.35
#: A translation shorter than this fraction of the budget is suspicious: content usually went missing.
TERSE_RATIO = 0.35
#: Below this many characters a slot is too short to judge.
MIN_BUDGET_CHARS = 4


def budget_chars(duration_ms: int, language: str, *, safety: float = SAFETY) -> int:
    """How many characters fit into `duration_ms` of `language` speech."""
    language_info = resolve(language)
    seconds = max(0.0, duration_ms / 1000.0)
    estimate = seconds * language_info.chars_per_second * safety
    return max(MIN_BUDGET_CHARS, int(estimate)) if seconds > 0 else 0


@dataclass(frozen=True)
class LengthPlan:
    """The per-segment budget handed to the model, and the instruction that goes with it."""

    entries: dict[int, int]

    def prompt_lines(self) -> list[str]:
        if not self.entries:
            return []
        return [
            "Each segment carries a character budget based on how long the speaker talks. Stay at or "
            "below it where you can do so without losing meaning. Never drop a name, number, unit, date "
            "or negated statement to hit the budget — a slightly long accurate line is better than a "
            "short wrong one.",
        ]

    def note_for(self, segment_id: int) -> str:
        budget = self.entries.get(segment_id)
        return f"(about {budget} characters)" if budget else ""


def plan(segments: Sequence[tuple[int, int, str]]) -> LengthPlan:
    """Build a plan from `(segment_id, duration_ms, target_language)` triples."""
    entries = {
        segment_id: budget_chars(duration_ms, target_language)
        for segment_id, duration_ms, target_language in segments
    }
    return LengthPlan(entries)


def assess(
    translation: str,
    *,
    duration_ms: int,
    language: str,
    budget: int | None = None,
) -> LengthDecision:
    """Measure one translation against its slot. Pure arithmetic, no text is modified."""
    limit = budget if budget is not None else budget_chars(duration_ms, language)
    actual = len(translation.strip())
    if limit <= 0:
        return LengthDecision(0, actual, 0.0, False, "none", "none")
    ratio = actual / limit
    if ratio > SEVERE_RATIO:
        return LengthDecision(limit, actual, ratio, True, "severe", "tighten")
    if ratio > WARN_RATIO:
        return LengthDecision(limit, actual, ratio, True, "warn", "tighten")
    if ratio < TERSE_RATIO and limit >= 12:
        # Far shorter than the slot: often a dropped clause. Not an error — a question for a reviewer.
        return LengthDecision(limit, actual, ratio, False, "warn", "expand")
    return LengthDecision(limit, actual, ratio, False, "none", "none")


def tighten_instruction(segment_ids: Iterable[int], shortfall: dict[int, int]) -> str:
    """The second-pass instruction for segments that did not fit.

    Deliberately narrow: shorten *these* segments by about *this* many characters, keep the facts. A
    generic "be shorter" instruction tends to delete the numbers first, which is exactly wrong.
    """
    ids = ", ".join(str(segment_id) for segment_id in segment_ids)
    lines = [
        f"Re-translate only segments {ids}, keeping the same meaning but shortening them.",
        "Allowed: rephrase more economically, drop filler and repetition, merge clauses.",
        "Not allowed: removing or altering names, numbers, dates, units, negations, or glossary terms.",
    ]
    for segment_id, missing in shortfall.items():
        lines.append(f"  - segment {segment_id}: about {missing} characters too long")
    return "\n".join(lines)


def summarise(decisions: Iterable[LengthDecision]) -> dict[str, Any]:
    rows = list(decisions)
    over = [row for row in rows if row.over_budget]
    return {
        "measured": len(rows),
        "over_budget": len(over),
        "severe": sum(1 for row in rows if row.severity == "severe"),
        "short": sum(1 for row in rows if row.advice == "expand"),
        "max_ratio": round(max((row.ratio for row in rows), default=0.0), 4),
    }
