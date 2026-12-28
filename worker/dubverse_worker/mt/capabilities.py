"""Capability registry: what each translation provider can actually do, and how it is priced.

Two problems this solves, both of which produced real bugs in the audit:

1. **"Supported" was a list of strings in the UI.** Nothing stopped a job being queued for a language or
   a tone a provider cannot do. Here the supported set is data with a `validate()` that *refuses*, so a
   paid call is never made for something the provider will silently mishandle (Google Translate, for
   example, has no register control at all — asking it for "formal" would produce whatever it produces
   and we would have to call that "formal", which would be a lie).

2. **Cost was invisible.** Every entry carries the model ids that are valid, the batching limits the
   vendor documents, and pricing *with the date it was checked*. Where a price is not published per
   unit (DeepL is subscription-based), the cost is reported as `unknown` rather than as zero.

Facts below were checked against vendor documentation on 2026-12-26 (see `docs/` links in
`PROVIDER_DOCS`); `VERIFIED_ON` records that date, and `docs/PHASE_04_REPORT.md` says how to re-check
them. Model ids are validated strictly: an unknown id is refused unless the operator extends the list
with `MT_EXTRA_MODELS`, so a typo in configuration cannot silently downgrade to a different model.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from .languages import BY_CODE, TONES_BY_CODE, resolve, resolve_tone
from .types import UnknownModel, UnsupportedPair, UnsupportedTone

#: Date the vendor behaviour and prices below were last checked. Anything older than a quarter should
#: be re-verified before a billing deployment (see `docs/DEPLOYMENT.md` §6).
VERIFIED_ON = "2026-12-26"

PROVIDER_DOCS: dict[str, str] = {
    "gemini": "https://ai.google.dev/gemini-api/docs/structured-output",
    "openai": "https://platform.openai.com/docs/guides/structured-outputs",
    "deepl": "https://developers.deepl.com/docs/getting-started/supported-languages",
    "google_cloud": "https://cloud.google.com/translate/docs/reference/rest/v2/translate",
    "madlad": "https://github.com/google-research/google-research/tree/master/madlad_400",
    "script_variant": "docs/ARCHITECTURE.md §2.3 (in-repo transliteration)",
    "nmt": "https://github.com/argosopentech/argos-translate (CTranslate2 recipe for OPUS-MT checkpoints)",
}

PricingMode = Literal["per_token", "per_char", "free", "subscription"]
StructuredMode = Literal["json_schema", "json_object", "text", "passthrough"]


@dataclass(frozen=True)
class ModelSpec:
    """One validated model id and what it costs.

    Prices are per 1M tokens (token-priced models) or per 1M characters (character-priced models) in
    USD, or `None` when the vendor does not publish a per-unit price. `None` propagates all the way to
    the run report as `cost_status: "unknown"` — never as $0.00, which would read as "free".
    """

    name: str
    input_price: float | None = None
    output_price: float | None = None
    price_per_mchar: float | None = None
    pricing_note: str = ""
    deprecated_on: str | None = None
    notes: str = ""

    @property
    def priced(self) -> bool:
        return (self.input_price is not None and self.output_price is not None) or self.price_per_mchar is not None

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "input_price_per_mtok": self.input_price,
            "output_price_per_mtok": self.output_price,
            "price_per_mchar": self.price_per_mchar,
            "pricing_note": self.pricing_note,
            "deprecated_on": self.deprecated_on,
            "notes": self.notes,
            "priced": self.priced,
        }


@dataclass(frozen=True)
class ProviderCapability:
    """Everything the engine may assume about a provider. Immutable and serialisable for `/ready`."""

    name: str
    kind: Literal["hosted", "local", "script"]
    #: Valid model ids, first one is the default unless `default_model` says otherwise.
    models: tuple[ModelSpec, ...]
    default_model: str
    #: Target languages this provider can produce, as canonical codes from `languages.LANGUAGES`.
    languages: frozenset[str]
    tones: frozenset[str]
    pricing: PricingMode
    structured: StructuredMode
    supports_glossary: bool
    #: Providers with a native register parameter (DeepL `formality`) rather than prompt-only tone.
    native_formality: frozenset[str] = frozenset()
    #: Explicit pair allow-list; `None` means "any ordered pair of `languages`".
    pairs: frozenset[tuple[str, str]] | None = None
    max_segments_per_request: int = 50
    max_chars_per_request: int = 10_000
    max_chars_per_segment: int = 2_000
    #: How many neighbouring segments are sent as context; 0 means the provider sees one segment only.
    context_segments: int = 2
    metered: bool = True
    #: Languages whose script the provider output can be checked against (all of them, in practice).
    transliteration: bool = False
    #: Whether the provider can be told *how* to answer — a character budget, "make this shorter", a placeholder
    #: to leave untouched. A prompt-driven model can; a bilingual seq2seq model cannot: it re-translates, and a
    #: second translation of the same sentence is a different sentence, not a shortening. Phase 14 found this the
    #: expensive way (see `docs/PHASE_14_REPORT.md` §4.3), so the pipeline asks before it assumes.
    instruction_channel: bool = True
    notes: str = ""

    def model(self, name: str | None = None) -> ModelSpec:
        wanted = name or self.default_model
        for spec in self.models:
            if spec.name == wanted:
                return spec
        raise UnknownModel(
            f"{wanted!r} is not a validated model for {self.name}; known: "
            + ", ".join(spec.name for spec in self.models),
            details={
                "code": "MT_MODEL_UNKNOWN",
                "provider": self.name,
                "model": wanted,
                "known": [spec.name for spec in self.models],
            },
        )

    def supports_pair(self, source: str, target: str) -> bool:
        if self.pairs is not None:
            return (source, target) in self.pairs
        return source in self.languages and target in self.languages

    def supports_tone(self, tone: str) -> bool:
        return tone in self.tones

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "default_model": self.default_model,
            "models": [spec.as_dict() for spec in self.models],
            "languages": sorted(self.languages),
            "tones": sorted(self.tones),
            "pairs": sorted(f"{s}->{t}" for s, t in self.pairs) if self.pairs else None,
            "pricing": self.pricing,
            "structured": self.structured,
            "supports_glossary": self.supports_glossary,
            "native_formality": sorted(self.native_formality),
            "max_segments_per_request": self.max_segments_per_request,
            "max_chars_per_request": self.max_chars_per_request,
            "context_segments": self.context_segments,
            "metered": self.metered,
            "verified_on": VERIFIED_ON,
            "notes": self.notes,
        }


def _models(*specs: ModelSpec) -> tuple[ModelSpec, ...]:
    return specs


#: Gemini: prompt-driven tone, glossary and context; JSON schema output; token pricing.
#: Prices are the published paid-tier list for gemini-2.5-flash (input $0.30 / output $2.50 per 1M).
GEMINI = ProviderCapability(
    name="gemini",
    kind="hosted",
    default_model="gemini-2.5-flash",
    models=_models(
        ModelSpec(
            "gemini-2.5-flash",
            input_price=0.30,
            output_price=2.50,
            pricing_note="paid tier list price per 1M tokens (checked 2026-12-26)",
            notes="structured output via responseMimeType+responseJsonSchema; general-use 2.5 routing "
            "has been announced to change, so pin the model id deliberately",
        ),
        ModelSpec(
            "gemini-2.5-pro",
            pricing_note="tiered by context length; configure MT_PRICE_GEMINI_PRO_* rather than guessing",
        ),
        ModelSpec("gemini-2.0-flash", pricing_note="price not verified here; configure before enabling billing"),
    ),
    languages=frozenset(BY_CODE),
    tones=frozenset(TONES_BY_CODE),
    pricing="per_token",
    structured="json_schema",
    supports_glossary=True,
    max_segments_per_request=60,
    max_chars_per_request=24_000,
    context_segments=3,
    notes="multilingual LLM: tone, glossary, document context are prompt-level and verified post-hoc",
)

#: OpenAI chat completions: `response_format.json_schema` with `strict: true`.
OPENAI = ProviderCapability(
    name="openai",
    kind="hosted",
    default_model="gpt-4o-mini",
    models=_models(
        ModelSpec(
            "gpt-4o-mini",
            input_price=0.15,
            output_price=0.60,
            pricing_note="list price per 1M tokens (checked 2026-12-26)",
            deprecated_on="2027-01-14",
            notes="cheapest structured-output model; listed for deprecation — pin or migrate before then",
        ),
        ModelSpec("gpt-4o", input_price=2.50, output_price=10.0, pricing_note="list price (checked 2026-12-26)"),
        ModelSpec("gpt-4.1-mini", input_price=0.40, output_price=1.60, pricing_note="list price (checked 2026-12-26)"),
        ModelSpec("gpt-4.1", pricing_note="price not verified here; configure before enabling billing"),
    ),
    languages=frozenset(BY_CODE),
    tones=frozenset(TONES_BY_CODE),
    pricing="per_token",
    structured="json_schema",
    supports_glossary=True,
    max_segments_per_request=60,
    max_chars_per_request=24_000,
    context_segments=3,
    notes="`json_schema` strict mode requires gpt-4o-mini / gpt-4o-2024-08-06 or later",
)

#: DeepL: the only adapter with a real register parameter (`formality`), and per-language features.
#: Glossaries are unavailable for Hindi/Bengali/Tamil (vendor feature matrix), so `supports_glossary`
#: is refined per pair at run time by `DeepLCapability`.
DEEPL = ProviderCapability(
    name="deepl",
    kind="hosted",
    default_model="deepl-v2",
    models=_models(
        ModelSpec(
            "deepl-v2",
            price_per_mchar=None,
            pricing_note="subscription plans with a character allowance; enter the contracted effective "
            "rate via MT_PRICE_DEEPL_PER_MCHAR — the list has no per-character price",
        ),
    ),
    languages=frozenset({"en", "de", "fr", "es", "pt", "ja", "ko", "hi", "ar"}),
    tones=frozenset({"neutral", "formal", "casual"}),
    # `formality` covers these targets only (vendor docs); other languages accept no register control.
    native_formality=frozenset({"de", "fr", "es", "pt", "ja"}),
    pricing="subscription",
    structured="text",
    supports_glossary=True,
    max_segments_per_request=50,
    max_chars_per_request=30_000,
    context_segments=0,
    notes="no document context: each text is translated independently, which is why context_segments=0",
)

#: Google Cloud Translation v2 (Basic): positionally matched results, no register control, no glossary.
GOOGLE_CLOUD = ProviderCapability(
    name="google_cloud",
    kind="hosted",
    default_model="nmt",
    models=_models(
        ModelSpec(
            "nmt",
            price_per_mchar=20.0,
            pricing_note="$20 per 1M characters for Cloud Translation - Basic (checked 2026-12-26)",
        ),
        ModelSpec(
            "translation-llm",
            price_per_mchar=None,
            pricing_note="v3 resource name required; not supported by this v2 adapter",
            notes="listed so the refusal is explicit rather than a silent fallback to nmt",
        ),
    ),
    languages=frozenset(BY_CODE),
    # v2 has no register parameter; asking for a tone would produce an unverifiable claim.
    tones=frozenset({"neutral"}),
    pricing="per_char",
    structured="text",
    supports_glossary=False,
    max_segments_per_request=100,
    max_chars_per_request=28_000,
    context_segments=0,
    notes="v2 only: no glossary (that is v3), no formality, results matched by position",
)

#: MADLAD-400 (Apache-2.0) on our own hardware: no per-call cost, no tone control, no context.
#: NLLB-200 is deliberately absent: its weights are CC-BY-NC and forbidden in the production path.
MADLAD = ProviderCapability(
    name="madlad",
    kind="local",
    default_model="madlad-400-3b-mt",
    models=_models(
        ModelSpec(
            "madlad-400-3b-mt",
            notes="Apache-2.0 weights; must be present locally (never downloaded at request time)",
        ),
        ModelSpec("madlad-400-7b-mt", notes="larger checkpoint, same licence and interface"),
    ),
    languages=frozenset(BY_CODE),
    tones=frozenset({"neutral"}),
    pricing="free",
    structured="text",
    supports_glossary=False,
    max_segments_per_request=8,
    max_chars_per_request=2_000,
    context_segments=0,
    notes="local inference: cost is compute, not an API; glossary terms are preserved by placeholders",
)

#: Script-variant provider: `hi` <-> `hi-Latn` by transliteration. Real, deterministic, and the one
#: translation path this build can execute end to end without a network provider.
SCRIPT_VARIANT = ProviderCapability(
    name="script_variant",
    kind="script",
    default_model="brahmic-transliteration-1",
    models=_models(ModelSpec("brahmic-transliteration-1", notes="in-repo transliteration tables; no model weights")),
    languages=frozenset({"hi", "hi-Latn"}),
    tones=frozenset({"neutral"}),
    pairs=frozenset({("hi", "hi-Latn"), ("hi-Latn", "hi")}),
    pricing="free",
    structured="passthrough",
    supports_glossary=False,
    max_segments_per_request=200,
    max_chars_per_request=100_000,
    context_segments=0,
    transliteration=True,
    instruction_channel=False,
    metered=False,
    notes="same words, different script: transliteration, not semantic translation",
)


#: Local OPUS-MT (Marian) checkpoints executed by CTranslate2 — the engine Phase 14 actually runs.
#:
#: One checkpoint per direction, so `pairs` is an explicit allow-list rather than "any ordered pair of
#: these languages": having `en->hi` and `en->es` does not give `hi->es`, and pivoting through English
#: would be a different (lossy) operation that this build refuses to call translation.
#:
#: `tones` is `neutral` only. Marian has no register parameter, and the glossary is applied by the caller
#: (`pipeline.GlossaryMasker`, placeholders), not by the model — so `supports_glossary` stays False and
#: glossary protection is reported as a pipeline feature, exactly as it is for `madlad`.
NMT = ProviderCapability(
    name="nmt",
    kind="local",
    default_model="opus-mt-ct2",
    models=_models(
        ModelSpec(
            "opus-mt-ct2",
            notes="Helsinki-NLP OPUS-MT weights (CC-BY-4.0) exported to CTranslate2 int8; "
            "bilingual, ~100 MB per direction, mounted at MT_NMT_MODEL_DIR",
        ),
    ),
    languages=frozenset({"en", "hi", "es", "ja"}),
    tones=frozenset({"neutral"}),
    pairs=frozenset(
        {
            ("en", "hi"),
            ("hi", "en"),
            ("en", "es"),
            ("es", "en"),
            ("en", "ja"),
            ("ja", "en"),
        }
    ),
    pricing="free",
    structured="text",
    supports_glossary=False,
    # A seq2seq model sees one segment; neighbouring sentences are sent by batching only, not as context.
    context_segments=0,
    # A bilingual Marian model takes text and returns text: no budget, no "shorter", no placeholder discipline.
    instruction_channel=False,
    max_segments_per_request=64,
    max_chars_per_request=20_000,
    metered=False,
    notes="bilingual Marian model: cannot invent a wrong target language, cannot honour a register, "
    "and refuses pairs it has no checkpoint for instead of pivoting",
)


class CapabilityRegistry:
    """Look-up with refusal. `resolve` never returns a provider that cannot do the job asked."""

    def __init__(self, capabilities: tuple[ProviderCapability, ...] = ()) -> None:
        self._by_name: dict[str, ProviderCapability] = {}
        for capability in capabilities:
            self.register(capability)

    def register(self, capability: ProviderCapability) -> None:
        self._by_name[capability.name] = capability

    def names(self) -> list[str]:
        return sorted(self._by_name)

    def get(self, name: str) -> ProviderCapability:
        key = (name or "").strip().lower()
        if key not in self._by_name:
            raise UnsupportedPair(
                f"{name!r} is not a known translation provider; known: {', '.join(self.names())}",
                details={"code": "MT_UNSUPPORTED_PAIR", "provider": name, "known": self.names()},
            )
        return self._by_name[key]

    def require(
        self,
        name: str,
        *,
        source: str,
        target: str,
        tone: str | None = None,
        model: str | None = None,
    ) -> tuple[ProviderCapability, ModelSpec, str]:
        """Validate a request *before* any money is spent. Returns (capability, model spec, tone code)."""
        capability = self.get(name)
        source_code = resolve(source).code
        target_code = resolve(target).code
        tone_code = resolve_tone(tone).code
        spec = capability.model(model)

        if not capability.supports_pair(source_code, target_code):
            raise UnsupportedPair(
                f"{capability.name} cannot translate {source_code} → {target_code}",
                details={
                    "code": "MT_UNSUPPORTED_PAIR",
                    "provider": capability.name,
                    "source": source_code,
                    "target": target_code,
                    "languages": sorted(capability.languages),
                },
            )
        if not capability.supports_tone(tone_code):
            raise UnsupportedTone(
                f"{capability.name} has no {tone_code!r} register; it supports "
                f"{', '.join(sorted(capability.tones))}",
                details={
                    "code": "MT_UNSUPPORTED_TONE",
                    "provider": capability.name,
                    "tone": tone_code,
                    "supported": sorted(capability.tones),
                },
            )
        if spec.deprecated_on:
            # Not an error: the model still works today, but the report must say so.
            pass
        return capability, spec, tone_code

    def providers_for(self, source: str, target: str) -> list[str]:
        source_code = resolve(source).code
        target_code = resolve(target).code
        return sorted(
            name
            for name, capability in self._by_name.items()
            if capability.supports_pair(source_code, target_code)
        )

    def as_dict(self) -> dict[str, Any]:
        return {name: capability.as_dict() for name, capability in sorted(self._by_name.items())}


def with_extra_models(capability: ProviderCapability, extra: dict[str, float | None] | None) -> ProviderCapability:
    """Extend a provider's validated model list from configuration (`MT_EXTRA_MODELS`).

    Operators need to adopt a new model id before we ship a registry update, but an unknown id must
    still be an explicit, priced decision — so the override carries prices and never inherits the
    default model's. A model added this way with no price reports `cost_status: unknown`.
    """
    if not extra:
        return capability
    specs = list(capability.models)
    known = {spec.name for spec in specs}
    for name, price in extra.items():
        if name in known:
            continue
        specs.append(
            ModelSpec(
                name,
                price_per_mchar=price,
                pricing_note="operator-supplied via MT_EXTRA_MODELS (not verified by this repository)",
            )
        )
    return ProviderCapability(
        **{**capability.__dict__, "models": tuple(specs)},
    )


DEFAULT_REGISTRY = CapabilityRegistry((NMT, GEMINI, OPENAI, DEEPL, GOOGLE_CLOUD, MADLAD, SCRIPT_VARIANT))


@dataclass
class ProviderAvailability:
    """Result of `check_availability`: usable or not, and exactly why."""

    name: str
    configured: bool
    available: bool
    detail: str
    missing: list[str] = field(default_factory=list)
    model: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "configured": self.configured,
            "available": self.available,
            "detail": self.detail,
            "missing": list(self.missing),
            "model": self.model,
        }
