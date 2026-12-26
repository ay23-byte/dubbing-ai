"""Translation editing and selective regeneration.

Two operations a reviewer actually needs, and one rule that governs both: **a human edit is never
overwritten, and a model never re-writes a segment nobody asked it to touch.**

* `apply_edit()` — replaces the text of one segment, records who did it and re-runs the same quality
  checks, so an edit cannot be used to launder an error (an edit that drops a number still gets flagged).
* `plan_regeneration()` — decides which segments to re-translate: an explicit id list, or "everything
  that is flagged". The rest of the project is carried through byte-for-byte, which is what makes the
  feature *selective* rather than "re-run the whole job and hope".

Both are pure functions over `TranslatedSegment` lists; the store (`translations.py`) persists the
result with provenance and an audit row.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from .glossary import Glossary
from .language_id import detect
from .length import assess
from .qa import SegmentFinding, check_segment
from .transliterate import to_latin
from .types import MtError, TranslatedSegment, TranslationSegment


@dataclass(frozen=True)
class EditResult:
    """The edited segment, whether anything changed, and what the checks say now."""

    segment: TranslatedSegment
    changed: bool
    finding: SegmentFinding

    def as_dict(self) -> dict[str, Any]:
        return {
            "segment_id": self.segment.segment_id,
            "text": self.segment.text,
            "changed": self.changed,
            "status": self.segment.status,
            "flags": list(self.segment.flags),
            "qa": self.segment.qa,
        }


def as_source(segment: TranslatedSegment, *, source_language: str) -> TranslationSegment:
    """Treat a translation as the *source* for a further pass (en → hi → bn, or a re-translation run).

    The text used is the translated text, not the original: after a first pass the translation *is* the
    input. `segment.source_text` stays behind in the original row if anyone needs to compare.
    """
    return TranslationSegment(
        segment_id=segment.segment_id,
        sequence=segment.sequence,
        start_ms=segment.start_ms,
        end_ms=segment.end_ms,
        source_text=segment.text,
        source_language=source_language,
        speaker_label=segment.speaker_label,
    )


def apply_edit(
    segment: TranslatedSegment,
    text: str,
    *,
    glossary: Glossary | None = None,
    source_language: str | None = None,
    actor: str | None = None,
) -> EditResult:
    """Replace a segment's text and re-check it.

    Editing is allowed to *fix* a flag; it is not allowed to hide one. The quality checks run on the new
    text exactly as they run on machine output, and the resulting status follows from the checks, not
    from the fact that a human typed it.
    """
    cleaned = " ".join((text or "").split())
    if not cleaned:
        raise MtError("an edited translation cannot be empty", details={"code": "MT_EMPTY_EDIT"})
    if len(cleaned) > 4_000:
        raise MtError(
            "an edited translation cannot exceed 4000 characters",
            details={"code": "MT_EDIT_TOO_LONG", "chars": len(cleaned)},
        )
    changed = cleaned != segment.text
    if not changed:
        finding = SegmentFinding(segment.segment_id, flags=list(segment.flags), detail=dict(segment.qa))
        return EditResult(segment=segment, changed=False, finding=finding)

    source = segment.source_text
    source_segment = TranslationSegment(
        segment_id=segment.segment_id,
        sequence=segment.sequence,
        start_ms=segment.start_ms,
        end_ms=segment.end_ms,
        source_text=source,
        source_language=source_language or segment.language,
        speaker_label=segment.speaker_label,
    )
    decision = assess(cleaned, duration_ms=source_segment.duration_ms, language=segment.language)
    finding = check_segment(
        source_segment,
        cleaned,
        target_language=segment.language,
        glossary=glossary,
        length=decision,
    )
    hint = to_latin(cleaned, language=segment.language)
    edited = TranslatedSegment(
        **{
            **segment.__dict__,
            "text": cleaned,
            "status": "flagged" if finding.flags else "edited",
            "flags": list(finding.flags),
            "qa": {**finding.detail, "edited_by": actor} if actor else dict(finding.detail),
            "length": decision,
            "transliteration": hint.transliteration if hint else segment.transliteration,
        }
    )
    return EditResult(segment=edited, changed=True, finding=finding)


@dataclass
class RegenerationPlan:
    """Which segments to re-translate, and why each one is on the list."""

    targets: list[TranslatedSegment] = field(default_factory=list)
    reasons: dict[int, str] = field(default_factory=dict)
    skipped: dict[int, str] = field(default_factory=dict)

    @property
    def empty(self) -> bool:
        return not self.targets

    def as_dict(self) -> dict[str, Any]:
        return {
            "targets": [segment.segment_id for segment in self.targets],
            "reasons": {str(key): value for key, value in self.reasons.items()},
            "skipped": {str(key): value for key, value in self.skipped.items()},
        }


def plan_regeneration(
    segments: Sequence[TranslatedSegment],
    *,
    segment_ids: Iterable[int] | None = None,
    only_flagged: bool = False,
    only_missing: bool = False,
) -> RegenerationPlan:
    """Decide the smallest useful set of segments to translate again.

    Explicit ids win; otherwise flags drive the selection. A segment that a human edited is never
    regenerated implicitly — that would throw away the correction — and it is reported as skipped so the
    caller can say why.
    """
    plan = RegenerationPlan()
    requested = list(segment_ids) if segment_ids is not None else None
    known = {segment.segment_id for segment in segments}
    if requested is not None:
        for segment_id in requested:
            if segment_id not in known:
                plan.skipped[segment_id] = "not part of this translation"
    for segment in segments:
        wanted = True
        if requested is not None:
            wanted = segment.segment_id in requested
        elif only_missing:
            wanted = not segment.text.strip()
        elif only_flagged:
            wanted = bool(segment.flags) or not segment.text.strip()
        if not wanted:
            continue
        if segment.status == "edited" and requested is None:
            plan.skipped[segment.segment_id] = "human edit preserved"
            continue
        plan.targets.append(segment)
        plan.reasons[segment.segment_id] = _reason(segment, only_flagged, only_missing)
    return plan


def _reason(segment: TranslatedSegment, only_flagged: bool, only_missing: bool) -> str:
    if not segment.text.strip():
        return "missing translation"
    if only_missing:
        return "requested"
    if only_flagged and segment.flags:
        return "flagged: " + ", ".join(segment.flags[:3])
    return "requested"


def merge_regenerated(
    existing: Sequence[TranslatedSegment],
    regenerated: Sequence[TranslatedSegment],
) -> list[TranslatedSegment]:
    """Replace exactly the segments that were regenerated; keep every other row untouched."""
    replacements = {segment.segment_id: segment for segment in regenerated}
    merged: list[TranslatedSegment] = []
    for segment in existing:
        replacement = replacements.get(segment.segment_id)
        merged.append(replacement if replacement is not None else segment)
    missing = set(replacements) - {segment.segment_id for segment in existing}
    if missing:
        raise MtError(
            "the regeneration returned segments that are not part of this translation",
            details={"code": "MT_REGENERATION_UNKNOWN_SEGMENTS", "ids": sorted(missing)},
        )
    return merged


def describe_language_drift(segment: TranslatedSegment) -> str | None:
    """Human-readable note when the text is no longer in the language it claims to be."""
    guess = detect(segment.text)
    if guess.code == "und" or guess.code == segment.language:
        return None
    return f"detected {guess.code} ({guess.confidence:.2f}) where {segment.language} was expected"
