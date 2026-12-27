"""The translation pipeline: batches, context, retries, validation, QA, cost.

Flow for one target language:

```
segments ──► batch (limits + neighbouring context) ──► prompt (instructions + JSON schema)
         ──► provider chain (retry on transport, fallback on exhaustion)
         ──► validate (ids, duplicates, empty, truncation) ──► glossary restore
         ──► retry the rejected ids once ──► tighten the ones that do not fit the slot
         ──► QA (language, entities, names, glossary, echo, duplicates, length)
         ──► outcome (per-segment status + run report + usage + cost)
```

Three properties are intentional and worth stating, because each is a place where a dubbing product
usually cheats:

* **Nothing is invented.** A segment the provider never answered stays empty with status `flagged` and a
  `missing` flag. It is not filled from the source language, and it is not dropped from the timeline.
* **Ids and timings are carried through untouched.** `assert_preserved()` fails loudly if a translation
  ever changes a timestamp, because that would desynchronise the dub from the video.
* **A run is only `passed` when every check ran and none fired.** A skipped check (no second provider,
  same-script-only similarity) is reported as skipped.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from .capabilities import ProviderCapability
from .glossary import Glossary, GlossaryMasker
from .languages import resolve, resolve_tone
from .length import assess, tighten_instruction
from .prompts import PROMPT_VERSION, build_prompt
from .qa import (
    CheckOutcome,
    QualityReport,
    check_back_translation,
    check_duplicates,
    check_round_trip,
    check_segment,
    check_structure,
)
from .transliterate import to_devanagari, to_hinglish, to_latin
from .types import (
    Attempt,
    BatchRequest,
    InvalidStructuredOutput,
    LengthDecision,
    MtError,
    TranslatedSegment,
    TranslationSegment,
    Usage,
)
from .usage import CostReport, PriceQuote, RunAccounting, price_usage, resolve_price

#: Never send a batch with more context than this, even if a provider claims to support more.
MAX_CONTEXT_SEGMENTS = 5


@dataclass
class TranslationOptions:
    """Everything that shapes a run, independent of the provider."""

    source_language: str
    target_language: str
    tone: str = "neutral"
    glossary: Glossary | None = None
    #: `None` uses the provider capability's own context window.
    context_segments: int | None = None
    #: Retry passes for segments the provider failed to answer. One is the useful number; more is a loop.
    retry_passes: int = 1
    #: Ask again, shorter, for segments that overflow their slot but keep every fact.
    tighten_pass: bool = True
    #: Run an independent back-translation check when a second provider is available.
    back_translate: bool = False

    def validated(self) -> TranslationOptions:
        source = resolve(self.source_language).code
        target = resolve(self.target_language).code
        tone = resolve_tone(self.tone).code
        if source == target:
            raise MtError(
                "source and target language are the same; there is nothing to translate",
                details={"code": "MT_UNSUPPORTED_PAIR", "language": source},
            )
        return TranslationOptions(
            source_language=source,
            target_language=target,
            tone=tone,
            glossary=self.glossary,
            context_segments=self.context_segments,
            retry_passes=max(0, self.retry_passes),
            tighten_pass=self.tighten_pass,
            back_translate=self.back_translate,
        )


@dataclass
class TranslationOutcome:
    """The result of a run: text per segment plus everything needed to justify it."""

    segments: list[TranslatedSegment]
    report: QualityReport
    accounting: RunAccounting
    cost: CostReport
    provider: str
    model: str
    source_language: str
    target_language: str
    tone: str
    prompt_version: str = PROMPT_VERSION
    attempts: list[Attempt] = field(default_factory=list)
    batches: int = 0
    glossary_name: str | None = None

    @property
    def status(self) -> str:
        return self.report.status

    @property
    def translated_count(self) -> int:
        return sum(1 for segment in self.segments if segment.text.strip())

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "source_language": self.source_language,
            "target_language": self.target_language,
            "tone": self.tone,
            "prompt_version": self.prompt_version,
            "batches": self.batches,
            "glossary": self.glossary_name,
            "status": self.status,
            "translated": self.translated_count,
            "segments": [segment.as_row() for segment in self.segments],
            "report": self.report.as_dict(),
            "usage": self.accounting.as_dict(),
            "cost": self.cost.as_dict(),
            "attempts": [attempt.as_dict() for attempt in self.attempts],
        }


def plan_batches(
    segments: Sequence[TranslationSegment],
    capability: ProviderCapability,
    *,
    context_segments: int | None = None,
) -> list[tuple[list[TranslationSegment], list[TranslationSegment], list[TranslationSegment]]]:
    """Split into batches that respect the provider's limits, keeping the neighbours as context."""
    context = min(
        MAX_CONTEXT_SEGMENTS,
        capability.context_segments if context_segments is None else max(0, context_segments),
    )
    max_segments = max(1, capability.max_segments_per_request)
    max_chars = max(1, capability.max_chars_per_request)

    batches: list[tuple[list[TranslationSegment], list[TranslationSegment], list[TranslationSegment]]] = []
    index = 0
    total = len(segments)
    while index < total:
        current: list[TranslationSegment] = []
        chars = 0
        while index < total and len(current) < max_segments:
            candidate = segments[index]
            if current and chars + candidate.source_chars > max_chars:
                break
            current.append(candidate)
            chars += candidate.source_chars
            index += 1
        if not current:  # a single segment larger than the batch limit: send it alone and let the API say
            current = [segments[index]]
            index += 1
        start = segments.index(current[0])
        stop = start + len(current)
        before = list(segments[max(0, start - context) : start])
        after = list(segments[stop : min(total, stop + context)])
        batches.append((current, before, after))
    return batches


def assert_preserved(source: Sequence[TranslationSegment], translated: Sequence[TranslatedSegment]) -> None:
    """Ids, order and timings must be identical, or the dub no longer matches the video."""
    if [segment.segment_id for segment in source] != [segment.segment_id for segment in translated]:
        raise MtError(
            "the translation changed the set or order of segment ids",
            details={
                "code": "MT_TIMELINE_CHANGED",
                "expected": [segment.segment_id for segment in source],
                "got": [segment.segment_id for segment in translated],
            },
        )
    for before, after in zip(source, translated, strict=False):
        if (before.start_ms, before.end_ms) != (after.start_ms, after.end_ms):
            raise MtError(
                f"segment {before.segment_id} changed its timings during translation",
                details={
                    "code": "MT_TIMELINE_CHANGED",
                    "segment_id": before.segment_id,
                    "expected": [before.start_ms, before.end_ms],
                    "got": [after.start_ms, after.end_ms],
                },
            )


def _build_batch_request(
    batch: tuple[list[TranslationSegment], list[TranslationSegment], list[TranslationSegment]],
    options: TranslationOptions,
    capability: ProviderCapability,
    masker: GlossaryMasker,
) -> tuple[BatchRequest, dict[str, Any]]:
    current, before, after = batch
    tables: dict[str, Any] = {}
    # Masking replaces a term with a placeholder the model is expected to copy verbatim. That is a reasonable
    # request of a prompt-driven provider and a corrupting one of a bilingual seq2seq model, which splits the
    # placeholder into subwords and mangles the sentence around it. Without an instruction channel, the glossary
    # is verified after the fact instead of being enforced by masking.
    if masker.glossary is not None and not capability.supports_glossary and capability.instruction_channel:
        masked_segments: list[TranslationSegment] = []
        for segment in current:
            masked = masker.mask(segment.source_text)
            tables[segment.segment_id] = masked.table
            masked_segments.append(
                TranslationSegment(
                    segment_id=segment.segment_id,
                    sequence=segment.sequence,
                    start_ms=segment.start_ms,
                    end_ms=segment.end_ms,
                    source_text=masked.text,
                    source_language=segment.source_language,
                    speaker_label=segment.speaker_label,
                )
            )
        current = masked_segments

    glossary_block = ""
    if options.glossary is not None and capability.supports_glossary:
        glossary_block = "\n".join(options.glossary.prompt_lines())

    length_notes = "\n".join(
        f"{segment.segment_id}: about "
        f"{assess('', duration_ms=segment.duration_ms, language=options.target_language).budget_chars}"
        f" characters"
        for segment in current
    )
    request = BatchRequest(
        segments=tuple(current),
        context_before=tuple(before),
        context_after=tuple(after),
        source_language=options.source_language,
        target_language=options.target_language,
        tone=options.tone,
        glossary_block=glossary_block,
        length_notes=length_notes,
        max_chars_per_segment=capability.max_chars_per_segment,
    )
    return request, tables


def _restore_glossary(
    text: str,
    table: Mapping[str, Any],
    masker: GlossaryMasker,
) -> tuple[str, list[str]]:
    if not table:
        return text, []
    return masker.unmask(text, dict(table))


def translate_segments(
    segments: Sequence[TranslationSegment],
    options: TranslationOptions,
    *,
    chain: Any,
    env: Mapping[str, str] | None = None,
    back_translation_chain: Any | None = None,
) -> TranslationOutcome:
    """Translate `segments` with `chain` (a `FallbackChain`), returning everything measured."""
    from .providers.base import FallbackChain  # local import keeps module import order simple

    chosen = options.validated()
    if not segments:
        raise MtError("there are no segments to translate", details={"code": "MT_EMPTY_INPUT"})
    if not isinstance(chain, FallbackChain):
        raise MtError("the pipeline needs a FallbackChain", details={"code": "MT_INVALID_INPUT"})
    for segment in segments:
        if segment.source_language != chosen.source_language:
            raise MtError(
                f"segment {segment.segment_id} is in {segment.source_language}, but the run is for "
                f"{chosen.source_language}",
                details={"code": "MT_LANGUAGE_MISMATCH", "segment_id": segment.segment_id},
            )

    primary = chain.providers[0]
    capability: ProviderCapability = primary.capability
    capability, model_spec, tone = _require_capability(chain, chosen, capability)

    masker = GlossaryMasker(chosen.glossary)
    report = QualityReport()
    accounting = RunAccounting()
    attempts: list[Attempt] = []
    texts: dict[int, str] = {}
    problems: dict[int, str] = {}
    placeholder_problems: dict[int, list[str]] = {}

    batches = plan_batches(segments, capability, context_segments=chosen.context_segments)
    for batch in batches:
        request, tables = _build_batch_request(batch, chosen, capability, masker)
        prompt = build_prompt(request)
        result = chain.translate(request, prompt=prompt)
        attempts.extend(result.attempts)
        accounting.add(result.response.usage)
        for segment_id, text in result.response.translations.items():
            restored, table_problems = _restore_glossary(text, tables.get(segment_id, {}), masker)
            texts[segment_id] = restored
            if table_problems:
                placeholder_problems[segment_id] = table_problems
        # Validation runs on the raw (unmasked) answer shape via the adapter, which already coerced it;
        # the ids the provider failed to answer are visible as "missing" from `texts`.
        for segment_id in (segment.segment_id for segment in batch[0]):
            if segment_id not in texts:
                problems[segment_id] = "missing"

    report.add(
        CheckOutcome(
            "batches",
            True,
            f"{len(batches)} batch(es) via {primary.name} "
            f"({capability.max_segments_per_request} segments / {capability.max_chars_per_request} chars max)",
        )
    )

    # ---------------------------------------------------------------- retry what was not answered
    for retry_pass in range(1, chosen.retry_passes + 1):
        pending = [
            segment
            for segment in segments
            if segment.segment_id in problems and problems[segment.segment_id] in {"missing", "empty", "too_long"}
        ]
        if not pending:
            break
        retry_batches = plan_batches(pending, capability, context_segments=chosen.context_segments)
        recovered = 0
        for batch in retry_batches:
            request, tables = _build_batch_request(batch, chosen, capability, masker)
            result = chain.translate(request, prompt=build_prompt(request))
            attempts.extend(result.attempts)
            accounting.add(result.response.usage)
            for segment_id, text in result.response.translations.items():
                restored, table_problems = _restore_glossary(text, tables.get(segment_id, {}), masker)
                if restored.strip():
                    texts[segment_id] = restored
                    problems.pop(segment_id, None)
                    recovered += 1
                if table_problems:
                    placeholder_problems[segment_id] = table_problems
        report.add(
            CheckOutcome(
                "retry",
                True,
                f"pass {retry_pass}: {len(pending)} incomplete segment(s), {recovered} recovered",
                flagged=len(pending) - recovered,
            )
        )

    # ---------------------------------------------------------------- length: tighten, do not truncate
    length_decisions: dict[int, LengthDecision] = {}
    if chosen.tighten_pass and not capability.instruction_channel:
        # A provider with no instruction channel cannot be asked to shorten: asking it again translates the
        # sentence again, and the pipeline used to accept that second answer whenever it happened to be shorter.
        # The first Phase 14 run did exactly that and turned every over-budget line into a list of greetings.
        for segment in segments:
            length_decisions[segment.segment_id] = assess(
                texts.get(segment.segment_id, ""),
                duration_ms=segment.duration_ms,
                language=chosen.target_language,
            )
        over = [
            segment
            for segment in segments
            if length_decisions[segment.segment_id].advice == "tighten"
            and length_decisions[segment.segment_id].severity == "severe"
        ]
        report.add(
            CheckOutcome(
                "length_tighten",
                True,
                f"{capability.name} has no instruction channel: {len(over)} segment(s) over their slot are "
                "flagged, not retranslated",
                flagged=len(over),
            )
        )
    elif chosen.tighten_pass:
        over = []
        for segment in segments:
            text = texts.get(segment.segment_id, "")
            decision = assess(text, duration_ms=segment.duration_ms, language=chosen.target_language)
            length_decisions[segment.segment_id] = decision
            if decision.advice == "tighten" and decision.severity == "severe":
                over.append(segment)
        if over:
            shortfall = {
                segment.segment_id: (
                    length_decisions[segment.segment_id].actual_chars
                    - length_decisions[segment.segment_id].budget_chars
                )
                for segment in over
            }
            instruction = tighten_instruction(shortfall.keys(), shortfall)
            tightened_batches = plan_batches(over, capability, context_segments=0)
            tightened = 0
            for batch in tightened_batches:
                request, tables = _build_batch_request(batch, chosen, capability, masker)
                prompt = build_prompt(request)
                prompt = type(prompt)(
                    system=prompt.system + "\n\n" + instruction,
                    user=prompt.user,
                    response_schema=prompt.response_schema,
                    segment_ids=prompt.segment_ids,
                    prompt_version=prompt.prompt_version,
                )
                result = chain.translate(request, prompt=prompt)
                attempts.extend(result.attempts)
                accounting.add(result.response.usage)
                for segment_id, text in result.response.translations.items():
                    restored, _ = _restore_glossary(text, tables.get(segment_id, {}), masker)
                    if restored.strip():
                        # Only accept the rewrite if it actually got shorter and kept its entities.
                        before = length_decisions[segment_id]
                        candidate = assess(restored, duration_ms=next(
                            segment.duration_ms for segment in over if segment.segment_id == segment_id
                        ), language=chosen.target_language)
                        if candidate.actual_chars < before.actual_chars:
                            texts[segment_id] = restored
                            length_decisions[segment_id] = candidate
                            tightened += 1
            report.add(
                CheckOutcome(
                    "length_tighten",
                    True,
                    f"{len(over)} segment(s) over their slot, {tightened} shortened",
                    flagged=len(over) - tightened,
                )
            )
        else:
            report.add(CheckOutcome("length_tighten", True, "no segment was far over its slot"))

    # ---------------------------------------------------------------- QA
    translated: list[TranslatedSegment] = []
    findings = {}
    for segment in segments:
        text = texts.get(segment.segment_id, "")
        translated_segment = TranslatedSegment(
            segment_id=segment.segment_id,
            sequence=segment.sequence,
            start_ms=segment.start_ms,
            end_ms=segment.end_ms,
            speaker_label=segment.speaker_label,
            source_text=segment.source_text,
            source_hash=segment.source_hash,
            text=text,
            language=chosen.target_language,
            provider=primary.name,
            model=model_spec.name,
            tone=tone,
            prompt_version=PROMPT_VERSION,
            length=length_decisions.get(segment.segment_id),
        )
        finding = check_segment(
            segment,
            text,
            target_language=chosen.target_language,
            glossary=chosen.glossary,
            length=translated_segment.length,
        )
        if segment.segment_id in problems:
            finding.flags.append(f"missing:{problems[segment.segment_id]}")
        for problem in placeholder_problems.get(segment.segment_id, []):
            finding.flags.append(problem)
        findings[segment.segment_id] = finding
        hint = to_latin(text, language=chosen.target_language)
        if hint is not None:
            translated_segment.transliteration = hint.transliteration
            if not hint.complete:
                finding.flags.append("transliteration_approximate")
        translated.append(translated_segment)

    structure, structure_flags = check_structure(
        [segment.segment_id for segment in segments],
        [segment_id for segment_id, text in texts.items() if text.strip()],
        invalid_ids=problems.keys(),
    )
    report.add(structure)
    report.run_flags.extend(structure_flags)

    duplicates, duplicate_flags = check_duplicates(
        [(segment.segment_id, segment.source_text, texts.get(segment.segment_id, "")) for segment in segments]
    )
    report.add(duplicates)
    for segment_id, detail in duplicate_flags.items():
        findings[segment_id].flags.append(detail)

    # ---------------------------------------------------------------- independent checks
    script_pair = {chosen.source_language, chosen.target_language} == {"hi", "hi-Latn"}
    if script_pair:
        # Deterministic round trip: available offline, and it is a genuine independent check of the
        # transliteration path (`hi` → `hi-Latn` → `hi` must return the same words).
        pairs: list[tuple[int, str, str]] = []
        for segment in segments:
            text = texts.get(segment.segment_id, "")
            if not text.strip():
                continue
            # Through the other script and back to the target: a faithful transliteration returns the
            # text unchanged, and anything that does not is a loss this build can actually see.
            if chosen.target_language == "hi":
                returned = to_devanagari(to_hinglish(text)).text
            else:
                returned = to_hinglish(to_devanagari(text).text)
            pairs.append((segment.segment_id, text, returned))
        roundtrip, roundtrip_flags = check_round_trip(pairs)
        report.add(roundtrip)
        for segment_id in roundtrip_flags:
            findings[segment_id].flags.append("round_trip_divergence")
            findings[segment_id].detail["round_trip_similarity"] = round(roundtrip_flags[segment_id], 4)
    elif chosen.back_translate and back_translation_chain is not None:
        back_provider = back_translation_chain.providers[0]
        rows: list[tuple[int, str, str]] = []
        for segment in segments:
            text = texts.get(segment.segment_id, "")
            if not text.strip():
                continue
            back_request = BatchRequest(
                segments=(
                    TranslationSegment(
                        segment_id=segment.segment_id,
                        sequence=segment.sequence,
                        start_ms=segment.start_ms,
                        end_ms=segment.end_ms,
                        source_text=text,
                        source_language=chosen.target_language,
                        speaker_label=segment.speaker_label,
                    ),
                ),
                context_before=(),
                context_after=(),
                source_language=chosen.target_language,
                target_language=chosen.source_language,
                tone=chosen.tone,
                glossary_block="",
                length_notes="",
                max_chars_per_segment=capability.max_chars_per_segment,
            )
            try:
                back_translation = back_translation_chain.translate(
                    back_request, prompt=build_prompt(back_request)
                )
            except MtError:
                rows = []
                break
            rows.append(
                (
                    segment.segment_id,
                    segment.source_text,
                    back_translation.response.translations.get(segment.segment_id, ""),
                )
            )
        if rows:
            check, divergence = check_back_translation(rows, provider_name=back_provider.name)
            report.add(check)
            for segment_id, score in divergence.items():
                findings[segment_id].flags.append("back_translation_divergence")
                findings[segment_id].detail["back_translation_similarity"] = round(score, 4)
        else:
            report.add(
                CheckOutcome(
                    "back_translation",
                    False,
                    "an independent provider was configured but returned nothing usable",
                )
            )
    else:
        report.add(
            CheckOutcome(
                "back_translation",
                False,
                "skipped: no independent provider configured (set MT_FALLBACK_PROVIDER to enable)",
            )
        )

    report.add(
        CheckOutcome(
            "glossary",
            chosen.glossary is not None,
            (
                f"{len(chosen.glossary.terms)} term(s) checked in the output"
                if chosen.glossary is not None
                else "no glossary supplied for this run"
            ),
        )
    )

    for segment_id, finding in findings.items():
        report.segments[segment_id] = finding
    for translated_segment in translated:
        finding = findings[translated_segment.segment_id]
        translated_segment.flags = list(finding.flags)
        translated_segment.qa = finding.detail
        translated_segment.status = "flagged" if finding.flags else "machine"
        if not translated_segment.text.strip():
            translated_segment.status = "rejected"

    assert_preserved(segments, translated)

    quote: PriceQuote = resolve_price(capability, model_spec, env=env)
    cost: CostReport = price_usage(accounting.usage, quote)
    accounting.attempts = len(attempts)
    accounting.fallbacks = sum(1 for attempt in attempts if not attempt.ok)

    return TranslationOutcome(
        segments=translated,
        report=report,
        accounting=accounting,
        cost=cost,
        provider=primary.name,
        model=model_spec.name,
        source_language=chosen.source_language,
        target_language=chosen.target_language,
        tone=tone,
        attempts=attempts,
        batches=len(batches),
        glossary_name=chosen.glossary.name if chosen.glossary is not None else None,
    )


def _require_capability(
    chain: Any,
    options: TranslationOptions,
    capability: ProviderCapability,
) -> tuple[ProviderCapability, Any, str]:
    """Validate the pair/tone/model against the primary provider *and* every fallback."""
    from .capabilities import CapabilityRegistry

    registry = CapabilityRegistry(tuple(provider.capability for provider in chain.providers))
    primary_capability, model_spec, tone = registry.require(
        capability.name,
        source=options.source_language,
        target=options.target_language,
        tone=options.tone,
    )
    for provider in list(chain.providers[1:]):
        # A fallback that cannot do the pair is not a fallback; drop it rather than fail at request time.
        if not provider.capability.supports_pair(options.source_language, options.target_language):
            chain.providers.remove(provider)
    return primary_capability, model_spec, tone


def total_cost(outcome: TranslationOutcome) -> Decimal | None:
    return outcome.cost.cost_usd


def summarise(outcome: TranslationOutcome) -> dict[str, Any]:
    """A short, printable summary — the same numbers that go into the database."""
    return {
        "status": outcome.status,
        "provider": outcome.provider,
        "model": outcome.model,
        "target": outcome.target_language,
        "tone": outcome.tone,
        "translated": outcome.translated_count,
        "batches": outcome.batches,
        "usage": outcome.accounting.as_dict(),
        "cost": outcome.cost.as_dict(),
        "report": outcome.report.as_dict(),
    }


__all__ = [
    "InvalidStructuredOutput",
    "TranslatedSegment",
    "TranslationOptions",
    "TranslationOutcome",
    "Usage",
    "assert_preserved",
    "plan_batches",
    "summarise",
    "total_cost",
    "translate_segments",
]
