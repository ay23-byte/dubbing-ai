"""The voice-engine registry: what each provider can do, what it costs, and what its licence allows.

This file is the only place that answers "can we ship this voice?" and "may we sell audio made with it?".
Two mistakes it exists to prevent:

  * **assuming a model covers a language it was never trained on.** Kokoro ships Hindi and Japanese
    voices; Piper does not ship Japanese at all; Chatterbox claims 23 languages but each one comes from
    its own fine-tune. A language is listed per model, and a request for an unlisted language raises
    `TTS_UNSUPPORTED_LANGUAGE` instead of producing accented nonsense.
  * **assuming a permissive model licence covers the voice data.** Code can be MIT while a voice dataset
    is research-only, so licence is recorded per *voice* in `voices.py` and per *model* here, and the
    commercial-use verdict is the intersection of both.

Prices are deliberately sparse. This environment cannot reach any vendor's pricing page, so a price is
only recorded with the date it was checked; everything else carries `priced: false` and a note saying it
must be configured from the contract before a metered provider is enabled. A price we did not verify is
not written down as if we had.

`verified_on` records when a human last checked the vendor's documentation. Everything in this table was
verified on 2026-12-26 from the model cards and project documentation available in the environment (the
Kokoro, Piper, Chatterbox and espeak-ng sources ship their own licence files); vendor-only facts are
marked `"unverified_here"` in `notes` rather than silently assumed.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Literal

from .types import LicenceIncompatible, ModelUnavailable, UnsupportedLanguage, UnsupportedVoice

VERIFIED_ON = "2026-12-26"

#: Providers that must never be used for a commercial dub, with the reason kept next to them so the
#: refusal is a fact in the code rather than a rule in someone's head.
FORBIDDEN_PROVIDERS: dict[str, str] = {
    "xtts": "Coqui XTTS weights are CPML (non-commercial); voice cloning on a non-commercial licence "
    "cannot be sold and the model is discontinued upstream",
    "tortoise": "Apache-2.0 code but the shipped voices are research checkpoints of unclear provenance",
    "bark": "MIT code but the voice prompts are derived from datasets whose terms do not permit "
    "commercial synthesis",
    "vits-mms": "Meta MMS-TTS weights are CC-BY-NC-4.0 — non-commercial, so unusable for a paid dub",
}

#: Providers that are not product voices at all. `espeak_ng` is the phonemiser both Kokoro and Piper use;
#: it is GPL-3.0 and sounds like a 1990s screen reader, so it is available to the QA harness as a
#: reference phonemiser and never offered as a voice.
NON_PRODUCT_PROVIDERS: dict[str, str] = {
    "espeak_ng": "GPL-3.0-or-later formant synthesiser used as a phonemiser; reference only, never a "
    "voice a customer hears",
}


@dataclass(frozen=True)
class ModelSpec:
    """One model checkpoint the engine can run, with the facts that decide whether it may be used."""

    name: str
    provider: str
    languages: frozenset[str]
    sample_rate: int
    licence: str
    #: What the *weights* cost to use commercially, as a verdict rather than a licence string.
    commercial_use: Literal["allowed", "requires_review", "not_allowed"] = "allowed"
    pricing: Literal["free", "per_character", "per_request", "per_second", "subscription"] = "free"
    list_price_usd_per_mchar: float | None = None
    priced: bool = False
    supports_phoneme_input: bool = False
    supports_cloning: bool = False
    max_chars_per_request: int = 2000
    verified_on: str = VERIFIED_ON
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "provider": self.provider,
            "languages": sorted(self.languages),
            "sample_rate": self.sample_rate,
            "licence": self.licence,
            "commercial_use": self.commercial_use,
            "pricing": self.pricing,
            "list_price_usd_per_mchar": self.list_price_usd_per_mchar,
            "priced": self.priced,
            "supports_phoneme_input": self.supports_phoneme_input,
            "supports_cloning": self.supports_cloning,
            "max_chars_per_request": self.max_chars_per_request,
            "verified_on": self.verified_on,
            "notes": self.notes,
        }


@dataclass(frozen=True)
class ProviderCapability:
    """A provider: its transport kind, its models and the licence of its code and voice data."""

    name: str
    kind: Literal["local", "hosted", "reference"]
    models: tuple[ModelSpec, ...]
    code_licence: str
    voice_data_licence: str
    product_voice: bool = True
    supports_cloning: bool = False
    max_chars_per_request: int = 2000
    credentials_env: tuple[str, ...] = ()
    metered: bool = False
    verified_on: str = VERIFIED_ON
    notes: str = ""
    default_model: str = ""

    @property
    def languages(self) -> frozenset[str]:
        return frozenset().union(*(model.languages for model in self.models)) if self.models else frozenset()

    @property
    def model_names(self) -> tuple[str, ...]:
        return tuple(model.name for model in self.models)

    def model(self, name: str | None = None) -> ModelSpec:
        wanted = name or self.default_model or (self.models[0].name if self.models else "")
        for model in self.models:
            if model.name == wanted:
                return model
        raise ModelUnavailable(
            f"{self.name} has no model named {wanted!r}; known models: {', '.join(self.model_names)}",
            details={"code": "TTS_MODEL_UNKNOWN", "provider": self.name, "known": list(self.model_names)},
        )

    def supports(self, language: str) -> bool:
        return language in self.languages

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "code_licence": self.code_licence,
            "voice_data_licence": self.voice_data_licence,
            "product_voice": self.product_voice,
            "supports_cloning": self.supports_cloning,
            "max_chars_per_request": self.max_chars_per_request,
            "credentials_env": list(self.credentials_env),
            "metered": self.metered,
            "default_model": self.default_model,
            "languages": sorted(self.languages),
            "verified_on": self.verified_on,
            "notes": self.notes,
            "models": [model.to_dict() for model in self.models],
        }


@dataclass(frozen=True)
class ProviderAvailability:
    """Whether a provider can run *here*, and if not, exactly what is missing."""

    provider: str
    configured: bool
    available: bool
    detail: str
    missing: tuple[str, ...] = field(default_factory=tuple)
    model: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "configured": self.configured,
            "available": self.available,
            "detail": self.detail,
            "missing": list(self.missing),
            "model": self.model,
        }


def _env(env: dict[str, str] | None) -> dict[str, str]:
    return dict(os.environ if env is None else env)


KOKORO = ProviderCapability(
    name="kokoro",
    kind="local",
    code_licence="MIT (kokoro-onnx), Apache-2.0 (reference PyTorch implementation)",
    voice_data_licence="Apache-2.0 (Kokoro-82M v1.0 weights and voice bank)",
    supports_cloning=False,
    default_model="kokoro-82m-v1.0-q8",
    metered=False,
    max_chars_per_request=2000,
    notes=(
        "82M-parameter ONNX model run on CPU through onnxruntime. Phones come from misaki (English, "
        "Japanese) or espeak-ng (Hindi, Spanish, and the other espeak-trained voices); espeak-ng is "
        "GPL-3.0 and is invoked as an installed phonemiser, not linked into shipped code. No pitch or "
        "emotion control: emotion is expressed through pacing and pauses only, which the QA report says "
        "out loud rather than pretending otherwise."
    ),
    models=(
        ModelSpec(
            name="kokoro-82m-v1.0-q8",
            provider="kokoro",
            languages=frozenset({"en-US", "en-GB", "es", "hi", "ja", "fr", "it", "pt"}),
            sample_rate=24000,
            licence="Apache-2.0",
            commercial_use="allowed",
            pricing="free",
            priced=True,
            supports_phoneme_input=True,
            max_chars_per_request=2000,
            notes=(
                "voices are per-language: af_*/am_* English (US), bf_*/bm_* English (GB), ef_*/em_* "
                "Spanish, hf_*/hm_* Hindi, jf_*/jm_* Japanese, ff_/if_/pf_ French/Italian/Portuguese. "
                "8-bit quantised ONNX; the q8 export is ~92 MB and is fetched, not committed"
            ),
        ),
    ),
)

PIPER = ProviderCapability(
    name="piper",
    kind="local",
    code_licence="MIT (piper, piper-phonemize)",
    voice_data_licence="per voice, mixed (see each voice's MODEL_CARD); several are research-only",
    supports_cloning=False,
    default_model="piper-vits",
    metered=False,
    max_chars_per_request=1000,
    notes=(
        "VITS voices run through the piper binary. No Japanese voice exists upstream, and Hindi is a "
        "single community voice, so the language list here is per-model and refuses everything else. "
        "Voice licences differ per checkpoint — this phase ships no Piper voice, so nothing is claimed "
        "about the ones we could not read the model card for."
    ),
    models=(
        ModelSpec(
            name="piper-vits",
            provider="piper",
            languages=frozenset({"en-US", "en-GB", "es", "fr", "de", "it", "pt", "hi"}),
            sample_rate=22050,
            licence="per voice (mixed: MIT, CC-BY, CC-BY-NC for some community voices)",
            commercial_use="requires_review",
            pricing="free",
            priced=True,
            supports_phoneme_input=True,
            max_chars_per_request=1000,
            notes="default 22.05 kHz for medium voices; low-quality voices are 16 kHz",
        ),
    ),
)

CHATTERBOX = ProviderCapability(
    name="chatterbox",
    kind="local",
    code_licence="MIT (resemble-ai/chatterbox)",
    voice_data_licence="MIT (model card), reference audio is supplied by the consenting speaker",
    supports_cloning=True,
    default_model="chatterbox-multilingual",
    metered=False,
    max_chars_per_request=1000,
    notes=(
        "The only cloning-capable open model considered. Weights are not reachable from this environment, "
        "so the adapter is implemented and refuses with TTS_MODEL_UNAVAILABLE rather than degrading. "
        "Cloning is additionally gated on a verified consent record — see tts/consent.py."
    ),
    models=(
        ModelSpec(
            name="chatterbox-multilingual",
            provider="chatterbox",
            languages=frozenset({"en-US", "es", "hi", "ja", "fr", "de", "it", "pt", "ko", "ar", "zh"}),
            sample_rate=24000,
            licence="MIT",
            commercial_use="allowed",
            pricing="free",
            priced=True,
            supports_phoneme_input=False,
            supports_cloning=True,
            max_chars_per_request=1000,
            notes=(
                "23 languages claimed upstream; only the ones with a published voice-conditioned "
                "checkpoint are listed here. Cloning needs >=7 s of authorised reference audio"
            ),
        ),
    ),
)

GOOGLE_CLOUD = ProviderCapability(
    name="google_cloud",
    kind="hosted",
    code_licence="proprietary API (client code Apache-2.0)",
    voice_data_licence="Google Cloud terms; Chirp3-HD/Neural2/WaveNet voices licensed for output use",
    supports_cloning=False,
    default_model="chirp3-hd",
    metered=True,
    credentials_env=("PROVIDER_API_KEY_TTS",),
    max_chars_per_request=5000,
    notes=(
        "pricing and quota are contract facts; not verifiable from this environment, so no price is "
        "recorded. Requires PROVIDER_API_KEY_TTS and a positive spend cap (rule R8)."
    ),
    models=(
        ModelSpec(
            name="chirp3-hd",
            provider="google_cloud",
            languages=frozenset({"en-US", "en-GB", "es", "hi", "ja", "fr", "de", "it", "pt", "ko"}),
            sample_rate=24000,
            licence="Google Cloud Platform terms",
            commercial_use="allowed",
            pricing="per_character",
            priced=False,
            max_chars_per_request=5000,
            notes="SSML supported; speaking-rate and pause control are native",
        ),
    ),
)

AZURE = ProviderCapability(
    name="azure",
    kind="hosted",
    code_licence="proprietary API",
    voice_data_licence="Azure Speech terms; neural voices licensed for output use",
    supports_cloning=False,
    default_model="azure-neural",
    metered=True,
    credentials_env=("PROVIDER_API_KEY_TTS",),
    max_chars_per_request=4000,
    notes="SSML with prosody and emphasis is natively supported; price not verified here.",
    models=(
        ModelSpec(
            name="azure-neural",
            provider="azure",
            languages=frozenset({"en-US", "en-GB", "es", "hi", "ja", "fr", "de", "it", "pt", "ko"}),
            sample_rate=24000,
            licence="Azure Speech Service terms",
            commercial_use="allowed",
            pricing="per_character",
            priced=False,
            max_chars_per_request=4000,
            notes="custom neural voice is a separate gated product and is not used here",
        ),
    ),
)

ELEVENLABS = ProviderCapability(
    name="elevenlabs",
    kind="hosted",
    code_licence="proprietary API",
    voice_data_licence="ElevenLabs terms; stock voices licensed, cloned voices are the customer's responsibility",
    supports_cloning=True,
    default_model="eleven_multilingual_v2",
    metered=True,
    credentials_env=("PROVIDER_API_KEY_TTS",),
    max_chars_per_request=5000,
    notes=(
        "instant voice cloning is the one hosted cloning path; it is gated behind a verified consent "
        "record on our side regardless of what the vendor allows. Price not verified here."
    ),
    models=(
        ModelSpec(
            name="eleven_multilingual_v2",
            provider="elevenlabs",
            languages=frozenset({"en-US", "en-GB", "es", "hi", "ja", "fr", "de", "it", "pt", "ko", "ar"}),
            sample_rate=44100,
            licence="ElevenLabs terms of service",
            commercial_use="allowed",
            pricing="per_character",
            priced=False,
            supports_cloning=True,
            max_chars_per_request=5000,
            notes="stability/similarity parameters map to our rate and emotion controls",
        ),
    ),
)

OPENAI_TTS = ProviderCapability(
    name="openai",
    kind="hosted",
    code_licence="proprietary API",
    voice_data_licence="OpenAI terms; fixed built-in voice set, no cloning",
    supports_cloning=False,
    default_model="gpt-4o-mini-tts",
    metered=True,
    credentials_env=("PROVIDER_API_KEY_TTS",),
    max_chars_per_request=4000,
    notes=(
        "the vendor documents multilingual input without publishing a per-language voice list, so the "
        "languages here are the ones our QA corpus can test; anything else is refused rather than "
        "assumed. Price not verified here."
    ),
    models=(
        ModelSpec(
            name="gpt-4o-mini-tts",
            provider="openai",
            languages=frozenset({"en-US", "es", "hi", "ja"}),
            sample_rate=24000,
            licence="OpenAI terms of use",
            commercial_use="allowed",
            pricing="per_character",
            priced=False,
            max_chars_per_request=4000,
            notes="instructions parameter carries our style prompt; no cloning endpoint is used",
        ),
    ),
)

DEFAULT_REGISTRY: dict[str, ProviderCapability] = {
    provider.name: provider
    for provider in (KOKORO, PIPER, CHATTERBOX, GOOGLE_CLOUD, AZURE, ELEVENLABS, OPENAI_TTS)
}


def provider(name: str) -> ProviderCapability:
    """Look a provider up, refusing a name we do not have a licence verdict for."""
    key = (name or "").strip().lower()
    if key in FORBIDDEN_PROVIDERS:
        raise LicenceIncompatible(
            f"{key} is not usable for a commercial dub: {FORBIDDEN_PROVIDERS[key]}",
            details={"code": "TTS_LICENCE_INCOMPATIBLE", "provider": key},
        )
    found = DEFAULT_REGISTRY.get(key)
    if not found:
        raise UnsupportedVoice(
            f"unknown TTS provider {name!r}; known providers: {', '.join(sorted(DEFAULT_REGISTRY))}",
            details={"code": "TTS_PROVIDER_UNKNOWN", "known": sorted(DEFAULT_REGISTRY)},
        )
    return found


def synthesis_availability(env: dict[str, str] | None = None) -> dict[str, ProviderAvailability]:
    """Only the entries that can *speak*.

    espeak-ng appears in `availability()` because it is a real dependency, but it is a phonemiser: it turns
    text into phonemes and has no voice at all. Reporting it as an available synthesis provider would make a
    worker claim voice work it cannot do, so the readiness probe filters to the model registry here.
    """
    return {name: entry for name, entry in availability(env).items() if name in DEFAULT_REGISTRY}


def require_language(capability: ProviderCapability, language: str, model: str | None = None) -> ModelSpec:
    """The model to use for `language`, or a refusal naming what the provider does cover."""
    spec = capability.model(model)
    if language not in spec.languages:
        raise UnsupportedLanguage(
            f"{capability.name}/{spec.name} does not synthesise {language!r}; it covers "
            f"{', '.join(sorted(spec.languages))}",
            details={
                "code": "TTS_UNSUPPORTED_LANGUAGE",
                "provider": capability.name,
                "model": spec.name,
                "language": language,
                "supported": sorted(spec.languages),
            },
        )
    return spec


def _model_files(env: dict[str, str]) -> tuple[str, str]:
    return (env.get("TTS_KOKORO_MODEL", "").strip(), env.get("TTS_KOKORO_VOICES", "").strip())


def availability(env: dict[str, str] | None = None) -> dict[str, ProviderAvailability]:
    """What can run here, per provider. Never raises: a missing dependency is a value, not an exception."""
    source = _env(env)
    selected = (source.get("TTS_PROVIDER") or "").strip().lower()
    spend_cap = source.get("MONTHLY_SPEND_CAP_USD") or "0"
    try:
        cap = float(spend_cap)
    except ValueError:
        cap = 0.0

    report: dict[str, ProviderAvailability] = {}
    model_path, voices_path = _model_files(source)
    missing = tuple(
        name
        for name, value in (("TTS_KOKORO_MODEL", model_path), ("TTS_KOKORO_VOICES", voices_path))
        if not value or not os.path.exists(value)
    )
    if missing:
        kokoro = ProviderAvailability(
            "kokoro",
            configured=bool(model_path and voices_path),
            available=False,
            detail="set TTS_KOKORO_MODEL and TTS_KOKORO_VOICES to the fetched ONNX model and voice bank",
            missing=missing,
            model="kokoro-82m-v1.0-q8",
        )
    else:
        kokoro = ProviderAvailability(
            "kokoro",
            configured=True,
            available=True,
            detail="local ONNX model and voice bank present; CPU inference, no network, no key",
            model="kokoro-82m-v1.0-q8",
        )
    report["kokoro"] = kokoro

    piper_bin = (source.get("TTS_PIPER_BIN") or "").strip()
    piper_voice = (source.get("TTS_PIPER_VOICE") or "").strip()
    piper_missing = tuple(
        name
        for name, value in (("TTS_PIPER_BIN", piper_bin), ("TTS_PIPER_VOICE", piper_voice))
        if not value or not os.path.exists(value)
    )
    report["piper"] = ProviderAvailability(
        "piper",
        configured=bool(piper_bin and piper_voice),
        available=not piper_missing,
        detail=(
            "piper binary and a voice checkpoint are present"
            if not piper_missing
            else "no piper binary/voice is installed; no Piper voice is redistributed with this repository"
        ),
        missing=piper_missing,
        model="piper-vits",
    )

    chatterbox_dir = (source.get("TTS_CHATTERBOX_MODEL_DIR") or "").strip()
    report["chatterbox"] = ProviderAvailability(
        "chatterbox",
        configured=bool(chatterbox_dir),
        available=False,
        detail=(
            "weights are not reachable from this environment: the model repository is on a host this "
            "deployment cannot fetch from, so cloning is refused rather than approximated"
        ),
        missing=("TTS_CHATTERBOX_MODEL_DIR",),
        model="chatterbox-multilingual",
    )

    key = (source.get("PROVIDER_API_KEY_TTS") or "").strip()
    for name in ("google_cloud", "azure", "elevenlabs", "openai"):
        if not key:
            detail = "PROVIDER_API_KEY_TTS is not set; no audio can be requested"
            missing_hosted: tuple[str, ...] = ("PROVIDER_API_KEY_TTS",)
        elif cap <= 0:
            detail = "a hosted voice provider is configured but MONTHLY_SPEND_CAP_USD is 0 (rule R8)"
            missing_hosted = ("MONTHLY_SPEND_CAP_USD",)
        else:
            detail = "key and spend cap present; the vendor host is not reachable from this environment"
            missing_hosted = ()
        report[name] = ProviderAvailability(
            name,
            configured=bool(key and cap > 0),
            available=False,
            detail=detail,
            missing=missing_hosted,
            model=DEFAULT_REGISTRY[name].default_model,
        )

    report["espeak_ng"] = ProviderAvailability(
        "espeak_ng",
        configured=True,
        available=True,
        detail="phonemiser only (GPL-3.0): used to phonemise Hindi/Spanish, never offered as a voice",
        model=None,
    )

    # The selected provider is the one the deployment intends to use; the report says so explicitly so
    # `/ready` can fail closed on "TTS_PROVIDER is set to something that cannot run".
    for entry in report.values():
        if selected and entry.provider == selected and not entry.available:
            entry_detail = entry.detail
            report[entry.provider] = ProviderAvailability(
                entry.provider,
                entry.configured,
                False,
                f"selected via TTS_PROVIDER but unusable: {entry_detail}",
                entry.missing,
                entry.model,
            )
    return report
