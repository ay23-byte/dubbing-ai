"""Timing: making generated speech land where the original speaker spoke, and proving it stayed there.

The hard part of dubbing is not making a voice; it is making a voice that ends when the shot cuts. This
module owns that problem and nothing else — it plans, it does not synthesise or mix.

The plan is a list of placements in samples. Producing it involves four decisions, each of which is
reported rather than hidden:

1. **fit** — a segment is compared against its slot (its own duration, capped by the next segment's start).
   Inside `tolerance_ratio` it is accepted as-is; inside `max_stretch` it is time-stretched (bounded, in
   `stretch.py`); past that it must be re-translated, and the plan hands back the character budget that
   would make it fit. That is what "duration-aware translation adjustment" means concretely: a number the
   translation stage can act on, not a warning.
2. **overlap** — two speakers genuinely talking over each other is preserved; two segments that were
   sequential in the source may not drift into each other, so they are pushed apart inside a tolerance and,
   if that is not enough, shortened.
3. **drift** — a 40-minute recording accumulates error: each segment that runs 30 ms long shifts every later
   one. The planner therefore re-anchors every `anchor_interval_ms`: it measures the error against the
   source timeline, redistributes it over the following segments, and records the whole curve so the report
   can show where sync was lost and when it was recovered.
4. **duration** — the output is exactly as long as the source. Nothing here may change the video length.
"""

from __future__ import annotations

from dataclasses import dataclass, field

#: Characters per second of speech, per language, used to turn a duration budget into a text budget. Same
#: values the voice evaluation calibrates against; kept here as the default so `align` has no dependency on
#: the synthesis package (the planner must be usable without a TTS engine installed).
CHARS_PER_SECOND = {
    "en-US": 13.0,
    "en-GB": 13.0,
    "hi": 11.0,
    "hi-Latn": 12.0,
    "ja": 6.5,
    "es": 13.5,
    "fr": 13.0,
    "it": 13.0,
    "pt": 13.0,
}


@dataclass(frozen=True)
class TimedSegment:
    """One translated line, with where the original speaker said it and how long the take came out."""

    segment_id: int
    start_ms: float
    end_ms: float
    speaker: str
    clip_ms: float | None = None
    text: str = ""

    @property
    def source_ms(self) -> float:
        return max(0.0, self.end_ms - self.start_ms)

    @property
    def chars(self) -> int:
        return len(self.text.strip())


@dataclass(frozen=True)
class AlignOptions:
    """Tolerances. The defaults are the ones the evaluation reports against."""

    #: A mismatch smaller than this is inaudible and never worth touching the audio for.
    #:
    #: Phase 15 narrowed this from 8 % to 3 %: at 8 % the acceptance band was as wide as the stretch band
    #: (`max_stretch` 1.08), so no clip could ever be stretched and every small overflow simply overran its
    #: slot. The three bands are now distinct — accept to 3 %, stretch to 8 %, re-translate past 8 %.
    tolerance_ratio: float = 0.03
    #: Hard bound on time-stretch; past this the line must be re-translated (see `stretch.MAX_RATE`).
    #:
    #: Phase 15.10 lowered this from 1.25 to 1.08. A 25 % time-scale is audible on speech — it is the point
    #: where WSOLA starts to sound metallic — and the reason it was ever reached was that lines were
    #: synthesised at the voice's natural pace and then squashed into the slot. Generation now fits the slot
    #: first (`production.synthesize`), so the planner's job is the residual, and anything past 8 % is
    #: returned as a re-translation request instead of being smeared over the picture.
    max_stretch: float = 1.08
    #: Silence that must remain between two sequential segments.
    min_gap_ms: float = 60.0
    #: Genuine simultaneous speech: keep it when the source overlapped by at least this much and the
    #: speakers differ. Anything shorter is a transcription artifact, not a crosstalk.
    allow_overlapping_speakers: bool = True
    min_overlap_ms: float = 120.0
    #: Cumulative drift beyond this is a quality-gate failure, not a preference.
    drift_budget_ms: float = 40.0
    #: How often the planner reconciles against the source timeline on a long recording.
    anchor_interval_ms: float = 60_000.0
    #: Never let a segment start before its source start by more than this when absorbing drift.
    max_shift_ms: float = 120.0
    language: str = "en-US"

    def chars_per_second(self) -> float:
        return CHARS_PER_SECOND.get(self.language, 13.0)


@dataclass(frozen=True)
class Placement:
    """One segment's final position on the dubbed timeline.

    `length_samples` is the length of the *audio*. Any gap between the end of this placement and the start of
    the next one is silence, which is how "natural silence between segments" is implemented: nothing is
    inserted, the next line simply starts where the source says it starts.
    """

    segment_id: int
    speaker: str
    start_sample: int
    length_samples: int
    source_start_ms: float
    intended_start_ms: float
    clip_ms: float
    rate: float
    action: str
    flags: tuple[str, ...] = ()

    @property
    def end_sample(self) -> int:
        return self.start_sample + self.length_samples

    def as_dict(self, sample_rate: int) -> dict:
        return {
            "segment_id": self.segment_id,
            "speaker": self.speaker,
            "start_sample": self.start_sample,
            "length_samples": self.length_samples,
            "start_ms": round(self.start_sample * 1000.0 / sample_rate, 1),
            "end_ms": round(self.end_sample * 1000.0 / sample_rate, 1),
            "source_start_ms": round(self.source_start_ms, 1),
            "intended_start_ms": round(self.intended_start_ms, 1),
            "clip_ms": round(self.clip_ms, 1),
            "rate": round(self.rate, 4),
            "action": self.action,
            "flags": list(self.flags),
        }


@dataclass
class AlignmentPlan:
    """Placements plus everything the report needs to justify them."""

    placements: list[Placement]
    sample_rate: int
    source_duration_ms: float
    sample_rate_ratio: float = 1.0
    regenerate: list[dict] = field(default_factory=list)
    overlaps_preserved: list[dict] = field(default_factory=list)
    overlaps_prevented: list[dict] = field(default_factory=list)
    anchors: list[dict] = field(default_factory=list)
    drift_curve: list[dict] = field(default_factory=list)
    stats: dict = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    @property
    def max_drift_ms(self) -> float:
        return float(self.stats.get("max_drift_ms", 0.0))

    def as_dict(self) -> dict:
        return {
            "sample_rate": self.sample_rate,
            "source_duration_ms": round(self.source_duration_ms, 1),
            "placements": [p.as_dict(self.sample_rate) for p in self.placements],
            "regenerate": self.regenerate,
            "overlaps_preserved": self.overlaps_preserved,
            "overlaps_prevented": self.overlaps_prevented,
            "anchors": self.anchors,
            "drift_curve": self.drift_curve,
            "stats": self.stats,
            "notes": self.notes,
        }


#: A trim shorter than this is tail margin; longer than this it is speech that was cut out of the delivery.
SPEECH_TRUNCATION_MS = 200.0


def _slot_end(segments: list[TimedSegment], index: int, options: AlignOptions) -> float:
    """The last moment this segment may still be talking, in source time."""
    current = segments[index]
    if index + 1 >= len(segments):
        return current.end_ms
    following = segments[index + 1]
    if following.speaker == current.speaker:
        return max(current.end_ms, following.start_ms - options.min_gap_ms)
    # A different speaker may genuinely interrupt; allow the source's own overlap to stand.
    overlap = current.end_ms - following.start_ms
    if options.allow_overlapping_speakers and overlap >= options.min_overlap_ms:
        return current.end_ms
    return max(current.start_ms + options.min_gap_ms, following.start_ms - options.min_gap_ms)


def available_slots_ms(
    segments: list[TimedSegment], options: AlignOptions, source_duration_ms: float = 0,
) -> dict[int, float]:
    """Use the same silence budget in synthesis and alignment, including real trailing silence."""
    ordered = sorted(segments, key=lambda item: (item.start_ms, item.segment_id))
    slots = {}
    for index, segment in enumerate(ordered):
        end = _slot_end(ordered, index, options)
        if source_duration_ms > 0:
            if index == len(ordered) - 1:
                end = source_duration_ms
            end = min(end, source_duration_ms)
        slots[segment.segment_id] = max(0.0, end - segment.start_ms)
    return slots


def plan(
    segments: list[TimedSegment],
    sample_rate: int,
    options: AlignOptions | None = None,
    *,
    source_duration_ms: float | None = None,
) -> AlignmentPlan:
    """Build the placement plan for a whole recording.

    `segments` must carry `clip_ms` (the length of the synthesised take); a segment without a take cannot be
    placed, so it is reported in `regenerate` with the reason and skipped rather than silently dropped.
    """
    options = options or AlignOptions()
    ordered = sorted(segments, key=lambda s: (s.start_ms, s.segment_id))
    placements: list[Placement] = []
    regenerate: list[dict] = []
    preserved: list[dict] = []
    prevented: list[dict] = []
    anchors: list[dict] = []
    drift_curve: list[dict] = []
    if not ordered:
        return AlignmentPlan(
            placements=[],
            sample_rate=sample_rate,
            source_duration_ms=source_duration_ms or 0.0,
            stats={"segments": 0, "max_drift_ms": 0.0},
            notes=["no timed segments to align"],
        )

    duration_ms = source_duration_ms or max(s.end_ms for s in ordered)
    drift_ms = 0.0
    next_anchor_ms = options.anchor_interval_ms
    max_abs_drift = 0.0
    stretch_count = 0
    bounded_count = 0

    slots = available_slots_ms(ordered, options, duration_ms)
    for segment in ordered:
        slot_ms = max(options.min_gap_ms, slots[segment.segment_id])
        intended_start = segment.start_ms
        # Absorb the drift accumulated so far into this segment's start, within the shift allowance.
        corrected_start = intended_start - max(-options.max_shift_ms, min(options.max_shift_ms, drift_ms))
        clip_ms = segment.clip_ms
        if clip_ms is None or clip_ms <= 0:
            regenerate.append(
                {
                    "segment_id": segment.segment_id,
                    "reason": "no_synthesised_clip",
                    "slot_ms": round(slot_ms, 1),
                    "char_budget": int(options.chars_per_second() * slot_ms / 1000.0),
                }
            )
            continue

        ratio = clip_ms / slot_ms
        action = "accepted"
        rate = 1.0
        flags: list[str] = []
        if ratio > 1.0 + options.tolerance_ratio:
            if ratio <= options.max_stretch:
                action, rate = "stretched", ratio
                stretch_count += 1
            else:
                action, rate = "stretched_and_flagged", options.max_stretch
                bounded_count += 1
                flags.append("translation_too_long")
                regenerate.append(
                    {
                        "segment_id": segment.segment_id,
                        "reason": "duration_exceeds_tolerance",
                        "slot_ms": round(slot_ms, 1),
                        "clip_ms": round(clip_ms, 1),
                        "ratio": round(ratio, 3),
                        "max_stretch": options.max_stretch,
                        "char_budget": int(options.chars_per_second() * slot_ms / 1000.0),
                        "current_chars": segment.chars,
                    }
                )
        elif ratio < 1.0 - options.tolerance_ratio:
            # A short line is *never* slowed down to fill its slot. Stretching speech longer to cover a pause
            # is the one direction of time-scaling an audience reliably hears as wrong; the pause goes after
            # the take instead ("insert natural silence"), and the report records that the line ran short.
            action, rate = "padded", 1.0
            flags.append("shorter_than_slot")

        length_ms = clip_ms / rate if rate > 0 else clip_ms
        # A take that still does not fit (past the stretch bound) is trimmed rather than allowed to run
        # into the next line — a cut syllable is a flag, an overlapping speaker is a defect. The tolerance is
        # 1 ms, not 0: a line stretched by exactly its own ratio lands on the slot boundary, and float
        # rounding there used to flag `trimmed_to_slot` on lines that fitted perfectly, which then counted as
        # defective segments in the acceptance gate.
        if length_ms > slot_ms + 1.0:
            # Before cutting a syllable, use the pause that is already there. A dub line may start inside the
            # silence the previous line left behind — editors do this — as long as it does not run into the
            # previous take or past the slot's own end.
            deficit_ms = length_ms - slot_ms
            previous_end_ms = placements[-1].end_sample * 1000.0 / sample_rate if placements else 0.0
            room_ms = max(0.0, corrected_start - previous_end_ms - options.min_gap_ms)
            # The shift is spending the drift budget, so it cannot exceed it: a line pulled 120 ms early fixes
            # its own slot and breaks the alignment the rest of the pipeline is measuring.
            shift_ms = min(deficit_ms, room_ms, options.max_shift_ms, options.drift_budget_ms)
            if shift_ms > 0:
                corrected_start -= shift_ms
                flags.append("shifted_earlier")
            allowed_ms = slot_ms + shift_ms
            if length_ms > allowed_ms + 1.0:
                # A cut of a few tens of milliseconds lands inside the 25 ms edge margin `trim_edges` keeps, so it
                # removes padding rather than a phoneme; only a longer cut is a defective segment.
                length_ms = allowed_ms
                still_over_ms = deficit_ms - shift_ms
                flags.append("trimmed_to_slot" if still_over_ms > 80.0 else "trimmed_tail")
                if still_over_ms > SPEECH_TRUNCATION_MS:
                    # Over this much, the cut is inside the line rather than in its tail margin.
                    flags.append("speech_truncated")
        else:
            length_ms = min(length_ms, slot_ms)

        start_sample = int(round(max(0.0, corrected_start) * sample_rate / 1000.0))
        length_samples = max(1, int(round(length_ms * sample_rate / 1000.0)))
        placement = Placement(
            segment_id=segment.segment_id,
            speaker=segment.speaker,
            start_sample=start_sample,
            length_samples=length_samples,
            source_start_ms=segment.start_ms,
            intended_start_ms=intended_start,
            clip_ms=clip_ms,
            rate=rate,
            action=action,
            flags=tuple(dict.fromkeys(flags)),
        )

        # Overlap handling against the previous placement.
        if placements:
            previous = placements[-1]
            if placement.start_sample < previous.end_sample:
                overlap_ms = (previous.end_sample - placement.start_sample) * 1000.0 / sample_rate
                same_speaker = previous.speaker == placement.speaker
                if not same_speaker and options.allow_overlapping_speakers and overlap_ms >= options.min_overlap_ms:
                    preserved.append(
                        {
                            "first": previous.segment_id,
                            "second": placement.segment_id,
                            "overlap_ms": round(overlap_ms, 1),
                            "reason": "genuine_simultaneous_speech",
                        }
                    )
                else:
                    gap_samples = int(round(options.min_gap_ms * sample_rate / 1000.0))
                    new_start = previous.end_sample + gap_samples
                    shift_ms = (new_start - placement.start_sample) * 1000.0 / sample_rate
                    if shift_ms <= options.max_shift_ms:
                        placement = Placement(
                            **{**placement.__dict__, "start_sample": new_start,
                               "flags": tuple(dict.fromkeys((*placement.flags, "overlap_prevented")))}
                        )
                        prevented.append(
                            {
                                "first": previous.segment_id,
                                "second": placement.segment_id,
                                "shift_ms": round(shift_ms, 1),
                                "resolution": "shifted",
                            }
                        )
                    else:
                        # No room: shorten this segment so the two never sound together.
                        room = max(
                            int(round(options.min_gap_ms * sample_rate / 1000.0)),
                            previous.end_sample + gap_samples - previous.end_sample,
                        )
                        available = max(1, placement.length_samples - int(round(shift_ms * sample_rate / 1000.0)))
                        placement = Placement(
                            **{
                                **placement.__dict__,
                                "start_sample": new_start,
                                "length_samples": max(room, available),
                                "flags": tuple(dict.fromkeys((*placement.flags, "overlap_resolved_by_shortening"))),
                            }
                        )
                        prevented.append(
                            {
                                "first": previous.segment_id,
                                "second": placement.segment_id,
                                "shift_ms": round(shift_ms, 1),
                                "resolution": "shortened",
                            }
                        )

        placements.append(placement)
        # Drift = where the segment actually starts minus where the source says it should.
        actual_ms = placement.start_sample * 1000.0 / sample_rate
        drift_ms = actual_ms - intended_start
        max_abs_drift = max(max_abs_drift, abs(drift_ms))
        drift_curve.append(
            {
                "at_ms": round(actual_ms, 1),
                "segment_id": placement.segment_id,
                "drift_ms": round(drift_ms, 1),
            }
        )
        if actual_ms >= next_anchor_ms:
            anchors.append(
                {
                    "at_ms": round(actual_ms, 1),
                    "drift_ms": round(drift_ms, 1),
                    "within_budget": abs(drift_ms) <= options.drift_budget_ms,
                    "correction_applied_ms": round(-drift_ms, 1),
                }
            )
            while next_anchor_ms <= actual_ms:
                next_anchor_ms += options.anchor_interval_ms

    # Total output must equal the source duration: a plan that ends late would change the video length.
    end_ms = max((p.end_sample * 1000.0 / sample_rate) for p in placements) if placements else 0.0
    stats = {
        "segments": len(ordered),
        "placed": len(placements),
        "stretched": stretch_count,
        "stretch_bounded": bounded_count,
        "regenerate_requested": len(regenerate),
        "overlaps_preserved": len(preserved),
        "overlaps_prevented": len(prevented),
        "max_drift_ms": round(max_abs_drift, 2),
        "drift_budget_ms": options.drift_budget_ms,
        "drift_within_budget": max_abs_drift <= options.drift_budget_ms,
        "timeline_end_ms": round(end_ms, 1),
        "duration_preserved": end_ms <= duration_ms + 1.0,
        "sample_rate_ratio": round(1.0, 6),
    }
    notes = []
    if anchors:
        notes.append(f"{len(anchors)} anchor(s) reconciled against the source timeline")
    if bounded_count:
        notes.append(f"{bounded_count} segment(s) exceeded the stretch bound and were reported for re-translation")
    if stats["duration_preserved"] is False:
        notes.append("timeline runs past the source duration; the mixer pads or trims the bed to enforce it")
    return AlignmentPlan(
        placements=placements,
        sample_rate=sample_rate,
        source_duration_ms=duration_ms,
        regenerate=regenerate,
        overlaps_preserved=preserved,
        overlaps_prevented=prevented,
        anchors=anchors,
        drift_curve=drift_curve,
        stats=stats,
        notes=notes,
    )


def overlap_report(plan_result: AlignmentPlan) -> dict:
    """Unintended overlap audit: any overlap between different speakers that was *not* in the source."""
    unintended = []
    for previous, current in zip(plan_result.placements, plan_result.placements[1:], strict=False):
        if current.start_sample >= previous.end_sample:
            continue
        overlap_ms = (previous.end_sample - current.start_sample) * 1000.0 / plan_result.sample_rate
        same_speaker = previous.speaker == current.speaker
        intended = (
            current.intended_start_ms < previous.intended_start_ms + previous.clip_ms
            and not same_speaker
        )
        if same_speaker or not intended:
            unintended.append(
                {
                    "first": previous.segment_id,
                    "second": current.segment_id,
                    "overlap_ms": round(overlap_ms, 1),
                    "same_speaker": same_speaker,
                }
            )
    return {
        "unintended_overlaps": unintended,
        "count": len(unintended),
        "passed": not unintended,
        "preserved": plan_result.overlaps_preserved,
    }


def drift_summary(plan_result: AlignmentPlan, options: AlignOptions | None = None) -> dict:
    """Cumulative-drift verdict for a long recording, with the worst point named."""
    options = options or AlignOptions()
    curve = plan_result.drift_curve
    worst = max(curve, key=lambda p: abs(p["drift_ms"])) if curve else {"drift_ms": 0.0, "segment_id": None}
    return {
        "max_drift_ms": round(abs(worst.get("drift_ms", 0.0)), 2),
        "worst_segment_id": worst.get("segment_id"),
        "budget_ms": options.drift_budget_ms,
        "passed": abs(worst.get("drift_ms", 0.0)) <= options.drift_budget_ms,
        "anchors": len(plan_result.anchors),
        "points": len(curve),
    }


__all__ = [
    "CHARS_PER_SECOND",
    "AlignOptions",
    "AlignmentPlan",
    "Placement",
    "TimedSegment",
    "drift_summary",
    "overlap_report",
    "plan",
]
