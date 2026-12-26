"""Selective regeneration: fix what failed, prove what is still broken, and stop.

Regenerating everything because one line is wrong wastes provider budget and changes audio that a reviewer
already approved. This module decides *which* segments to re-render, from the QA verdicts rather than from a
human's impression, and records what happened to each one.

Two levels exist on purpose:

* `VoiceEngine.regenerate` (in `synth`) re-renders a set of segments and merges them into the report;
* `regenerate_defects` (here) applies the policy — which flags count as defects, how many rounds are
  allowed, and when to give up and report rather than retry.

Giving up is a feature. A clip that fails the same check three times is telling you that the text, the
pronunciation dictionary or the voice is wrong, and re-rolling it is how a defect gets shipped.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from .qa import ERROR_FLAGS, WARNING_FLAGS
from .synth import EngineOptions, SynthSegment, VoiceEngine
from .types import RegenerationExhausted, RunReport, SegmentResult

#: Flags that justify a re-render on their own: the audio is wrong, not merely imperfect.
REGENERATABLE_ERRORS = frozenset(
    {
        "silent",
        "empty",
        "corrupt",
        "truncated",
        "repeated_words",
        "omitted_words",
        "mispronounced_number",
        "clipped_hard",
        "provider_failed",
        "content_mismatch",
    }
)

#: Flags worth one more pass when nothing worse is present: they may be an artefact of the render attempt.
REGENERATABLE_WARNINGS = frozenset(
    {
        "clipped",
        "overflow",
        "underflow",
        "low_level",
        "level_reduced",
        "asr_noise_floor",
    }
)


@dataclass(frozen=True)
class Defect:
    """Why a segment is considered defective, in words a reviewer can act on."""

    segment_id: int
    status: str
    flags: tuple[str, ...]
    reasons: tuple[str, ...]
    action: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "segment_id": self.segment_id,
            "status": self.status,
            "flags": list(self.flags),
            "reasons": list(self.reasons),
            "action": self.action,
        }


@dataclass
class RegenerationLog:
    """What the regeneration rounds did, per segment."""

    rounds: int = 0
    resolved: list[int] = field(default_factory=list)
    unresolved: list[int] = field(default_factory=list)
    skipped: list[int] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "rounds": self.rounds,
            "resolved": self.resolved,
            "unresolved": self.unresolved,
            "skipped": self.skipped,
            "notes": self.notes,
        }


def _reasons(result: SegmentResult) -> list[str]:
    reasons: list[str] = []
    lexical = result.detail.get("lexical") or {}
    acoustic = result.detail.get("acoustic") or {}
    if result.detail.get("error"):
        reasons.append(f"provider error: {result.detail['error']}")
    quality = result.detail.get("quality") or ""
    known = set(ERROR_FLAGS) | set(WARNING_FLAGS)
    for flag in result.flags:
        reasons.append(f"{flag}: {quality}" if flag in known and quality else flag)
    if lexical.get("wer") is not None and lexical.get("executed"):
        reasons.append(f"word error rate {lexical['wer']:.3f} against the intended words")
    if acoustic.get("detail", {}).get("reason"):
        reasons.append(str(acoustic["detail"]["reason"]))
    return list(dict.fromkeys(reasons)) or [f"status {result.status}"]


def _action(result: SegmentResult) -> str:
    if result.status == "failed":
        return "regenerate"
    if any(flag in REGENERATABLE_ERRORS for flag in result.flags):
        return "regenerate"
    if any(flag in REGENERATABLE_WARNINGS for flag in result.flags):
        return "regenerate_once"
    return "keep"


def defects(report: RunReport) -> list[Defect]:
    """Every segment that is not clean, with the reason and the recommended action."""
    found: list[Defect] = []
    for result in report.segments:
        if result.status == "ok" and not result.flags:
            continue
        found.append(
            Defect(
                segment_id=result.segment_id,
                status=result.status,
                flags=tuple(result.flags),
                reasons=tuple(_reasons(result)),
                action=_action(result),
            )
        )
    return found


def plan_regeneration(report: RunReport, *, include_warnings: bool = False, limit: int | None = None) -> list[int]:
    """The segment ids worth another render, cheapest-first ordering preserved by segment order."""
    wanted: list[int] = []
    for defect in defects(report):
        if defect.action == "regenerate" or (include_warnings and defect.action == "regenerate_once"):
            wanted.append(defect.segment_id)
    if limit is not None:
        wanted = wanted[:limit]
    return wanted


def _still_failing(result: SegmentResult, previous: set[str] | None) -> bool:
    """Is this segment still *wrong*, as opposed to still imperfect?

    A surviving error flag means the render is unusable and the job must not claim success. A surviving
    warning (a clip a little short for its slot, say) is information for a reviewer: it is kept, reported, and
    the run is `flagged` — it is not retried forever, and it is not a failure.
    """
    if result.status == "failed":
        return True
    if any(flag in REGENERATABLE_ERRORS for flag in result.flags):
        return True
    if previous is None:
        return False
    carried = set(result.flags) & REGENERATABLE_WARNINGS
    if carried and carried <= (previous & REGENERATABLE_WARNINGS):
        # Deterministic, not bad luck: a second identical result is the answer, not a reason to try again.
        return False
    return False


def regenerate_defects(
    engine: VoiceEngine,
    report: RunReport,
    segments: Sequence[SynthSegment],
    options: EngineOptions,
    *,
    rounds: int = 1,
    include_warnings: bool = False,
    limit: int | None = None,
) -> tuple[RunReport, RegenerationLog]:
    """Re-render the defective segments, at most `rounds` times, and report what is left.

    Raises `RegenerationExhausted` only when there was something to regenerate and every round was spent
    without clearing it — the caller decides whether that fails the job.
    """
    log = RegenerationLog()
    if rounds < 1:
        raise ValueError("rounds must be at least 1")
    targets = plan_regeneration(report, include_warnings=include_warnings, limit=limit)
    known = {segment.segment_id for segment in segments}
    missing = [segment_id for segment_id in targets if segment_id not in known]
    if missing:
        raise RegenerationExhausted(
            f"reported segments {missing} are not in the supplied script and cannot be re-rendered",
            details={"code": "TTS_REGENERATION_EXHAUSTED", "missing": missing},
        )
    if not targets:
        log.notes.append("no segment met the regeneration criteria; nothing was re-rendered")
        log.skipped = [defect.segment_id for defect in defects(report)]
        return report, log

    previous_flags = {
        result.segment_id: set(result.flags) for result in report.segments if result.segment_id in targets
    }
    remaining = list(targets)
    for round_index in range(1, rounds + 1):
        log.rounds = round_index
        if not remaining:
            break
        before = {result.segment_id: result for result in report.segments}
        report = engine.regenerate(report, segments, options, segment_ids=remaining)
        after = {result.segment_id: result for result in report.segments}
        still: list[int] = []
        for segment_id in remaining:
            result = after[segment_id]
            if _still_failing(result, previous_flags.get(segment_id)):
                still.append(segment_id)
                log.notes.append(
                    f"segment {segment_id} still flagged after round {round_index}: "
                    + ", ".join(result.flags or [result.status])
                )
            elif before[segment_id].status != "ok" or before[segment_id].flags:
                log.resolved.append(segment_id)
            previous_flags[segment_id] = set(result.flags)
        remaining = still

    log.unresolved = remaining
    if log.unresolved:
        report.unresolved = sorted(set(report.unresolved) | set(log.unresolved))
        report.status = "failed"
        report.notes.append(
            f"regeneration rounds exhausted with {len(log.unresolved)} unresolved segment(s): {log.unresolved}"
        )
    else:
        report.status = "ok" if all(not r.flags for r in report.segments) else "flagged"
        report.unresolved = []
    report.checks.append(
        {
            "check": "regeneration",
            "executed": True,
            "detail": (
                f"{len(targets)} segment(s) re-rendered over {log.rounds} round(s); "
                f"{len(log.resolved)} resolved, {len(log.unresolved)} unresolved"
            ),
            "flagged": len(log.unresolved),
        }
    )
    return report, log


def unresolved_summary(report: RunReport, log: RegenerationLog) -> dict[str, Any]:
    """The JSON a job row stores so an operator can see what shipped and what did not."""
    return {
        "status": report.status,
        "unresolved": log.unresolved or report.unresolved,
        "regeneration": log.to_dict(),
        "defects": [defect.to_dict() for defect in defects(report)],
    }


def describe_defects(found: Iterable[Defect]) -> str:
    lines = []
    for defect in found:
        lines.append(
            f"segment {defect.segment_id} ({defect.status}, {defect.action}): " + "; ".join(defect.reasons[:3])
        )
    return "\n".join(lines) or "no defects"
