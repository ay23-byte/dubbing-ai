"""The languages this product claims to support, and the facts that follow from the code.

One registry, because "supported" was previously an array of strings in a UI component and nothing
validated it. Every language here carries what the rest of the engine needs to behave correctly:

  * `script` — a target in Devanagari that comes back in Latin script is *untranslated*, not fine;
  * `rtl` — the UI must render Arabic right-to-left and the export must too;
  * `word_spacing` — Japanese does not use spaces, so "unchanged text" and token comparisons behave
    differently;
  * `speaking_rate` — how many characters fit into a second of speech, which is what the length budget
    is built on.

**Hinglish** is registered as `hi-Latn`: romanised Hindi. It is a real BCP-47 shape (language + script
subtag) and it matters for two distinct operations that must not be conflated:

  * `hi` → `hi-Latn` is *transliteration* — same words, different script. Deterministic and auditable.
  * `en` → `hi-Latn` is *translation into romanised Hindi* — semantic, so it needs a model.

`resolve()` accepts the names humans actually type ("hindi", "hinglish", "Hindi (Roman)") and returns
the canonical code, or raises with the list of what is supported.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field

from .types import UnsupportedLanguage

#: Planning constants, not measurements of a specific voice. They are recalibrated against the real TTS
#: voice in Phase 05 (`docs/PHASE_04_REPORT.md` §limitations); every one is deliberately conservative so
#: a length budget errs towards "too tight" rather than "does not fit".
PLANNING_CHARS_PER_SECOND: dict[str, float] = {
    "latin": 15.0,
    "devanagari": 12.0,
    "bengali": 12.0,
    "tamil": 11.0,
    "telugu": 11.0,
    "han": 7.5,
    "kana": 7.5,
    "hangul": 9.0,
    "arabic": 12.5,
}


@dataclass(frozen=True)
class Language:
    """One supported language."""

    code: str
    english_name: str
    native_name: str
    script: str
    rtl: bool = False
    word_spacing: bool = True
    #: Relative verbosity of the language against English, used to sanity-check a translation's length.
    expansion_vs_english: float = 1.0
    #: Aliases accepted by `resolve()`. Lower-cased, no punctuation.
    aliases: tuple[str, ...] = ()
    #: True when the language's written form is a romanisation of another language's script.
    romanised: bool = False

    @property
    def chars_per_second(self) -> float:
        return PLANNING_CHARS_PER_SECOND.get(self.script, 14.0)

    @property
    def words(self) -> str:
        """How to refer to this language in a prompt: models do better with both forms."""
        if self.english_name == self.native_name:
            return self.english_name
        return f"{self.english_name} ({self.native_name})"


LANGUAGES: tuple[Language, ...] = (
    Language("en", "English", "English", "latin", aliases=("eng", "english-us", "english-gb")),
    Language("hi", "Hindi", "हिन्दी", "devanagari", aliases=("hindi", "hin")),
    Language(
        "hi-Latn",
        "Hinglish",
        "Hinglish",
        "latin",
        romanised=True,
        expansion_vs_english=1.0,
        aliases=("hinglish", "hindi-latin", "roman-hindi", "hi_latn", "hinglis", "hindilish"),
    ),
    Language(
        "ja", "Japanese", "日本語", "han", word_spacing=False, expansion_vs_english=0.6,
        aliases=("japanese", "jpn"),
    ),
    Language(
        "es", "Spanish", "Español", "latin", expansion_vs_english=1.2,
        aliases=("spanish", "spa", "castilian"),
    ),
    Language("fr", "French", "Français", "latin", expansion_vs_english=1.2, aliases=("french", "fra", "fre")),
    Language("de", "German", "Deutsch", "latin", expansion_vs_english=1.1, aliases=("german", "deu", "ger")),
    Language("ko", "Korean", "한국어", "hangul", expansion_vs_english=0.9, aliases=("korean", "kor")),
    Language("ar", "Arabic", "العربية", "arabic", rtl=True, expansion_vs_english=1.0, aliases=("arabic", "ara")),
    Language("pt", "Portuguese", "Português", "latin", expansion_vs_english=1.2, aliases=("portuguese", "por")),
    Language("bn", "Bengali", "বাংলা", "bengali", expansion_vs_english=1.1, aliases=("bengali", "bangla", "ben")),
    Language("ta", "Tamil", "தமிழ்", "tamil", expansion_vs_english=1.15, aliases=("tamil", "tam")),
    Language("te", "Telugu", "తెలుగు", "telugu", expansion_vs_english=1.15, aliases=("telugu", "tel")),
)

BY_CODE: dict[str, Language] = {language.code: language for language in LANGUAGES}

#: Script of each language, exposed for the quality checks (a target script mismatch is a hard flag).
SCRIPT_BY_LANGUAGE: dict[str, str] = {language.code: language.script for language in LANGUAGES}


def _normalise(value: str) -> str:
    lowered = unicodedata.normalize("NFKC", value).strip().lower()
    cleaned = lowered.replace("_", "-").replace(" ", "-").replace("(", "").replace(")", "")
    return cleaned.strip("-")


_ALIASES: dict[str, str] = {}
for _language in LANGUAGES:
    _ALIASES[_normalise(_language.code)] = _language.code
    _ALIASES[_normalise(_language.english_name)] = _language.code
    # Native names resolve too: a client that says "हिन्दी" means Hindi, and refusing that would be a
    # papercut with no upside. NFKC + case folding keeps it comparable.
    _ALIASES[_normalise(_language.native_name)] = _language.code
    for _alias in _language.aliases:
        _ALIASES[_normalise(_alias)] = _language.code


class UnknownLanguage(UnsupportedLanguage):
    """Raised by `resolve()`; separate class so callers can distinguish "unknown" from "unsupported"."""

    def __init__(self, value: str) -> None:
        supported = ", ".join(sorted(BY_CODE))
        super().__init__(
            f"{value!r} is not a supported language; supported: {supported}",
            details={"code": "MT_UNSUPPORTED_LANGUAGE", "value": value, "supported": sorted(BY_CODE)},
        )


def resolve(value: str) -> Language:
    """Canonical language for a human-written code or name. Raises `UnknownLanguage` otherwise."""
    if not isinstance(value, str) or not value.strip():
        raise UnknownLanguage(str(value))
    key = _normalise(value)
    if key in _ALIASES:
        return BY_CODE[_ALIASES[key]]
    # `hi-Latn` and `hi-latn` are the same thing; `pt-BR` should resolve to `pt` (region is not modelled).
    base = key.split("-")[0]
    if base in _ALIASES and base != key:
        language = BY_CODE[_ALIASES[base]]
        # A region subtag is fine; a *script* subtag that contradicts us is not.
        if "-latn" in key and language.code != "hi-Latn":
            return resolve("hi-Latn") if base == "hi" else language
        return language
    raise UnknownLanguage(value)


def code(value: str) -> str:
    return resolve(value).code


def is_supported(value: str) -> bool:
    try:
        resolve(value)
    except UnsupportedLanguage:
        return False
    return True


def describe(value: str) -> dict[str, object]:
    language = resolve(value)
    return {
        "code": language.code,
        "english_name": language.english_name,
        "native_name": language.native_name,
        "script": language.script,
        "rtl": language.rtl,
        "word_spacing": language.word_spacing,
        "romanised": language.romanised,
        "chars_per_second": language.chars_per_second,
        "expansion_vs_english": language.expansion_vs_english,
    }


@dataclass(frozen=True)
class Tone:
    """A register the translation must adopt. Each maps to a prompt clause and a temperature hint."""

    code: str
    label: str
    instruction: str
    temperature: float
    aliases: tuple[str, ...] = field(default=())

    def as_dict(self) -> dict[str, object]:
        return {"code": self.code, "label": self.label}


TONES: tuple[Tone, ...] = (
    Tone(
        "neutral",
        "Neutral",
        "Use plain, natural spoken language with no stylistic colouring.",
        0.2,
        aliases=("default", "plain", "standard"),
    ),
    Tone(
        "formal",
        "Formal",
        "Use formal register: honorifics and polite forms where the language has them (e.g. Hindi आप, "
        "Japanese です/ます, Spanish usted, Korean -습니다), and no slang or contractions.",
        0.15,
        aliases=("polite", "professional", "business"),
    ),
    Tone(
        "casual",
        "Casual",
        "Use relaxed everyday speech as friends talk: contractions, colloquial words, informal pronouns "
        "(e.g. Hindi तुम/तू where natural, Japanese だ/じゃん, Spanish tú).",
        0.35,
        aliases=("informal", "conversational", "colloquial"),
    ),
    Tone(
        "educational",
        "Educational",
        "Use clear explanatory language for a learner: short sentences, explicit connectives, and keep "
        "technical terms precise instead of replacing them with vague words.",
        0.2,
        aliases=("teaching", "instructional", "explainer"),
    ),
    Tone(
        "documentary",
        "Documentary",
        "Use measured narration style: present tense where natural, restrained emotion, and keep proper "
        "nouns and titles exactly as given.",
        0.2,
        aliases=("narration", "narrator", "voiceover"),
    ),
)

TONES_BY_CODE: dict[str, Tone] = {tone.code: tone for tone in TONES}
_TONE_ALIASES: dict[str, str] = {}
for _tone in TONES:
    _TONE_ALIASES[_tone.code] = _tone.code
    for _alias in _tone.aliases:
        _TONE_ALIASES[_alias] = _tone.code


def resolve_tone(value: str | None) -> Tone:
    if value is None:
        return TONES_BY_CODE["neutral"]
    key = _normalise(value)
    if key in _TONE_ALIASES:
        return TONES_BY_CODE[_TONE_ALIASES[key]]
    from .types import UnsupportedTone

    raise UnsupportedTone(
        f"{value!r} is not a supported tone; supported: {', '.join(sorted(TONES_BY_CODE))}",
        details={"code": "MT_UNSUPPORTED_TONE", "value": value, "supported": sorted(TONES_BY_CODE)},
    )
