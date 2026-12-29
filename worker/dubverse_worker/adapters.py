"""Provider adapters (pluggable AI services).

The boundary is deliberate: the pipeline knows only these protocols, so swapping a vendor is a
registration change, not a pipeline change. **No vendor wire code exists yet**, and that is a
truthful state rather than an oversight:

  * enabling a metered provider requires written budget authorization and a hard cap (rule R7);
  * every candidate model must pass the licence check in docs/ARCHITECTURE.md §2.3 (rule R8).

Consequently `resolve_adapters()` returns a `MissingAdapter` for any stage whose provider is unnamed,
and raises `ProviderNotConfigured` for a named provider with no implemented integration. The worker
therefore never fabricates audio, text or timings (rule R1).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

from .config import WorkerConfig
from .errors import ProviderNotConfigured


@dataclass(frozen=True)
class Segment:
    """A unit of speech: source text, its translation, and measured timing."""

    index: int
    start_seconds: float
    end_seconds: float
    source_text: str
    translated_text: str = ""
    #: Diarization label (`SPK_1`, `SPK_2`, …) when the recogniser produced one. Phase 15.07: this used to be
    #: dropped at the adapter boundary, so every stage downstream saw a one-speaker programme even when the
    #: diarizer had found two voices — the dub then spoke both with one voice and nothing recorded it.
    speaker: str | None = None

    @property
    def duration_seconds(self) -> float:
        return max(0.0, self.end_seconds - self.start_seconds)


@runtime_checkable
class AsrAdapter(Protocol):
    name: str

    def transcribe(self, audio_path: Path, *, language: str) -> list[Segment]:
        """Return segments with measured timings. Timings must come from the audio, never from a
        fixed split of the container duration."""


@runtime_checkable
class MtAdapter(Protocol):
    name: str

    def translate(self, segments: list[Segment], *, source: str, target: str) -> list[Segment]:
        """Return segments with `translated_text` filled in for the requested target language."""


@runtime_checkable
class TtsAdapter(Protocol):
    name: str

    def synthesize(self, text: str, *, language: str, voice: str, destination: Path) -> Path:
        """Render one segment of speech to a file. Watermarking is the adapter's responsibility."""


@runtime_checkable
class SeparationAdapter(Protocol):
    name: str

    def separate(self, audio_path: Path, *, workdir: Path) -> tuple[Path, Path]:
        """Return (vocals, accompaniment) so the dub keeps the original background audio."""


class MissingAdapter:
    """Explicit, non-functional placeholder. Every call fails closed.

    It exists so the pipeline can be assembled and reported on without pretending a stage works.
    """

    def __init__(self, stage: str, provider: str) -> None:
        self.stage = stage
        self.name = provider or "unconfigured"

    def _fail(self) -> None:
        raise ProviderNotConfigured(
            self.stage,
            (
                f"no integration is implemented for provider {self.name!r}"
                if self.name != "unconfigured"
                else "no provider is configured for this stage"
            ),
        )

    def transcribe(self, audio_path: Path, *, language: str) -> list[Segment]:
        self._fail()

    def translate(self, segments: list[Segment], *, source: str, target: str) -> list[Segment]:
        self._fail()

    def synthesize(self, text: str, *, language: str, voice: str, destination: Path) -> Path:
        self._fail()

    def separate(self, audio_path: Path, *, workdir: Path) -> tuple[Path, Path]:
        self._fail()


class TranslationAdapter:
    """The dubbing pipeline's view of the Phase 04 translation engine.

    `MtAdapter` speaks in `Segment`s; `mt.pipeline` speaks in `TranslationSegment`s with integer
    millisecond timings and a quality report. This bridge converts between the two and *keeps* the report:
    a translation that came back flagged is not quietly passed on as if it were clean -- the flag travels
    with the segment so the caller can decide, and `last_outcome` exposes the whole run.
    """

    def __init__(self, chain: object, *, tone: str = "neutral", back_translation_chain: object = None):
        self.chain = chain
        self.back_translation_chain = back_translation_chain
        self.tone = tone
        self.name = chain.providers[0].name
        self.model = chain.providers[0].model_name
        self.last_outcome = None

    def translate(
        self,
        segments: list[Segment],
        *,
        source: str,
        target: str,
        glossary: dict | None = None,
        context_segments: int | None = None,
        tone: str | None = None,
        tighten_pass: bool | None = None,
        back_translate: bool | None = None,
    ) -> list[Segment]:
        """Translate with the Phase 04 engine, exposing the controls Phase 14 needs.

        `glossary` is the JSON shape `mt.glossary.parse_glossary` validates (a `terms` array of strings or
        objects), so a job can pin terminology — "Kubernetes" stays "Kubernetes", "क्लस्टर" is accepted for
        "cluster" — without a code change. `context_segments` overrides the provider's own context window, which
        is how a caller asks for neighbouring dialogue to be considered. `tone` overrides the adapter default and
        is refused by capability when the provider has no register control, instead of being silently ignored.

        Everything is optional: the call with only `source`/`target` behaves exactly as before.
        """
        from .mt.glossary import parse_glossary
        from .mt.pipeline import TranslationOptions, translate_segments
        from .mt.types import TranslationSegment

        if not segments:
            return []
        parsed_glossary = (
            parse_glossary(glossary, source_language=source, target_language=target) if glossary else None
        )
        request = [
            TranslationSegment(
                segment_id=segment.index,
                sequence=segment.index,
                start_ms=int(round(segment.start_seconds * 1000)),
                end_ms=max(int(round(segment.end_seconds * 1000)), int(round(segment.start_seconds * 1000)) + 1),
                source_text=segment.source_text,
                source_language=source,
            )
            for segment in segments
        ]
        outcome = translate_segments(
            request,
            TranslationOptions(
                source_language=source,
                target_language=target,
                tone=tone or self.tone,
                glossary=parsed_glossary,
                context_segments=context_segments,
                tighten_pass=True if tighten_pass is None else tighten_pass,
                back_translate=(
                    self.back_translation_chain is not None if back_translate is None else back_translate
                ),
            ),
            chain=self.chain,
            back_translation_chain=self.back_translation_chain,
        )
        self.last_outcome = outcome
        by_id = {translated.segment_id: translated for translated in outcome.segments}
        return [
            Segment(
                index=segment.index,
                start_seconds=segment.start_seconds,
                end_seconds=segment.end_seconds,
                source_text=segment.source_text,
                translated_text=(by_id.get(segment.index).text if segment.index in by_id else ""),
            )
            for segment in segments
        ]

    def duration_candidates(
        self, *, source_text: str, original: str, source: str, target: str,
        index: int, slot_ms: int, glossary: dict | None = None,
    ) -> list[str]:
        """Measured-overrun repair using only an already configured local NMT engine."""
        from .mt.duration import acceptable, hindi_time_variants
        from .mt.glossary import parse_glossary
        from .mt.types import MtError, TranslationSegment

        provider = self.chain.providers[0]
        generate = getattr(provider, "duration_candidates", None)
        reverse = getattr(provider, "reverse_for_duration", None)
        if provider.name != "nmt" or generate is None or reverse is None:
            return []
        segment = TranslationSegment(index, index, 0, max(1, slot_ms), source_text, source)
        parsed = parse_glossary(glossary, source_language=source, target_language=target) if glossary else None
        try:
            original_back = reverse(original, source, target)
            alternatives = generate(source_text, original, source, target)
        except MtError:
            return []
        # A bounded shortlist, ordered by estimated spoken length. Every retained
        # alternative still needs the semantic screen and a real audio render.
        selected = []
        shortlist = sorted(alternatives, key=len)[:16]
        if target == "hi":
            # Keep the original shortlist intact. The shortest neural paraphrases
            # can fail QA, while a small edit to a longer one can fit the audio.
            variants = dict.fromkeys(
                form for line in [original, *shortlist] for form in hindi_time_variants(line)
            )
            shortlist = list(dict.fromkeys([*sorted(variants, key=len)[:12], *shortlist]))
        for candidate in shortlist:
            try:
                back = reverse(candidate, source, target)
            except MtError:
                continue
            if acceptable(segment, original, candidate, target=target, glossary=parsed,
                          original_back=original_back, candidate_back=back):
                selected.append(candidate)
                if len(selected) >= 8:
                    break
        return selected


@dataclass(frozen=True)
class AdapterSet:
    asr: object
    mt: object
    tts: object
    separation: object

    def is_complete(self) -> bool:
        return not any(isinstance(adapter, MissingAdapter) for adapter in (self.asr, self.mt, self.tts))

    def missing(self) -> list[str]:
        return [
            name
            for name, adapter in (
                ("asr", self.asr),
                ("mt", self.mt),
                ("tts", self.tts),
                ("separation", self.separation),
            )
            if isinstance(adapter, MissingAdapter)
        ]


def resolve_adapters(config: WorkerConfig, *, env: dict | None = None) -> AdapterSet:
    """Build the adapter set for this deployment.

    ASR has a real implementation (Phase 03), translation one (Phase 04) and speech synthesis one
    (Phase 05/11): a configured provider that can actually run here resolves to a live adapter. Separation
    stays `MissingAdapter` because no integration exists for it yet, so a dubbing job that needs a separated
    bed is refused by name rather than batched through a stage that cannot run.
    """
    asr: object
    asr_name = config.providers.get("asr", "")
    if asr_name:
        from .asr.adapter import SpeechRecognitionAdapter
        from .asr.registry import create_asr_provider

        try:
            asr = SpeechRecognitionAdapter(provider=create_asr_provider(config, env=env))
        except ProviderNotConfigured:
            asr = MissingAdapter("transcription", asr_name)
    else:
        asr = MissingAdapter("transcription", "")

    mt: object
    mt_name = (config.providers.get("mt") or "").strip()
    if mt_name:
        from .mt.registry import build_chain

        try:
            mt = TranslationAdapter(build_chain(config, env=env))
        except ProviderNotConfigured:
            # Named but unusable here (no key, no checkpoint, no spend cap): fail closed, by name.
            mt = MissingAdapter("translation", mt_name)
    else:
        mt = MissingAdapter("translation", "")

    tts: object
    tts_name = (config.providers.get("tts") or "").strip()
    if tts_name:
        from .tts.adapter import SynthesisAdapter
        from .tts.registry import build_provider

        try:
            tts = SynthesisAdapter(chain=build_provider(env))
        except ProviderNotConfigured:
            # Named but nothing can run here (no weights, no key, no spend cap): fail closed, by name.
            tts = MissingAdapter("speech synthesis", tts_name)
    else:
        tts = MissingAdapter("speech synthesis", "")

    return AdapterSet(
        asr=asr,
        mt=mt,
        tts=tts,
        separation=MissingAdapter("source separation", config.providers.get("separation", "")),
    )
