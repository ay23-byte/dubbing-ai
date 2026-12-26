"""Script-variant provider: `hi` ↔ `hi-Latn` by transliteration.

This is a *real* translation path with a narrow, honest definition: Hindi and romanised Hindi are the
same words in different scripts, so converting between them is deterministic and needs no model. It is
registered as a provider because the pipeline should not care how a target language is produced — and
because it is the one path this build can execute end to end with no network, no key and no weights.

What it is not: semantic translation. `en → hi` is not this provider's business, and the capability
registry refuses it.

`hi-Latn → hi` is lossy in a specific, measured way (romanisation collapses vowel length and sibilants),
so the adapter reports `approximate_tokens` and round-trip mismatches. The pipeline turns those into
review flags rather than letting a misspelt Hindi word pass as machine output.
"""

from __future__ import annotations

from ..capabilities import SCRIPT_VARIANT, ProviderAvailability, ProviderCapability
from ..prompts import PromptPayload
from ..transliterate import to_devanagari, to_hinglish
from ..types import (
    BatchRequest,
    InvalidStructuredOutput,
    MtError,
    ProviderResponse,
    Usage,
)


class ScriptVariantProvider:
    """Transliteration between Devanagari and romanised Hindi."""

    name = "script_variant"
    model_name = "brahmic-transliteration-1"

    def __init__(self, *, capability: ProviderCapability = SCRIPT_VARIANT) -> None:
        self.capability = capability
        self.model_spec = capability.model(self.model_name)
        self.model_name = self.model_spec.name

    def validate(self) -> ProviderAvailability:
        return ProviderAvailability(
            name=self.name,
            configured=True,
            available=True,
            detail="in-repo transliteration tables; no network, no weights (hi ↔ hi-Latn only)",
            model=self.model_name,
        )

    def translate(self, batch: BatchRequest, *, prompt: PromptPayload | None = None) -> ProviderResponse:
        source = batch.source_language
        target = batch.target_language
        if (source, target) not in (self.capability.pairs or frozenset()):
            raise MtError(
                f"{self.name} only converts between Hindi and romanised Hindi; asked for {source} → {target}",
                details={
                    "code": "MT_UNSUPPORTED_PAIR",
                    "provider": self.name,
                    "source": source,
                    "target": target,
                },
            )

        mapped: dict[int, str] = {}
        approximate: dict[int, list[str]] = {}
        for segment in batch.segments:
            if target == "hi-Latn":
                text = to_hinglish(segment.source_text).strip()
            else:
                result = to_devanagari(segment.source_text)
                text = result.text.strip()
                if result.approximate:
                    approximate[segment.segment_id] = result.approximate_tokens
            if not text:
                raise InvalidStructuredOutput(
                    f"transliteration produced no text for segment {segment.segment_id}",
                    details={"code": "MT_EMPTY_OUTPUT", "provider": self.name, "id": segment.segment_id},
                )
            mapped[segment.segment_id] = text

        source_chars = sum(len(segment.source_text) for segment in batch.segments)
        return ProviderResponse(
            translations=mapped,
            usage=Usage(
                requests=1,
                input_chars=source_chars,
                output_chars=sum(len(value) for value in mapped.values()),
            ),
            model=self.model_name,
            raw={"approximate_tokens": approximate} if approximate else None,
            detected_source_language=source,
        )
