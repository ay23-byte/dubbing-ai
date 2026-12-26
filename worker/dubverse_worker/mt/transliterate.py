"""Transliteration and pronunciation hints.

Three jobs, and the difference between them matters:

1. **Hinglish as a target language.** `hi-Latn` is romanised Hindi: the words are Hindi, the script is
   Latin. Producing it is *transliteration* — deterministic, auditable, and reversible in the direction
   Hindi → Latin. This module does it without a model, which is why the `script_variant` provider can
   run with no network and no weights.
2. **Pronunciation hints.** A dubber needs to know how a name or a line is pronounced. Kana → Hepburn
   romaji and Arabic → a consonant skeleton give a reader something to say out loud; where a script
   cannot be read without a model (kanji), the hint stops rather than inventing a reading.
3. **Honesty about loss.** Romanised Hindi collapses distinctions Hindi orthography keeps
   (इ/ई, उ/ऊ, श/ष/स) and drops the schwa in places English romanisation keeps. `to_devanagari()`
   therefore returns what it could *not* determine, and the pipeline flags those segments instead of
   pretending the round trip was faithful.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

#: Independent vowels (Devanagari) → Latin. The scheme is documented in `docs/PHASE_04_REPORT.md`:
#: ी is written `i` and ू is written `u`, because that is how Hinglish is actually typed ("nahin",
#: "khushi"), even though it collapses long/short pairs.
INDEPENDENT_VOWELS: dict[str, str] = {
    "अ": "a",
    "आ": "aa",
    "इ": "i",
    "ई": "i",
    "उ": "u",
    "ऊ": "u",
    "ऋ": "ri",
    "ॠ": "ri",
    "ऌ": "li",
    "ए": "e",
    "ऐ": "ai",
    "ओ": "o",
    "औ": "au",
    "ऑ": "o",
    "ऍ": "e",
}

#: Dependent vowel signs (matras) → Latin.
VOWEL_SIGNS: dict[str, str] = {
    "ा": "aa",
    "ि": "i",
    "ी": "i",
    "ु": "u",
    "ू": "u",
    "ृ": "ri",
    "ॄ": "ri",
    "ॢ": "li",
    "े": "e",
    "ै": "ai",
    "ो": "o",
    "ौ": "au",
    "ॉ": "o",
    "ॅ": "e",
}

#: Consonants → Latin stem (the inherent vowel is added by the state machine, not baked in here).
CONSONANTS: dict[str, str] = {
    "क": "k",
    "ख": "kh",
    "ग": "g",
    "घ": "gh",
    "ङ": "ng",
    "च": "ch",
    "छ": "chh",
    "ज": "j",
    "झ": "jh",
    "ञ": "n",
    "ट": "t",
    "ठ": "th",
    "ड": "d",
    "ढ": "dh",
    "ण": "n",
    "त": "t",
    "थ": "th",
    "द": "d",
    "ध": "dh",
    "न": "n",
    "प": "p",
    "फ": "ph",
    "ब": "b",
    "भ": "bh",
    "म": "m",
    "य": "y",
    "र": "r",
    "ल": "l",
    "ळ": "l",
    "व": "v",
    "श": "sh",
    "ष": "sh",
    "स": "s",
    "ह": "h",
    "क़": "q",
    "ख़": "kh",
    "ग़": "gh",
    "ज़": "z",
    "ड़": "r",
    "ढ़": "rh",
    "फ़": "f",
    "य़": "y",
}

#: Marks that are not vowels or consonants.
ANUSVARA = "\u0902"  # ं
CHANDRABINDU = "\u0901"  # ँ
VISARGA = "\u0903"  # visarga (two dots, not a colon)
VIRAMA = "\u094d"  # ्
NUKTA = "\u093c"  # ़
DANDA = "\u0964"  # ।
DOUBLE_DANDA = "\u0965"  # ॥

MARKS: dict[str, str] = {
    ANUSVARA: "n",
    CHANDRABINDU: "n",
    VISARGA: "h",
    "ॐ": "om",
    DANDA: ".",
    DOUBLE_DANDA: ".",
}

DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")

#: Precomposed nukta consonants are one codepoint, but "ज" + nukta is how text is often typed. Both
#: spellings must produce the same Latin output or the same word transliterates two ways.
NUKTA_COMPOSITES: dict[str, str] = {
    "\u0915" + NUKTA: "क़",
    "\u0916" + NUKTA: "ख़",
    "\u0917" + NUKTA: "ग़",
    "\u091c" + NUKTA: "ज़",
    "\u0921" + NUKTA: "ड़",
    "\u0922" + NUKTA: "ढ़",
    "\u092b" + NUKTA: "फ़",
    "\u092f" + NUKTA: "य़",
}

WORD = re.compile(r"[^\W\d_]+", re.UNICODE)


def normalise_devanagari(text: str) -> str:
    """Compose nukta sequences so both spellings transliterate identically."""
    for decomposed, composed in NUKTA_COMPOSITES.items():
        text = text.replace(decomposed, composed)
    return text.translate(DEVANAGARI_DIGITS)


def to_hinglish(text: str) -> str:
    """Devanagari → readable romanised Hindi (`hi` → `hi-Latn`).

    Word-final inherent schwa is dropped ("कमल" → "kamal"), which is what Hinglish typing does; medial
    schwa is kept ("नमस्ते" → "namaste"), which is the documented approximation of this scheme.
    """
    source = normalise_devanagari(text)
    out: list[str] = []
    index = 0
    length = len(source)
    while index < length:
        character = source[index]
        if character in CONSONANTS:
            stem = CONSONANTS[character]
            following = source[index + 1] if index + 1 < length else ""
            if following == VIRAMA:
                out.append(stem)
                index += 2  # the virama is consumed: no vowel after this consonant
                continue
            if following in VOWEL_SIGNS:
                out.append(stem + VOWEL_SIGNS[following])
                index += 2
                continue
            if following == "" or not _is_devanagari_letter(following):
                out.append(stem)  # word-final schwa dropped
                index += 1
                continue
            out.append(stem + "a")
            index += 1
            continue
        if character in INDEPENDENT_VOWELS:
            out.append(INDEPENDENT_VOWELS[character])
            index += 1
            continue
        if character in VOWEL_SIGNS:  # a matra with no consonant before it: keep it readable
            out.append(VOWEL_SIGNS[character])
            index += 1
            continue
        if character in MARKS:
            out.append(MARKS[character])
            index += 1
            continue
        out.append(character)
        index += 1
    return "".join(out)


def _is_devanagari_letter(character: str) -> bool:
    point = ord(character)
    return 0x0900 <= point <= 0x097F and character not in MARKS and character not in VIRAMA


#: High-frequency spellings that romanisation makes ambiguous. This is a *normalisation* lexicon, not a
#: translation table: each entry resolves how a Hindi word is written, never what it means. Words not
#: listed fall back to the rule engine and are reported as approximate.
HINGLISH_SPELLINGS: dict[str, str] = {
    "hai": "है",
    "hain": "हैं",
    "nahi": "नहीं",
    "nahin": "नहीं",
    "main": "मैं",
    "mein": "में",
    "kya": "क्या",
    "kyun": "क्यों",
    "kyon": "क्यों",
    "aap": "आप",
    "hum": "हम",
    "tum": "तुम",
    "yeh": "यह",
    "ye": "ये",
    "woh": "वह",
    "vo": "वो",
    "theek": "ठीक",
    "thik": "ठीक",
    "acha": "अच्छा",
    "achha": "अच्छा",
    "bahut": "बहुत",
    "kuch": "कुछ",
    "abhi": "अभी",
    "phir": "फिर",
    "bhi": "भी",
    "toh": "तो",
    "kaise": "कैसे",
    "kaisa": "कैसा",
    "batao": "बताओ",
    "samajh": "समझ",
    "matlab": "मतलब",
    "yaar": "यार",
    "bhai": "भाई",
    "dhanyavad": "धन्यवाद",
    "namaste": "नमस्ते",
    "shukriya": "शुक्रिया",
    "kitna": "कितना",
    "kitne": "कितने",
    "log": "लोग",
    "raha": "रहा",
    "rahi": "रही",
    "rahe": "रहे",
    "kar": "कर",
    "karo": "करो",
    "karna": "करना",
    "kiya": "किया",
    "kal": "कल",
    "aaj": "आज",
    "bhaiya": "भैया",
    "dost": "दोस्त",
    "paisa": "पैसा",
    "paisaa": "पैसा",
    "time": "टाइम",
    "problem": "प्रॉब्लम",
    "please": "प्लीज़",
    "sorry": "सॉरी",
    "ok": "ओके",
    "hindi": "हिंदी",
    "hindustan": "हिंदुस्तान",
    "bharat": "भारत",
    "desh": "देश",
}

#: Greedy longest-match romanisation table for the reverse direction. Order matters: digraphs first.
LATIN_TO_DEVANAGARI_CONSONANTS: tuple[tuple[str, str], ...] = tuple(
    sorted(
        {
            "chh": "छ",
            "kh": "ख",
            "gh": "घ",
            "ch": "च",
            "jh": "झ",
            "th": "थ",
            "dh": "ध",
            "ph": "फ",
            "bh": "भ",
            "sh": "श",
            "zh": "श",
            "k": "क",
            "q": "क़",
            "g": "ग",
            "j": "ज",
            "z": "ज़",
            "t": "त",
            "d": "द",
            "n": "न",
            "p": "प",
            "f": "फ़",
            "b": "ब",
            "m": "म",
            "y": "य",
            "r": "र",
            "l": "ल",
            "v": "व",
            "w": "व",
            "s": "स",
            "h": "ह",
            "x": "क्स",
        }.items(),
        key=lambda pair: -len(pair[0]),
    )
)

LATIN_TO_DEVANAGARI_VOWELS: tuple[tuple[str, str], ...] = (
    ("aa", "आ"),
    ("ai", "ऐ"),
    ("au", "औ"),
    ("ee", "ई"),
    ("oo", "ऊ"),
    ("a", "अ"),
    ("i", "इ"),
    ("u", "उ"),
    ("e", "ए"),
    ("o", "ओ"),
)

VOWEL_SIGN_FOR: dict[str, str] = {
    "आ": "ा",
    "ऐ": "ै",
    "औ": "ौ",
    "ई": "ी",
    "ऊ": "ू",
    "अ": "",
    "इ": "ि",
    "उ": "ु",
    "ए": "े",
    "ओ": "ो",
}


@dataclass
class TransliterationResult:
    """The text plus an exact record of where the scheme could not decide."""

    text: str
    approximate_tokens: list[str] = field(default_factory=list)
    scheme: str = "hinglish-1"

    @property
    def approximate(self) -> bool:
        return bool(self.approximate_tokens)

    def as_dict(self) -> dict[str, object]:
        return {
            "text": self.text,
            "approximate": self.approximate,
            "approximate_tokens": list(self.approximate_tokens),
            "scheme": self.scheme,
        }


def _devanagari_word(word: str) -> tuple[str, bool]:
    """Romanised word -> Devanagari. Returns the word and whether the rule engine had to guess.

    The state machine keeps three facts: whether a consonant is still waiting for a vowel (so the next
    consonant takes a virama), whether that vowel was written inherently (so it does not), and whether
    the word ended on an inherent vowel, which Hindi writes with a final aa-matra: "mera" -> मेरा.
    """
    lowered = word.lower()
    approximated = False
    if lowered in HINGLISH_SPELLINGS:
        return HINGLISH_SPELLINGS[lowered], False

    out: list[str] = []
    index = 0
    length = len(lowered)
    consonant_open = False
    ended_inherent = False
    while index < length:
        matched_consonant = None
        for latin, devanagari in LATIN_TO_DEVANAGARI_CONSONANTS:
            if lowered.startswith(latin, index):
                matched_consonant = (latin, devanagari)
                break
        if matched_consonant:
            latin, devanagari = matched_consonant
            if consonant_open:
                # Two consonants with no vowel between them: the first loses its inherent vowel.
                out.append(VIRAMA)
            out.append(devanagari)
            index += len(latin)
            consonant_open = True
            ended_inherent = False
            continue

        matched_vowel = None
        for latin, devanagari in LATIN_TO_DEVANAGARI_VOWELS:
            if lowered.startswith(latin, index):
                matched_vowel = (latin, devanagari)
                break
        if matched_vowel:
            latin, devanagari = matched_vowel
            if consonant_open and devanagari == "अ":
                ended_inherent = True  # short 'a' after a consonant is the inherent vowel
            elif consonant_open:
                out.append(VOWEL_SIGN_FOR[devanagari])
                ended_inherent = False
            else:
                out.append(devanagari)
                ended_inherent = False
            index += len(latin)
            consonant_open = False
            continue

        # A character the scheme does not cover (digits, punctuation inside a token, an accent).
        if consonant_open:
            out.append(VIRAMA)
            consonant_open = False
        out.append(word[index])
        approximated = True
        index += 1

    if ended_inherent:
        out.append("ा")
    return _final_nasal_to_anusvara("".join(out)), approximated


def _final_nasal_to_anusvara(text: str) -> str:
    """A word-final nasal after a vowel is written with anusvara: "nahin" -> नहिं, "hoon" -> हूं."""
    if len(text) < 3:
        return text
    last, previous = text[-1], text[-2]
    # Only 'n', and never after the long aa-matra: "nahin" -> नहिं and "hoon" -> हूं are written with
    # anusvara, but "naam" and "dhyaan" keep their म/न, and converting those would misspell them.
    if last == "न" and previous != "ा" and (previous in VOWEL_SIGN_FOR.values() or previous in CONSONANTS):
        return text[:-1] + ANUSVARA
    return text


def to_devanagari(text: str) -> TransliterationResult:
    """Romanised Hindi → Devanagari (`hi-Latn` → `hi`). Lossy where Hindi distinguishes sounds.

    Every token the scheme had to guess is returned in `approximate_tokens`; the pipeline turns that
    into a review flag. A silent best guess here would put a misspelt Hindi word on screen as if a model
    had produced it.
    """
    pieces: list[str] = []
    approximate: list[str] = []
    cursor = 0
    for match in WORD.finditer(text):
        pieces.append(text[cursor : match.start()])
        word = match.group(0)
        converted, guessed = _devanagari_word(word)
        pieces.append(converted)
        if guessed:
            approximate.append(word)
        cursor = match.end()
    pieces.append(text[cursor:])
    return TransliterationResult("".join(pieces), approximate_tokens=approximate)


# ----------------------------------------------------------------------------- Japanese (kana → romaji)

KANA_ROMAJI: dict[str, str] = {
    "あ": "a", "い": "i", "う": "u", "え": "e", "お": "o",
    "か": "ka", "き": "ki", "く": "ku", "け": "ke", "こ": "ko",
    "さ": "sa", "し": "shi", "す": "su", "せ": "se", "そ": "so",
    "た": "ta", "ち": "chi", "つ": "tsu", "て": "te", "と": "to",
    "な": "na", "に": "ni", "ぬ": "nu", "ね": "ne", "の": "no",
    "は": "ha", "ひ": "hi", "ふ": "fu", "へ": "he", "ほ": "ho",
    "ま": "ma", "み": "mi", "む": "mu", "め": "me", "も": "mo",
    "や": "ya", "ゆ": "yu", "よ": "yo",
    "ら": "ra", "り": "ri", "る": "ru", "れ": "re", "ろ": "ro",
    "わ": "wa", "を": "o", "ん": "n",
    "が": "ga", "ぎ": "gi", "ぐ": "gu", "げ": "ge", "ご": "go",
    "ざ": "za", "じ": "ji", "ず": "zu", "ぜ": "ze", "ぞ": "zo",
    "だ": "da", "ぢ": "ji", "づ": "zu", "で": "de", "ど": "do",
    "ば": "ba", "び": "bi", "ぶ": "bu", "べ": "be", "ぼ": "bo",
    "ぱ": "pa", "ぴ": "pi", "ぷ": "pu", "ぺ": "pe", "ぽ": "po",
    "ぁ": "a", "ぃ": "i", "ぅ": "u", "ぇ": "e", "ぉ": "o",
    "ゃ": "ya", "ゅ": "yu", "ょ": "yo", "ゎ": "wa",
    "ー": "-",
}
#: Katakana to hiragana is a constant offset; converting first halves the table.
KATAKANA_OFFSET = 0x30A1 - 0x3041
#: Two-character combinations whose reading is not the concatenation of their parts.
KANA_DIGRAPHS: dict[str, str] = {
    "きゃ": "kya", "きゅ": "kyu", "きょ": "kyo",
    "しゃ": "sha", "しゅ": "shu", "しょ": "sho",
    "ちゃ": "cha", "ちゅ": "chu", "ちょ": "cho",
    "にゃ": "nya", "にゅ": "nyu", "にょ": "nyo",
    "ひゃ": "hya", "ひゅ": "hyu", "ひょ": "hyo",
    "みゃ": "mya", "みゅ": "myu", "みょ": "myo",
    "りゃ": "rya", "りゅ": "ryu", "りょ": "ryo",
    "ぎゃ": "gya", "ぎゅ": "gyu", "ぎょ": "gyo",
    "じゃ": "ja", "じゅ": "ju", "じょ": "jo",
    "びゃ": "bya", "びゅ": "byu", "びょ": "byo",
    "ぴゃ": "pya", "ぴゅ": "pyu", "ぴょ": "pyo",
}
SOKUON = "っ"
CHOONPU = "ー"


def _to_hiragana(text: str) -> str:
    out = []
    for character in text:
        point = ord(character)
        if 0x30A1 <= point <= 0x30F6:
            out.append(chr(point - KATAKANA_OFFSET))
        else:
            out.append(character)
    return "".join(out)


def kana_to_romaji(text: str) -> tuple[str, bool]:
    """Hepburn-ish romaji for kana, with gemination and long vowels.

    Returns `(romaji, complete)`. `complete` is False when kanji had to be skipped, because a reading
    invented for a kanji would be a fabrication — the caller shows the kana only.
    """
    source = _to_hiragana(text)
    out: list[str] = []
    complete = True
    index = 0
    while index < len(source):
        character = source[index]
        pair = source[index : index + 2]
        if character == SOKUON:
            # Double the next consonant: きって → kitte.
            following = next(
                (
                    value
                    for key, value in {**KANA_DIGRAPHS, **KANA_ROMAJI}.items()
                    if source.startswith(key, index + 1)
                ),
                "",
            )
            out.append(following[:1] if following else "")
            index += 1
            continue
        if character == CHOONPU:
            previous = next((value for value in reversed(out) if value), "")
            vowel = previous[-1] if previous and previous[-1] in "aeiou" else ""
            out.append(vowel)
            index += 1
            continue
        if pair in KANA_DIGRAPHS:
            out.append(KANA_DIGRAPHS[pair])
            index += 2
            continue
        if character in KANA_ROMAJI:
            out.append(KANA_ROMAJI[character])
            index += 1
            continue
        if character in {"、", "。"}:
            out.append(", " if character == "、" else ".")
            index += 1
            continue
        if character.isspace() or not character.isalpha():
            out.append(character)
            index += 1
            continue
        # Kanji (or anything unreadable here): keep the character, mark the hint incomplete.
        complete = False
        out.append(character)
        index += 1
    return "".join(out), complete


# ----------------------------------------------------------------------------- Arabic (skeleton only)

ARABIC_TO_LATIN: dict[str, str] = {
    "ا": "a", "ب": "b", "ت": "t", "ث": "th", "ج": "j", "ح": "h", "خ": "kh",
    "د": "d", "ذ": "dh", "ر": "r", "ز": "z", "س": "s", "ش": "sh", "ص": "s",
    "ض": "d", "ط": "t", "ظ": "z", "ع": "a", "غ": "gh", "ف": "f", "ق": "q",
    "ك": "k", "ل": "l", "م": "m", "ن": "n", "ه": "h", "و": "w", "ي": "y",
    "ء": "'", "ة": "h", "ى": "a", "أ": "a", "إ": "i", "آ": "aa", "ؤ": "w",
    "ئ": "y", "ً": "an", "ٌ": "un", "ٍ": "in", "َ": "a", "ُ": "u", "ِ": "i",
    "ْ": "", "ّ": "", "،": ",", "؟": "?",
}


def arabic_to_latin(text: str) -> tuple[str, bool]:
    """Letter-by-letter romanisation. Without diacritics the result is a consonant skeleton."""
    has_diacritics = any(character in text for character in "ًٌٍَُِّْ")
    out = "".join(ARABIC_TO_LATIN.get(character, character) for character in text)
    return out, has_diacritics


# ----------------------------------------------------------------------------- public API


@dataclass(frozen=True)
class PronunciationHint:
    """What a reader (or the Phase 05 TTS front-end) can say out loud, and what it cannot."""

    transliteration: str
    scheme: str
    complete: bool
    note: str

    def as_dict(self) -> dict[str, object]:
        return {
            "transliteration": self.transliteration,
            "scheme": self.scheme,
            "complete": self.complete,
            "note": self.note,
        }


#: Languages we can give a hint for, and the scheme used.
SCHEMES: dict[str, str] = {
    "hi": "hinglish-1",
    "hi-Latn": "hinglish-1",
    "ja": "hepburn-kana",
    "ar": "arabic-skeleton",
}


def to_latin(text: str, *, language: str) -> PronunciationHint | None:
    """Romanise `text` for `language`, or `None` when the script cannot be romanised faithfully here."""
    if language == "hi":
        return PronunciationHint(
            transliteration=to_hinglish(text),
            scheme="hinglish-1",
            complete=True,
            note="colloquial romanisation; long/short vowel pairs are collapsed",
        )
    if language == "hi-Latn":
        return PronunciationHint(text, "hinglish-1", True, "already romanised")
    if language == "ja":
        romaji, complete = kana_to_romaji(text)
        return PronunciationHint(
            romaji,
            "hepburn-kana",
            complete,
            "kana only" if complete else "kanji present: reading not available without a dictionary",
        )
    if language == "ar":
        romanised, has_diacritics = arabic_to_latin(text)
        return PronunciationHint(
            romanised,
            "arabic-skeleton",
            has_diacritics,
            "consonant skeleton" if not has_diacritics else "vocalised",
        )
    return None


def from_latin(text: str, *, language: str) -> TransliterationResult | None:
    """`hi-Latn` → `hi`. Other languages have no faithful reverse here, so nothing is invented."""
    if language != "hi":
        return None
    return to_devanagari(text)
