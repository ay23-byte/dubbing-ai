"""Script and language identification, used to *disprove* claims rather than to make them.

The translation engine needs one thing from language identification: given the text a provider
returned, is it in the language we asked for? Two questions follow, and they need different machinery:

  * **Is it in the right script?** Exact. A Hindi target that came back in Latin script is not Hindi, no
    matter what the provider says. This is answered by Unicode ranges and is reliable on a single word.
  * **Which Latin-script language is it?** Heuristic. English, Spanish, French, German, Portuguese and
    romanised Hindi share an alphabet, so short segments are genuinely ambiguous. This function-word
    profile answers "which", or `und` when it cannot tell.

The distinction is applied honestly downstream: a *script* mismatch is a hard flag (the text is not
what was asked for), while an unresolved Latin-script guess is a soft "needs review" flag. Nothing here
is ever used to *approve* a translation — only to raise doubt about one (rule R1).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

#: Unicode ranges per script. `kana` and `han` are kept apart because kana is what distinguishes
#: Japanese from Chinese in real text.
SCRIPT_RANGES: dict[str, tuple[tuple[int, int], ...]] = {
    "devanagari": ((0x0900, 0x097F), (0xA8E0, 0xA8FF)),
    "bengali": ((0x0980, 0x09FF),),
    "tamil": ((0x0B80, 0x0BFF),),
    "telugu": ((0x0C00, 0x0C7F),),
    "arabic": ((0x0600, 0x06FF), (0x0750, 0x077F), (0xFB50, 0xFDFF), (0xFE70, 0xFEFF)),
    "hangul": ((0x1100, 0x11FF), (0x3130, 0x318F), (0xAC00, 0xD7AF)),
    "kana": ((0x3040, 0x309F), (0x30A0, 0x30FF)),
    "han": ((0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xF900, 0xFAFF)),
    "latin": ((0x0041, 0x005A), (0x0061, 0x007A), (0x00C0, 0x024F), (0x1E00, 0x1EFF)),
}

#: Script a language is expected to be written in. `hi-Latn` is deliberately Latin.
EXPECTED_SCRIPT: dict[str, str] = {
    "en": "latin",
    "hi": "devanagari",
    "hi-Latn": "latin",
    "ja": "han",
    "es": "latin",
    "fr": "latin",
    "de": "latin",
    "ko": "hangul",
    "ar": "arabic",
    "pt": "latin",
    "bn": "bengali",
    "ta": "tamil",
    "te": "telugu",
}

#: Score-1 words per Latin-script language. Chosen to be frequent in speech and rare across languages;
#: deliberately short lists, because a long list starts encoding "what a sentence looks like" instead of
#: discriminating languages.
FUNCTION_WORDS: dict[str, frozenset[str]] = {
    "en": frozenset(
        "the and is are was were to of in that it you we they this for with on not have has had "
        "will would can could from but what when where who how why there here just about".split()
    ),
    "es": frozenset(
        "el la los las un una unos unas que de del en y es son era por con para no se le les "
        "como pero muy esto esta este esto hay también porque cuando donde".split()
    ),
    "fr": frozenset(
        "le la les des du un une et est sont que qui dans pour avec pas sur au aux ce cette ces "
        "nous vous il elle ils elles mais plus très comme aussi quand où".split()
    ),
    "de": frozenset(
        "der die das den dem des und ist sind nicht ein eine einen einem einer mit für auf zu zum "
        "zur sich wir sie ich du es auch aber von im in wenn dass wie noch".split()
    ),
    "pt": frozenset(
        "o a os as um uma uns umas de do da dos das que e é são em no na por para com não se "
        "mais como mas muito isso você eu ele ela nós eles quando onde".split()
    ),
    # Romanised Hindi. These are the words that survive romanisation unchanged and that English does
    # not use; they are what makes Hinglish detectable at all.
    "hi-Latn": frozenset(
        "hai hain nahi nahin kya kaise kyon kyun aap hum tum mera meri mere tera teri yaar bhai "
        "kar karo karna karnaa kiya raha rahi rahe theek thik acha achha bahut kuch log abhi kal bhi toh "
        "phir yeh ye woh vo kaisa kitna matlab samajh batao chalo "
        # Case markers and the auxiliary/verb forms Hinglish actually writes in Latin script. Without these a
        # romanised Hindi clause looks like "words we do not know" and gets treated as a name.
        "ka ki ke ko se mein hoga hogi honge gaya gayi diya liya aayega aayegi jayega jayegi "
        "karne karte karta dijiye bataiye suniye dekhiye chahiye sakta sakti sakte wala wali wale".split()
    ),
}

#: Script of a language determines which of the two checks applies.
LATIN_LANGUAGES = frozenset(code for code, script in EXPECTED_SCRIPT.items() if script == "latin")

_TOKEN = re.compile(r"[A-Za-zÀ-ÿ']+")
_STRIP = re.compile(r"[^\w\s]", re.UNICODE)


@dataclass(frozen=True)
class ScriptProfile:
    """Fraction of letters in each script, plus the dominant one."""

    counts: dict[str, int]
    total: int
    dominant: str
    dominant_ratio: float

    def as_dict(self) -> dict[str, object]:
        return {
            "dominant": self.dominant,
            "dominant_ratio": round(self.dominant_ratio, 3),
            "scripts": {script: count for script, count in self.counts.items() if count},
        }


def script_profile(text: str) -> ScriptProfile:
    counts: dict[str, int] = {}
    total = 0
    for character in text:
        if not character.isalpha():
            continue
        point = ord(character)
        for script, ranges in SCRIPT_RANGES.items():
            if any(start <= point <= end for start, end in ranges):
                counts[script] = counts.get(script, 0) + 1
                total += 1
                break
    if total == 0:
        return ScriptProfile(counts={}, total=0, dominant="und", dominant_ratio=0.0)
    dominant = max(counts, key=lambda script: counts[script])
    return ScriptProfile(
        counts=counts,
        total=total,
        dominant=dominant,
        dominant_ratio=counts[dominant] / total,
    )


@dataclass(frozen=True)
class LanguageGuess:
    """`code` is a canonical language code or `und` when the evidence does not decide."""

    code: str
    confidence: float
    method: str
    evidence: str = ""

    def as_dict(self) -> dict[str, object]:
        return {
            "code": self.code,
            "confidence": round(self.confidence, 3),
            "method": self.method,
            "evidence": self.evidence,
        }


#: A script maps to the language we support that is written in it, when that mapping is unambiguous.
SCRIPT_TO_LANGUAGE: dict[str, str] = {
    "devanagari": "hi",
    "bengali": "bn",
    "tamil": "ta",
    "telugu": "te",
    "hangul": "ko",
    "arabic": "ar",
}


def detect(text: str) -> LanguageGuess:
    """Best-effort identification. Script evidence wins; Latin script needs word evidence."""
    profile = script_profile(text)
    if profile.total == 0:
        return LanguageGuess("und", 0.0, "empty", "no letters in the text")

    # Japanese: kana anywhere is decisive — Chinese text has none.
    if profile.counts.get("kana", 0) > 0:
        ratio = profile.counts["kana"] / profile.total
        return LanguageGuess("ja", min(1.0, 0.6 + ratio), "script", "kana present")
    if profile.dominant == "han":
        # Han without kana: Japanese or Chinese. We do not support Chinese, but claiming Japanese here
        # would be a guess, so this is reported as undecided rather than as evidence.
        return LanguageGuess("und", 0.4, "script", "Han characters without kana")

    mapped = SCRIPT_TO_LANGUAGE.get(profile.dominant)
    if mapped and profile.dominant != "latin":
        confidence = min(1.0, 0.7 + 0.3 * profile.dominant_ratio)
        return LanguageGuess(mapped, confidence, "script", f"{profile.dominant} script")

    if profile.dominant == "latin":
        return _detect_latin(text, profile)
    return LanguageGuess("und", 0.2, "script", f"unsupported script {profile.dominant}")


def _detect_latin(text: str, profile: ScriptProfile) -> LanguageGuess:
    tokens = [match.group(0).lower() for match in _TOKEN.finditer(text)]
    if not tokens:
        return LanguageGuess("und", 0.0, "latin-words", "no Latin words")
    scores: dict[str, int] = {}
    for language, wordlist in FUNCTION_WORDS.items():
        hits = sum(1 for token in tokens if token in wordlist)
        if hits:
            scores[language] = hits
    if not scores:
        return LanguageGuess("und", 0.25, "latin-words", "no function-word evidence")
    best = max(scores, key=lambda language: scores[language])
    best_hits = scores[best]
    runner_up = max((hits for language, hits in scores.items() if language != best), default=0)
    share = best_hits / len(tokens)
    # Two independent signals are required: at least 2 hits, and a clear lead, and a real share of the
    # sentence. Otherwise "is it" alone would be enough to call something English.
    decisive = best_hits >= 2 and best_hits > runner_up and (share >= 0.15 or best_hits >= 3)
    confidence = min(1.0, 0.35 + 0.5 * share) if decisive else 0.3
    method = "function-words" + ("" if decisive else "-ambiguous")
    return LanguageGuess(best if decisive else "und", confidence, method, f"{best}:{best_hits}/{len(tokens)}")


def matches_language(text: str, expected: str, *, minimum_confidence: float = 0.5) -> tuple[bool, LanguageGuess]:
    """Whether `text` plausibly is `expected`.

    A *script* mismatch against a non-Latin target is decisive and returns `False` with high confidence
    (`hi` in Latin script — the classic "provider returned the source text" failure). For Latin-script
    targets the answer is only as good as the function-word evidence, so an undecided guess is reported
    as `und` and the caller must treat it as uncertain, not as a pass.
    """
    guess = detect(text)
    if guess.code == expected:
        return True, guess
    expected_script = EXPECTED_SCRIPT.get(expected)
    profile = script_profile(text)
    if expected_script and expected_script != "latin" and profile.dominant not in {expected_script, "kana"}:
        # Written in the wrong script: not the requested language, full stop.
        return False, LanguageGuess(
            guess.code,
            0.95,
            "script-mismatch",
            f"expected {expected_script}, found {profile.dominant}",
        )
    if guess.code == "und":
        return True, guess  # cannot tell — the caller flags rather than rejects
    if guess.confidence < minimum_confidence:
        return True, guess  # weak contrary evidence is not proof
    return False, guess


def normalise(text: str) -> str:
    """NFC + collapsed whitespace: providers differ on composition, we do not want that as a "change"."""
    return " ".join(unicodedata.normalize("NFC", text).split())


def strip_punctuation(text: str) -> str:
    return _STRIP.sub("", text)
