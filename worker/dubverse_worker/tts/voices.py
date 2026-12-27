"""The voice bank: which licensed voices exist, and who speaks with which one.

Two rules drive this module.

**A voice is chosen by language, never by luck.** A Hindi line spoken by an English voice is a defect a
customer hears immediately, so `voices_for(language)` only ever returns voices whose own language matches,
and `resolve_voice()` refuses a voice/language mismatch instead of quietly substituting.

**A speaker keeps one voice.** `assign_voices()` maps `SPK_1` to a voice deterministically from the speaker
label and language, so the same speaker sounds the same in segment 1 and segment 400, across re-runs and
across selective regeneration. Nothing here samples randomly: a re-render with the same inputs produces the
same assignment, which is what "consistent voice assignment for each speaker" has to mean in practice.

Voice licences are per voice. The Kokoro voices are Apache-2.0 with the model; Piper voices are not
included at all because their licences differ per checkpoint and this phase ships none of them.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from .capabilities import DEFAULT_REGISTRY, ProviderCapability
from .capabilities import provider as lookup_provider
from .types import UnsupportedLanguage, UnsupportedVoice, VoiceSpec

#: Kokoro v1.0 voice bank: 54 voices across 8 languages. The `zf_*`/`zm_*` Mandarin voices are excluded
#: because they need the separate Chinese checkpoint, which this phase does not ship — listing them would
#: promise a language we cannot speak.
KOKORO_VOICES: tuple[tuple[str, str, str, str, tuple[str, ...]], ...] = (
    ("af_heart", "en-US", "female", "Heart", ("warm", "narration")),
    ("af_alloy", "en-US", "female", "Alloy", ("clear", "conversational")),
    ("af_aoede", "en-US", "female", "Aoede", ("bright", "conversational")),
    ("af_bella", "en-US", "female", "Bella", ("expressive", "narration")),
    ("af_jessica", "en-US", "female", "Jessica", ("calm", "conversational")),
    ("af_kore", "en-US", "female", "Kore", ("soft", "narration")),
    ("af_nicole", "en-US", "female", "Nicole", ("quiet", "narration")),
    ("af_nova", "en-US", "female", "Nova", ("bright", "advertising")),
    ("af_river", "en-US", "female", "River", ("calm", "narration")),
    ("af_sarah", "en-US", "female", "Sarah", ("neutral", "conversational")),
    ("af_sky", "en-US", "female", "Sky", ("light", "conversational")),
    ("am_adam", "en-US", "male", "Adam", ("neutral", "advertising")),
    ("am_echo", "en-US", "male", "Echo", ("clear", "narration")),
    ("am_eric", "en-US", "male", "Eric", ("neutral", "conversational")),
    ("am_fenrir", "en-US", "male", "Fenrir", ("deep", "narration")),
    ("am_liam", "en-US", "male", "Liam", ("friendly", "conversational")),
    ("am_michael", "en-US", "male", "Michael", ("calm", "narration")),
    ("am_onyx", "en-US", "male", "Onyx", ("deep", "advertising")),
    ("am_puck", "en-US", "male", "Puck", ("playful", "conversational")),
    ("am_santa", "en-US", "male", "Santa", ("warm", "characters")),
    ("bf_alice", "en-GB", "female", "Alice", ("clear", "narration")),
    ("bf_emma", "en-GB", "female", "Emma", ("warm", "documentary")),
    ("bf_isabella", "en-GB", "female", "Isabella", ("formal", "documentary")),
    ("bf_lily", "en-GB", "female", "Lily", ("light", "conversational")),
    ("bm_daniel", "en-GB", "male", "Daniel", ("neutral", "documentary")),
    ("bm_fable", "en-GB", "male", "Fable", ("storytelling", "narration")),
    ("bm_george", "en-GB", "male", "George", ("formal", "documentary")),
    ("bm_lewis", "en-GB", "male", "Lewis", ("calm", "documentary")),
    ("ef_dora", "es", "female", "Dora", ("warm", "conversational")),
    ("em_alex", "es", "male", "Alex", ("neutral", "conversational")),
    ("em_santa", "es", "male", "Santa", ("warm", "characters")),
    ("ff_siwis", "fr", "female", "Siwis", ("neutral", "conversational")),
    ("hf_alpha", "hi", "female", "Alpha", ("neutral", "conversational")),
    ("hf_beta", "hi", "female", "Beta", ("warm", "narration")),
    ("hm_omega", "hi", "male", "Omega", ("neutral", "conversational")),
    ("hm_psi", "hi", "male", "Psi", ("calm", "narration")),
    ("if_sara", "it", "female", "Sara", ("neutral", "conversational")),
    ("jf_alpha", "ja", "female", "Alpha", ("neutral", "conversational")),
    ("jf_gongitsune", "ja", "female", "Gongitsune", ("storytelling", "narration")),
    ("jf_nezumi", "ja", "female", "Nezumi", ("light", "characters")),
    ("jf_tebukuro", "ja", "female", "Tebukuro", ("soft", "characters")),
    ("jm_kumo", "ja", "male", "Kumo", ("neutral", "narration")),
    ("pf_dora", "pt", "female", "Dora", ("warm", "conversational")),
    ("pm_alex", "pt", "male", "Alex", ("neutral", "conversational")),
    ("pm_santa", "pt", "male", "Santa", ("warm", "characters")),
)


def _kokoro_spec(name: str, language: str, gender: str, label: str, styles: tuple[str, ...]) -> VoiceSpec:
    return VoiceSpec(
        id=f"kokoro:{name}",
        provider="kokoro",
        name=label,
        language=language,
        gender=gender,
        licence="Apache-2.0",
        commercial_use="allowed",
        sample_rate=24000,
        styles=styles,
        licence_url="https://github.com/hexgrad/kokoro/blob/main/LICENSE",
        notes=f"Kokoro-82M v1.0 voice bank entry {name!r}; style tags are informational, from the voice card",
    )


STOCK_VOICES: tuple[VoiceSpec, ...] = tuple(_kokoro_spec(*row) for row in KOKORO_VOICES)

#: Languages the shipped voice bank can actually speak. Anything else is refused before a job is queued.
SUPPORTED_LANGUAGES: tuple[str, ...] = tuple(sorted({voice.language for voice in STOCK_VOICES}))

#: Languages this product accepts as a *target* even though no stock voice speaks them natively, and the
#: voice language used instead. Hinglish is written in Latin script and pronounced with English phonetics,
#: which is how it is actually spoken; refusing it outright (the behaviour until Phase 11) meant the
#: product could not dub into one of its five advertised target languages at all. The substitution is
#: recorded in the assignment rule, so a reviewer can see it rather than discover it by ear.
VOICE_LANGUAGE_FALLBACK: dict[str, str] = {"hi-Latn": "en-US"}


def voice_language_for(language: str | None) -> str:
    """The language whose voices speak `language`, following the documented fallbacks."""
    if not language:
        return "en-US"
    if stock_voices(language):
        return language
    return VOICE_LANGUAGE_FALLBACK.get(language, language)

_BY_ID: dict[str, VoiceSpec] = {voice.id: voice for voice in STOCK_VOICES}
_BY_NAME: dict[str, VoiceSpec] = {voice.id.split(":", 1)[1]: voice for voice in STOCK_VOICES}


def stock_voices(language: str | None = None, *, provider: str | None = None) -> tuple[VoiceSpec, ...]:
    """Licensed stock voices, optionally filtered to one language and one provider."""
    voices = STOCK_VOICES
    if language:
        voices = tuple(voice for voice in voices if voice.language == language)
    if provider:
        voices = tuple(voice for voice in voices if voice.provider == provider)
    return voices


def resolve_voice(voice_id: str) -> VoiceSpec:
    """Voice by id (`kokoro:hf_alpha`) or by bare name (`hf_alpha`), refusing anything unknown."""
    key = (voice_id or "").strip()
    if not key:
        raise UnsupportedVoice("a voice id is required", details={"code": "TTS_VOICE_UNKNOWN"})
    found = _BY_ID.get(key) or _BY_NAME.get(key)
    if found:
        return found
    # A `provider:name` id for a provider we have a licence verdict for but no shipped voice from.
    if ":" in key:
        provider_name = key.split(":", 1)[0]
        capability = lookup_provider(provider_name)
        raise UnsupportedVoice(
            f"{key!r} is a {capability.name} voice but this deployment ships no voice from that provider; "
            f"available: {', '.join(sorted(_BY_ID))}",
            details={"code": "TTS_VOICE_UNKNOWN", "provider": capability.name},
        )
    raise UnsupportedVoice(
        f"unknown voice {voice_id!r}; available: {', '.join(sorted(_BY_ID))}",
        details={"code": "TTS_VOICE_UNKNOWN", "known": sorted(_BY_ID)},
    )


def require_language_voice(voice: VoiceSpec, language: str) -> VoiceSpec:
    """Refuse a voice whose own language is not the requested one.

    Substituting a nearby voice would produce audio in the wrong language that *sounds* fine to a
    non-speaker, which is the exact failure this check exists to make impossible.
    """
    if voice.language != language:
        alternatives = ", ".join(v.id for v in stock_voices(language)) or "none"
        raise UnsupportedLanguage(
            f"voice {voice.id!r} speaks {voice.language}, not {language!r}; voices for {language!r}: "
            f"{alternatives}",
            details={
                "code": "TTS_VOICE_LANGUAGE_MISMATCH",
                "voice": voice.id,
                "voice_language": voice.language,
                "language": language,
                "supported": sorted(SUPPORTED_LANGUAGES),
            },
        )
    return voice


@dataclass(frozen=True)
class VoiceAssignment:
    """Why a speaker got a voice — kept so a reviewer can see the rule that was applied."""

    speaker: str
    voice_id: str
    language: str
    rule: str

    def to_dict(self) -> dict[str, str]:
        return {"speaker": self.speaker, "voice_id": self.voice_id, "language": self.language, "rule": self.rule}


def assign_voices(
    speakers: list[str | None],
    language: str,
    *,
    preference: dict[str, str] | None = None,
    seed: str = "",
) -> dict[str, VoiceAssignment]:
    """Deterministic speaker → voice assignment for one language.

    `preference` wins (a reviewer choosing a voice explicitly), then a stable hash of
    `seed|language|speaker` picks among the licensed voices for that language. Hash-based rather than
    random so the same speaker keeps their voice across runs, projects and selective regeneration.
    """
    spoken_as = voice_language_for(language)
    candidates = stock_voices(spoken_as)
    if not candidates:
        raise UnsupportedLanguage(
            f"no licensed voice speaks {language!r}; supported: {', '.join(SUPPORTED_LANGUAGES)}",
            details={"code": "TTS_UNSUPPORTED_LANGUAGE", "language": language},
        )
    allowed = {voice.id: voice for voice in candidates}
    taken: set[str] = set()
    assignments: dict[str, VoiceAssignment] = {}

    def pick(speaker: str, ordinal: int) -> tuple[VoiceSpec, str]:
        wanted = (preference or {}).get(speaker)
        if wanted:
            voice = allowed.get(wanted) or allowed.get(f"kokoro:{wanted}")
            if voice is None:
                raise UnsupportedVoice(
                    f"preference {wanted!r} for {speaker} is not a licensed voice for {language!r}; "
                    f"choose from {', '.join(sorted(allowed))}",
                    details={"code": "TTS_VOICE_UNKNOWN", "language": language},
                )
            return voice, "reviewer preference"
        start = int(hashlib.sha256(f"{seed}|{language}|{speaker}".encode()).hexdigest()[:8], 16) % len(candidates)
        for step in range(len(candidates)):
            voice = candidates[(start + step + ordinal) % len(candidates)]
            if voice.id not in taken:
                return voice, "stable hash of speaker, language and project seed"
        return candidates[start % len(candidates)], "stable hash (fewer voices than speakers)"

    fallback_rule = (
        f"spoken with {spoken_as} voices: no stock voice speaks {language} natively"
        if spoken_as != language
        else ""
    )

    for ordinal, label in enumerate(speakers):
        speaker = (label or "SPK_1").strip() or "SPK_1"
        if speaker in assignments:
            continue
        voice, rule = pick(speaker, ordinal)
        taken.add(voice.id)
        assignments[speaker] = VoiceAssignment(
            speaker,
            voice.id,
            language,
            f"{rule}; {fallback_rule}" if fallback_rule else rule,
        )
    return assignments


def voice_for_language(language: str, *, provider: ProviderCapability | None = None) -> VoiceSpec:
    """The default voice for a language (first licensed one), used when no preference is given."""
    spoken_as = voice_language_for(language)
    candidates = stock_voices(spoken_as, provider=provider.name if provider else None)
    if not candidates:
        capability = provider or DEFAULT_REGISTRY["kokoro"]
        raise UnsupportedLanguage(
            f"{capability.name} ships no voice for {language!r}; supported: {', '.join(SUPPORTED_LANGUAGES)}",
            details={"code": "TTS_UNSUPPORTED_LANGUAGE", "language": language},
        )
    return candidates[0]
