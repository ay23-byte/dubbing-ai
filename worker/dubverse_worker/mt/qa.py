"""Translation quality assurance: the checks that run before anything is called "translated".

Every check here is either deterministic (numbers, glossary terms, duplicates, language, length) or
explicitly marked as not executed. None of them ever *approves* a translation by itself, and the run
status is `passed` only when zero flags fired — there is no threshold that quietly converts doubt into
approval.

The catalogue, with the failure each one catches:

| check | catches |
|---|---|
| `structure` | missing / duplicated / unknown segment ids, empty text |
| `language` | the provider returned the source text, or the wrong language ("untranslated content") |
| `entities` | an altered or dropped number, date, time, currency amount or unit |
| `names` | a name that disappeared or was invented |
| `glossary` | a required term that was not used verbatim / as specified |
| `instruction_echo` | the model obeyed text inside the transcript instead of translating it |
| `duplicates` | two different source lines collapsed to the same output (a merge, not a translation) |
| `length` | a translation far too long or far too short for the speaker's slot |
| `similarity` | target content barely overlaps the source (executed only where scripts allow it) |
| `back_translation` | an independent round trip disagrees with the source (executed when available) |

`back_translation` is the "independent check where practical" the brief asks for: the translation is
translated back by a *different* provider and compared with the original using chrF. It is skipped — and
reported as skipped, never as passed — when no second provider is configured.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from . import language_id
from .glossary import Glossary
from .glossary import verify as verify_glossary
from .languages import resolve
from .length import LengthDecision, assess
from .metrics import chrf, compare_entities
from .prompts import detect_instruction_echo
from .transliterate import to_devanagari, to_hinglish
from .types import LengthDecision as LengthDecisionType
from .types import TranslatedSegment, TranslationSegment

#: Flags that mean "do not show this as machine output without a human looking".
ERROR_FLAGS = frozenset(
    {
        "empty",
        "untranslated",
        "script_mismatch",
        "instruction_echo",
        "number_missing",
        "number_invented",
        "name_missing",
        "name_invented",
        "glossary_missing",
        "structure_problem",
    }
)
#: Flags that mean "review, but the text is usable".
WARN_FLAGS = frozenset(
    {
        "duplicate_text",
        "length_over",
        "length_short",
        "low_similarity",
        "back_translation_divergence",
        "transliteration_approximate",
        "language_uncertain",
        "name_unverified",
    }
)

#: Below this chrF, an independent back-translation is considered divergent enough to flag.
BACK_TRANSLATION_FLOOR = 0.35
#: Below this content-word overlap (same-script pairs only), a translation is suspicious.
SIMILARITY_FLOOR = 0.12
#: Round-trip tolerance for the *script* check: text is compared with itself after passing through the
#: other script and back, so the expected result is exact (1.0). The small allowance absorbs punctuation
#: normalisation; anything below it is a genuine loss (e.g. the chandrabindu in हूँ does not survive
#: romanisation, which this check is supposed to surface).
ROUND_TRIP_FLOOR = 0.99
#: A translation shorter than this fraction of the length its source implies has probably lost a clause.
SOURCE_SHORTFALL_RATIO = 0.55
#: Below this many source characters, "short" carries no information at all.
MIN_SOURCE_CHARS_FOR_SHORTFALL = 12


@dataclass
class SegmentFinding:
    """What fired for one segment."""

    segment_id: int
    flags: list[str] = field(default_factory=list)
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def severity(self) -> str:
        if any(flag.split(":")[0] in ERROR_FLAGS for flag in self.flags):
            return "error"
        if self.flags:
            return "warn"
        return "ok"

    @property
    def usable(self) -> bool:
        return self.severity != "error"

    def as_dict(self) -> dict[str, Any]:
        return {"segment_id": self.segment_id, "severity": self.severity, "flags": self.flags, "detail": self.detail}


@dataclass
class CheckOutcome:
    """One check's execution record. `executed=False` is a first-class, visible state."""

    name: str
    executed: bool
    detail: str
    flagged: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {"check": self.name, "executed": self.executed, "detail": self.detail, "flagged": self.flagged}


@dataclass
class QualityReport:
    """The whole-run verdict, with the reasons attached."""

    checks: list[CheckOutcome] = field(default_factory=list)
    segments: dict[int, SegmentFinding] = field(default_factory=dict)
    run_flags: list[str] = field(default_factory=list)

    def add(self, outcome: CheckOutcome) -> None:
        self.checks.append(outcome)

    def check(self, name: str) -> CheckOutcome | None:
        """Look one check up by name; `executed=False` means it did not run, which is not the same as OK."""
        return next((outcome for outcome in self.checks if outcome.name == name), None)

    def flag(self, segment_id: int, flag: str, **detail: Any) -> None:
        finding = self.segments.setdefault(segment_id, SegmentFinding(segment_id))
        if flag not in finding.flags:
            finding.flags.append(flag)
        if detail:
            finding.detail.update(detail)

    @property
    def counts(self) -> dict[str, int]:
        severities = [finding.severity for finding in self.segments.values()]
        return {
            "segments": len(self.segments),
            "ok": sum(1 for severity in severities if severity == "ok"),
            "warn": sum(1 for severity in severities if severity == "warn"),
            "error": sum(1 for severity in severities if severity == "error"),
        }

    @property
    def status(self) -> str:
        counts = self.counts
        if counts["error"] or "structure_problem" in self.run_flags:
            return "failed"
        if counts["warn"] or self.run_flags:
            return "flagged"
        return "passed"

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "counts": self.counts,
            "run_flags": list(self.run_flags),
            "checks": [check.as_dict() for check in self.checks],
            "segments": [finding.as_dict() for finding in self.segments.values()],
            "summary": self.summary(),
        }

    def summary(self) -> str:
        counts = self.counts
        if self.status == "passed":
            return f"{counts['segments']} segments checked, no flags raised"
        parts = []
        if counts["error"]:
            parts.append(f"{counts['error']} segment(s) need correction")
        if counts["warn"]:
            parts.append(f"{counts['warn']} segment(s) worth a look")
        if self.run_flags:
            parts.append(", ".join(self.run_flags))
        return "; ".join(parts) or "no checks executed"


#: Capitalised words that are ordinary English, not names. Without this, "Hello, Priya" reports "Hello"
#: as a missing name and every good translation is flagged: a false positive here costs the reviewer the
#: same attention as a real one, so the list is worth the maintenance.
_NOT_NAMES = frozenset(
    """
    a an the this that these those there here it its is are was were be been being am do does did done
    have has had can could will would shall should may might must not no yes please thank thanks sorry
    hello hi hey okay ok so then now just also very really well good great fine sure and but or if when
    while after before because since though although however meanwhile finally first next last today
    tomorrow yesterday tonight now later soon again still even only both each every all some any none
    i you he she we they me him her us them my your his our their what which who whom whose where why
    how oh wow um uh er hmm right left one two three four five six seven eight nine ten
    dr mr mrs ms prof sir madam shri sri smt ji
    """.split()
)


def _name_candidates(source_text: str) -> list[str]:
    """Capitalised or acronym-shaped tokens that plausibly are names.

    Two filters, each earned from a false positive on a good translation: a common English word or an
    honorific is not a name however it is capitalised, and a token must contain a letter. A
    sentence-initial *content* word is still treated as a name — "Bengaluru is busy" has one — because
    dropping it would mean a name at the start of a segment is never checked at all.
    """
    candidates: list[str] = []
    for token in source_text.replace("\u2019", "'").split():
        cleaned = token.strip(".,!?;:\"'()[]\u2014\u2013")
        if len(cleaned) < 2 or not any(character.isalpha() for character in cleaned):
            continue
        caps_lead = cleaned[0].isupper() and not cleaned.isupper()
        shouted = cleaned.isupper() and cleaned.isalpha() and 2 <= len(cleaned) <= 6
        if (caps_lead or shouted) and cleaned.lower() not in _NOT_NAMES:
            candidates.append(cleaned)
    return candidates


def _name_forms(name: str, target_language: str) -> tuple[set[str], bool]:
    """Acceptable renderings of a name in the target, and whether we could generate them.

    A name in a Hindi dub may be written in Devanagari or kept in Latin script; both are correct, so both
    are accepted. For Japanese, kanji renderings cannot be generated from a Latin name without a
    dictionary, so the check reports `name_unverified` rather than pretending the name is missing.
    """
    forms = {name, name.lower()}
    if target_language == "hi":
        forms.add(to_devanagari(name).text)
        return forms, True
    if target_language == "hi-Latn":
        forms.add(to_hinglish(name))
        return forms, True
    if target_language in {"ja", "ko", "ar", "bn", "ta", "te", "ru"}:
        return forms, False
    return forms, True


def check_segment(
    segment: TranslationSegment,
    translation: str,
    *,
    target_language: str,
    glossary: Glossary | None,
    length: LengthDecisionType | None = None,
) -> SegmentFinding:
    """All reference-free checks for one segment."""
    finding = SegmentFinding(segment.segment_id)
    text = translation.strip()

    if not text:
        finding.flags.append("empty")
        return finding

    source = segment.source_text.strip()
    if text == source and len(source) > 3:
        finding.flags.append("untranslated")
        finding.detail["untranslated_reason"] = "identical to the source"

    same_language, guess = language_id.matches_language(text, target_language)
    if not same_language:
        if guess.method == "script-mismatch":
            finding.flags.append("script_mismatch")
        else:
            finding.flags.append("untranslated" if text == source else "language_uncertain")
        finding.detail["language_guess"] = guess.as_dict()

    echo = detect_instruction_echo(text)
    if echo:
        finding.flags.append("instruction_echo")
        finding.detail["echo"] = echo

    entities = compare_entities(source, text)
    if entities.missing:
        finding.flags.append("number_missing")
        finding.detail["missing_entities"] = entities.missing
    if entities.invented:
        finding.flags.append("number_invented")
        finding.detail["invented_entities"] = entities.invented

    name_findings: list[str] = []
    unverified: list[str] = []
    for name in _name_candidates(source):
        forms, checkable = _name_forms(name, target_language)
        if not checkable:
            unverified.append(name)
            continue
        if not any(form in text for form in forms):
            name_findings.append(name)
    if name_findings:
        finding.flags.append("name_missing")
        finding.detail["missing_names"] = name_findings
    if unverified:
        finding.flags.append("name_unverified")
        finding.detail["unverified_names"] = unverified

    violations, matched = verify_glossary(source, text, glossary)
    if violations:
        finding.flags.append("glossary_missing")
        finding.detail["glossary_violations"] = violations
    if matched:
        finding.detail["glossary_terms"] = matched

    decision = length or assess(text, duration_ms=segment.duration_ms, language=target_language)
    if decision.severity in {"warn", "severe"} and decision.advice == "tighten":
        finding.flags.append("length_over")
        finding.detail["length"] = decision.as_dict()
    elif decision.advice == "expand" and _shorter_than_the_source_allows(source, text, target_language):
        # Only a *source-relative* shortfall is worth a reviewer's attention. A four-second slot with a
        # seven-character sentence in it is a faithful translation of a short line, not a dropped clause,
        # and flagging it would put every greeting in the review queue.
        finding.flags.append("length_short")
        finding.detail["length"] = decision.as_dict()

    if _same_script(source, text, target_language):
        overlap = chrf(text, source)
        if overlap < SIMILARITY_FLOOR:
            finding.flags.append("low_similarity")
            finding.detail["source_similarity"] = round(overlap, 4)
    return finding


def _shorter_than_the_source_allows(source: str, text: str, target_language: str) -> bool:
    """Is the translation implausibly short *for what it was translating*?"""
    from .languages import resolve

    if len(source.strip()) < MIN_SOURCE_CHARS_FOR_SHORTFALL:
        return False
    expected = len(source.strip()) * resolve(target_language).expansion_vs_english
    return len(text.strip()) < expected * SOURCE_SHORTFALL_RATIO


def _same_script(source: str, target: str, target_language: str) -> bool:
    """chrF between source and target is only meaningful when *both* are in the target's script.

    A Latin-script source translated into Devanagari scores near zero on character overlap no matter how
    correct it is, so comparing them would flag every good translation. When the scripts differ, this
    check simply does not run — and says so, rather than passing.
    """
    expected = language_id.EXPECTED_SCRIPT.get(target_language)
    if expected is None:
        return False
    target_profile = language_id.script_profile(target)
    source_profile = language_id.script_profile(source)
    return target_profile.dominant == expected and source_profile.dominant == expected


def check_structure(
    expected_ids: Sequence[int],
    returned_ids: Iterable[int],
    *,
    invalid_ids: Iterable[int] = (),
) -> tuple[CheckOutcome, list[str]]:
    """Segment-level completeness. Duplicates are handled by the validator, which sees the raw answer."""
    expected = list(expected_ids)
    returned = set(returned_ids)
    invalid = set(invalid_ids)
    missing = [segment_id for segment_id in expected if segment_id not in returned and segment_id not in invalid]
    unknown = sorted(returned - set(expected))
    flags: list[str] = []
    if missing:
        flags.append(f"missing_segments:{len(missing)}")
    if unknown:
        flags.append(f"unknown_segments:{len(unknown)}")
    detail = f"{len(expected) - len(missing)}/{len(expected)} segments translated"
    if missing:
        detail += f"; missing {missing[:10]}"
    if unknown:
        detail += f"; unknown ids {unknown[:10]}"
    return CheckOutcome("structure", True, detail, flagged=len(missing) + len(unknown)), flags


def check_duplicates(entries: Sequence[tuple[int, str, str]]) -> tuple[CheckOutcome, dict[int, str]]:
    """Different source lines producing identical output — usually a model losing count.

    Only when the *sources* differ: two identical source lines legitimately translate identically, and
    flagging that would teach reviewers to ignore the flag.
    """
    by_text: dict[str, list[tuple[int, str]]] = {}
    for segment_id, source_text, translation in entries:
        key = translation.strip().lower()
        if len(key) < 8:  # "yes", "ok" and "thanks" legitimately repeat
            continue
        by_text.setdefault(key, []).append((segment_id, source_text))
    flagged: dict[int, str] = {}
    for _text, group in by_text.items():
        sources = {source.strip().lower() for _segment_id, source in group}
        if len(group) > 1 and len(sources) > 1:
            for segment_id, _source in group:
                flagged[segment_id] = f"duplicate_text:{len(group)} segments share this text"
    return (
        CheckOutcome(
            "duplicates",
            True,
            f"{len(flagged)} segment(s) share text with a differently-worded source",
            flagged=len(flagged),
        ),
        flagged,
    )


def check_back_translation(
    pairs: Sequence[tuple[int, str, str]],
    *,
    provider_name: str,
) -> tuple[CheckOutcome, dict[int, float]]:
    """Compare an independent back-translation against the original source.

    `pairs` is `(segment_id, original_source, back_translated)`. The comparison is chrF, and the floor is
    deliberately low: a back-translation is itself a lossy round trip, so this check is for catching
    gross omissions and inversions, not for ranking translations.
    """
    scores: dict[int, float] = {}
    for segment_id, original, back in pairs:
        scores[segment_id] = chrf(back, original)
    flagged = {segment_id: value for segment_id, value in scores.items() if value < BACK_TRANSLATION_FLOOR}
    return (
        CheckOutcome(
            "back_translation",
            True,
            f"independent round trip via {provider_name}: {len(flagged)}/{len(scores)} below chrF "
            f"{BACK_TRANSLATION_FLOOR}",
            flagged=len(flagged),
        ),
        flagged,
    )


def check_round_trip(pairs: Sequence[tuple[int, str, str]]) -> tuple[CheckOutcome, dict[int, float]]:
    """Script-pair consistency: `hi → hi-Latn → hi` must return the text unchanged.

    `pairs` is `(segment_id, target_text, target_text_after_a_trip_through_the_other_script)`. This is the
    independent check available offline: it is exact for a faithful transliteration, and it catches the
    real losses (the chandrabindu, long vowels) that a language check cannot see.
    """
    scores = {segment_id: chrf(back, original) for segment_id, original, back in pairs}
    flagged = {segment_id: value for segment_id, value in scores.items() if value < ROUND_TRIP_FLOOR}
    return (
        CheckOutcome(
            "round_trip",
            True,
            f"transliteration round trip: {len(flagged)}/{len(scores)} segment(s) below chrF "
            f"{ROUND_TRIP_FLOOR} against the original spelling",
            flagged=len(flagged),
        ),
        flagged,
    )


def summarise_lengths(decisions: Mapping[int, LengthDecision]) -> dict[str, Any]:
    values = list(decisions.values())
    return {
        "measured": len(values),
        "over_budget": sum(1 for value in values if value.over_budget),
        "severe": sum(1 for value in values if value.severity == "severe"),
        "advice_tighten": sum(1 for value in values if value.advice == "tighten"),
        "advice_expand": sum(1 for value in values if value.advice == "expand"),
    }


def language_of(text: str) -> str:
    """Convenience for reports: the detected language code, never used to approve anything."""
    return language_id.detect(text).code


def target_description(target_language: str) -> str:
    language = resolve(target_language)
    return f"{language.english_name} ({language.script})"


def attach(
    report: QualityReport,
    translated: TranslatedSegment,
    finding: SegmentFinding,
) -> TranslatedSegment:
    """Copy a finding onto a `TranslatedSegment`, deriving its status from the flags."""
    translated.flags = list(finding.flags)
    translated.qa = finding.detail
    translated.status = "flagged" if finding.flags else "machine"
    return translated
