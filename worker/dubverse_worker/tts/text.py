"""Text preparation: normalisation, pronunciation, and the prosody markup a caller may embed.

A synthesiser is only as good as the text it is handed. Feeding "₹1,299 for 2 kg — incl. GST, 12/03/2026"
straight to a model produces either silence or gibberish, so everything here converts what a script
*writes* into what a speaker would *say*:

  * numbers — cardinals, ordinals, decimals, years, digit strings (order ids are spelled out digit by
    digit, because that is how a human reads one), negative numbers, and scientific notation;
  * money, percentages, units, temperatures, times, dates and ranges;
  * abbreviations per language (`e.g.` → "for example", `डॉ.` → "डॉक्टर"), and chemical formulas such as
    CO₂ → "C O two";
  * a pronunciation dictionary: a term can carry a respelling (`say_as`), a raw phoneme string for
    providers that accept one, or IPA that is recorded and reported but *not* silently converted —
    converting IPA to a provider's alphabet needs a mapping per provider, and pretending otherwise would
    be the kind of unverified claim this project keeps out of the code.

Inline prosody lets a script author ask for what the model cannot infer from punctuation:

    "The price is [emphasis]₹1,299[/emphasis]. [pause:400] That includes GST."

`[pause:MS]`, `[rate:X]…[/rate]`, `[emphasis]…[/emphasis]` and `[slow]…[/slow]` are parsed here into
spans; `[pause:MS]` becomes real silence inserted into the audio, and `rate`/`emphasis` become per-span
speaking-rate changes. Emphasis is *approximated* by slowing and pausing around the span — Kokoro has no
emphasis embedding — and the run report says so instead of implying the model understood the markup.

Everything in this module is pure: text in, text and spans out, no provider, no audio, no I/O.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from num2words import num2words

from .types import EmptyInput, TextTooLong

#: Languages the normaliser has explicit rules for. `hi-Latn` is Hinglish: it is transliterated to
#: Devanagari before synthesis (a Hindi voice reading Latin script would spell the letters out).
SUPPORTED_TEXT_LANGUAGES = ("en-US", "en-GB", "es", "hi", "hi-Latn", "ja", "fr", "it", "pt")

#: Abbreviations that appear in real scripts, per language. Kept short and explicit: an unknown
#: abbreviation is left alone, because expanding it wrongly is worse than saying it as written.
ABBREVIATIONS: dict[str, dict[str, str]] = {
    "en": {
        "e.g.": "for example",
        "i.e.": "that is",
        "etc.": "etcetera",
        "vs.": "versus",
        "approx.": "approximately",
        "Dr.": "Doctor",
        "Mr.": "Mister",
        "Mrs.": "Missus",
        "Ms.": "Miss",
        "No.": "number",
        "incl.": "including",
        "GST": "G S T",
        # Initialisms are spoken as letters, which is how a person reads them aloud.
        "CEO": "C E O",
        "CFO": "C F O",
        "CTO": "C T O",
        "COO": "C O O",
        "KPI": "K P I",
        "ROI": "R O I",
        "UPI": "U P I",
        "FAQ": "F A Q",
        "SLA": "S L A",
        "API": "A P I",
        "SMS": "S M S",
        "USA": "U S A",
        "UK": "U K",
    },
    "es": {
        "p.ej.": "por ejemplo",
        "etc.": "etcétera",
        "aprox.": "aproximadamente",
        "Dr.": "Doctor",
        "Dra.": "Doctora",
        "Sr.": "Señor",
        "Sra.": "Señora",
        "N.º": "número",
        "EE. UU.": "Estados Unidos",
    },
    "hi": {
        "डॉ.": "डॉक्टर",
        "श्री": "श्री",
        "कृपया": "कृपया",
        "संख्या": "संख्या",
        "आदि": "आदि",
        "ई.": "ईस्वी",
    },
    "ja": {"ｅｔｃ．": "など", "№": "番号"},
    "fr": {"p. ex.": "par exemple", "M.": "Monsieur", "Mme": "Madame", "env.": "environ"},
    "it": {"es.": "per esempio", "Sig.": "Signor", "Sig.ra": "Signora", "circa": "circa"},
    "pt": {"p. ex.": "por exemplo", "Sr.": "Senhor", "Sra.": "Senhora", "aprox.": "aproximadamente"},
}

#: Currency words per language.
CURRENCY: dict[str, dict[str, tuple[str, str]]] = {
    "en": {"$": ("dollar", "dollars"), "€": ("euro", "euros"), "£": ("pound", "pounds"), "₹": ("rupee", "rupees")},
    "es": {"$": ("dólar", "dólares"), "€": ("euro", "euros"), "£": ("libra", "libras"), "₹": ("rupia", "rupias")},
    "hi": {"$": ("डॉलर", "डॉलर"), "€": ("यूरो", "यूरो"), "£": ("पाउंड", "पाउंड"), "₹": ("रुपये", "रुपये")},
    "ja": {"$": ("ドル", "ドル"), "€": ("ユーロ", "ユーロ"), "£": ("ポンド", "ポンド"), "₹": ("ルピー", "ルピー")},
    "fr": {"$": ("dollar", "dollars"), "€": ("euro", "euros"), "£": ("livre", "livres"), "₹": ("roupie", "roupies")},
    "it": {"$": ("dollaro", "dollari"), "€": ("euro", "euro"), "£": ("sterlina", "sterline"), "₹": ("rupia", "rupie")},
    "pt": {"$": ("dólar", "dólares"), "€": ("euro", "euros"), "£": ("libra", "libras"), "₹": ("rúpia", "rúpias")},
}

#: Unit words per language: singular/plural, and whether the unit follows the number ("25 kg" → spoken
#: as number-then-unit in every supported language, so only the words differ).
UNITS: dict[str, dict[str, tuple[str, str]]] = {
    "en": {
        "kg": ("kilogram", "kilograms"), "g": ("gram", "grams"), "mg": ("milligram", "milligrams"),
        "km": ("kilometre", "kilometres"), "m": ("metre", "metres"), "cm": ("centimetre", "centimetres"),
        "mm": ("millimetre", "millimetres"), "km/h": ("kilometre per hour", "kilometres per hour"),
        "m/s": ("metre per second", "metres per second"), "ms": ("millisecond", "milliseconds"),
        "s": ("second", "seconds"), "min": ("minute", "minutes"), "h": ("hour", "hours"),
        "hr": ("hour", "hours"), "hrs": ("hours", "hours"), "GB": ("gigabyte", "gigabytes"),
        "MB": ("megabyte", "megabytes"), "TB": ("terabyte", "terabytes"), "kB": ("kilobyte", "kilobytes"),
        "kW": ("kilowatt", "kilowatts"), "kWh": ("kilowatt hour", "kilowatt hours"),
        "Hz": ("hertz", "hertz"), "kHz": ("kilohertz", "kilohertz"), "MHz": ("megahertz", "megahertz"),
        "GHz": ("gigahertz", "gigahertz"), "mL": ("millilitre", "millilitres"), "L": ("litre", "litres"),
        "°C": ("degree Celsius", "degrees Celsius"), "°F": ("degree Fahrenheit", "degrees Fahrenheit"),
    },
    "es": {
        "kg": ("kilogramo", "kilogramos"), "g": ("gramo", "gramos"), "km": ("kilómetro", "kilómetros"),
        "m": ("metro", "metros"), "cm": ("centímetro", "centímetros"), "mm": ("milímetro", "milímetros"),
        "km/h": ("kilómetro por hora", "kilómetros por hora"), "min": ("minuto", "minutos"),
        "h": ("hora", "horas"), "GB": ("gigabyte", "gigabytes"), "MB": ("megabyte", "megabytes"),
        "kW": ("kilovatio", "kilovatios"), "L": ("litro", "litros"),
        "°C": ("grado Celsius", "grados Celsius"), "°F": ("grado Fahrenheit", "grados Fahrenheit"),
    },
    "hi": {
        "kg": ("किलोग्राम", "किलोग्राम"), "g": ("ग्राम", "ग्राम"), "km": ("किलोमीटर", "किलोमीटर"),
        "m": ("मीटर", "मीटर"), "cm": ("सेंटीमीटर", "सेंटीमीटर"), "min": ("मिनट", "मिनट"),
        "h": ("घंटा", "घंटे"), "GB": ("गीगाबाइट", "गीगाबाइट"), "MB": ("मेगाबाइट", "मेगाबाइट"),
        "L": ("लीटर", "लीटर"), "°C": ("डिग्री सेल्सियस", "डिग्री सेल्सियस"),
    },
    "ja": {
        "kg": ("キログラム", "キログラム"), "g": ("グラム", "グラム"), "km": ("キロメートル", "キロメートル"),
        "m": ("メートル", "メートル"), "cm": ("センチメートル", "センチメートル"), "min": ("分", "分"),
        "h": ("時間", "時間"), "GB": ("ギガバイト", "ギガバイト"), "MB": ("メガバイト", "メガバイト"),
        "L": ("リットル", "リットル"), "°C": ("度", "度"),
    },
    "fr": {"kg": ("kilogramme", "kilogrammes"), "km": ("kilomètre", "kilomètres"), "min": ("minute", "minutes")},
    "it": {"kg": ("chilogrammo", "chilogrammi"), "km": ("chilometro", "chilometri"), "min": ("minuto", "minuti")},
    "pt": {"kg": ("quilograma", "quilogramas"), "km": ("quilômetro", "quilômetros"), "min": ("minuto", "minutos")},
}

#: Spoken templates per language, so a number is read in the language it will be spoken in.
TEMPLATES: dict[str, dict[str, str]] = {
    "en": {
        "percent": "{n} percent", "power": "{a} times ten to the power of {b}", "plus": "plus",
        "minus": "minus", "point": "point", "to": "to", "version": "version {v}",
        "at": "at", "and": "and", "number": "number", "of": "of", "am": "A M", "pm": "P M",
        "date": "{month} {day}{ordinal}, {year}", "day_month": "{day} {month}", "until": "to",
        "over": "over", "power_short": " to the power of {b}", "square_root": "the square root of",
    },
    "es": {
        "percent": "{n} por ciento", "power": "{a} por diez elevado a {b}", "plus": "más",
        "minus": "menos", "point": "coma", "to": "a", "version": "versión {v}",
        "at": "a las", "and": "y", "number": "número", "of": "de", "am": "de la mañana",
        "pm": "de la tarde", "date": "{day} de {month} de {year}", "day_month": "{day} de {month}",
        "until": "hasta",
        "over": "sobre", "power_short": " elevado a {b}", "square_root": "la raíz cuadrada de",
    },
    "hi": {
        "percent": "{n} प्रतिशत", "power": "{a} गुणा दस की घात {b}", "plus": "प्लस",
        "minus": "माइनस", "point": "दशमलव", "to": "से", "version": "संस्करण {v}",
        "at": "बजे", "and": "और", "number": "नंबर", "of": "का", "am": "सुबह", "pm": "शाम",
        "date": "{day} {month} {year}", "day_month": "{day} {month}", "until": "तक",
        "over": "बटा", "power_short": " की घात {b}", "square_root": "का वर्गमूल",
    },
    "ja": {
        "percent": "{n}パーセント", "power": "{a}かける十の{b}乗", "plus": "プラス",
        "minus": "マイナス", "point": "点", "to": "から", "version": "バージョン{v}",
        "at": "{h}時", "and": "と", "number": "番号", "of": "の", "am": "午前", "pm": "午後",
        "date": "{year}年{month}月{day}日", "day_month": "{month}月{day}日", "until": "まで",
    },
    "fr": {
        "percent": "{n} pour cent", "power": "{a} fois dix puissance {b}", "plus": "plus",
        "minus": "moins", "point": "virgule", "to": "à", "version": "version {v}",
        "at": "à", "and": "et", "number": "numéro", "of": "de", "am": "", "pm": "",
        "date": "{day} {month} {year}", "day_month": "{day} {month}", "until": "à",
    },
    "it": {
        "percent": "{n} per cento", "power": "{a} per dieci alla {b}", "plus": "più",
        "minus": "meno", "point": "virgola", "to": "a", "version": "versione {v}",
        "at": "alle", "and": "e", "number": "numero", "of": "di", "am": "", "pm": "",
        "date": "{day} {month} {year}", "day_month": "{day} {month}", "until": "a",
    },
    "pt": {
        "percent": "{n} por cento", "power": "{a} vezes dez elevado a {b}", "plus": "mais",
        "minus": "menos", "point": "vírgula", "to": "a", "version": "versão {v}",
        "at": "às", "and": "e", "number": "número", "of": "de", "am": "", "pm": "",
        "date": "{day} de {month} de {year}", "day_month": "{day} de {month}", "until": "até",
    },
}

MONTHS: dict[str, tuple[str, ...]] = {
    "en": ("January", "February", "March", "April", "May", "June", "July", "August", "September",
           "October", "November", "December"),
    "es": ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre",
           "octubre", "noviembre", "diciembre"),
    "hi": ("जनवरी", "फ़रवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई", "अगस्त", "सितंबर", "अक्टूबर",
           "नवंबर", "दिसंबर"),
    "ja": ("1月", "2月", "3月", "4月", "5月", "6月", "7月", "8月", "9月", "10月", "11月", "12月"),
    "fr": ("janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre",
           "octobre", "novembre", "décembre"),
    "it": ("gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto", "settembre",
           "ottobre", "novembre", "dicembre"),
    "pt": ("janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro",
           "outubro", "novembro", "dezembro"),
}

#: Hindi numerals. `num2words` has no Hindi converter, so the words are here — including the lakh/crore
#: grouping Hindi actually uses, which "forty-eight thousand" style grouping gets wrong.
HINDI_ONES = ("शून्य", "एक", "दो", "तीन", "चार", "पाँच", "छह", "सात", "आठ", "नौ", "दस", "ग्यारह",
              "बारह", "तेरह", "चौदह", "पंद्रह", "सोलह", "सत्रह", "अठारह", "उन्नीस")
HINDI_TENS = ("", "", "बीस", "तीस", "चालीस", "पचास", "साठ", "सत्तर", "अस्सी", "नब्बे")

#: Spoken letter names, used when a chemical formula or an unknown abbreviation has to be spelled out.
LETTER_NAMES: dict[str, str] = {
    "en": "A B C D E F G H I J K L M N O P Q R S T U V W X Y Z",
}

BASE_LANGUAGE = {"en-US": "en", "en-GB": "en", "hi-Latn": "hi"}


def base_language(language: str) -> str:
    """The rule set to use for a language tag (`en-GB` → `en`, `hi-Latn` → `hi`)."""
    return BASE_LANGUAGE.get(language, language)


def _template(language: str, key: str) -> str:
    table = TEMPLATES.get(base_language(language), TEMPLATES["en"])
    return table.get(key, TEMPLATES["en"].get(key, ""))


# ------------------------------------------------------------------ numbers


def _hindi_number(value: int) -> str:
    if value < 0:
        return "माइनस " + _hindi_number(-value)
    if value < 20:
        return HINDI_ONES[value]
    if value < 100:
        tens, ones = divmod(value, 10)
        return HINDI_TENS[tens] + (" " + HINDI_ONES[ones] if ones else "")
    if value < 1000:
        hundreds, rest = divmod(value, 100)
        return HINDI_ONES[hundreds] + " सौ" + (" " + _hindi_number(rest) if rest else "")
    for unit, name in ((10_000_000, "करोड़"), (100_000, "लाख"), (1_000, "हज़ार")):
        if value >= unit:
            count, rest = divmod(value, unit)
            return _hindi_number(count) + " " + name + (" " + _hindi_number(rest) if rest else "")
    return HINDI_ONES[value]


def number_words(value: float, language: str, *, ordinal: bool = False) -> str:
    """A number as words in `language`, falling back to digits if the language has no converter."""
    lang = base_language(language)
    if lang == "hi":
        if float(value).is_integer():
            return _hindi_number(int(value))
        whole, _, fraction = f"{value:.6f}".rstrip("0").partition(".")
        return _hindi_number(int(whole)) + " दशमलव " + " ".join(HINDI_ONES[int(d)] for d in fraction)
    try:
        if float(value).is_integer():
            return num2words(int(value), lang=lang, to="ordinal" if ordinal else "cardinal")
        return num2words(value, lang=lang)
    except (NotImplementedError, OverflowError, ValueError):
        return f"{value:g}"


def digit_words(digits: str, language: str) -> str:
    """Spell a digit string, which is how a human reads an order number or a phone number."""
    lang = base_language(language)
    words = []
    for char in digits:
        if char.isdigit():
            words.append(number_words(int(char), lang))
        elif char in "+-":
            words.append(_template(language, "plus" if char == "+" else "minus"))
    return " ".join(words)


def _plural_unit(table: dict[str, tuple[str, str]], unit: str, value: float) -> str:
    singular, plural = table[unit]
    return singular if abs(value - 1) < 1e-9 else plural


# ---------------------------------------------------------------- technical speech
#
# Phase 15.06. A technical or educational script is full of things a reader says differently from how they are
# written: exponents, roots, comparisons, fractions, acronyms, addresses. Feeding them to a neural voice
# produces either a stutter or a wrong word, and the Phase 11 educational case is exactly this material.

#: Glyphs that are said as a phrase, per language.
MATH_WORDS: dict[str, dict[str, str]] = {
    "en": {
        "√": " square root of ",
        "≤": " is less than or equal to ",
        "≥": " is greater than or equal to ",
        "≠": " is not equal to ",
        "≈": " is approximately ",
        "±": " plus or minus ",
        "∞": " infinity ",
        "∫": " the integral of ",
        "Σ": " the sum of ",
        "→": " gives ",
        "°": " degrees ",
    },
    "es": {
        "√": " raíz cuadrada de ",
        "≤": " es menor o igual que ",
        "≥": " es mayor o igual que ",
        "≠": " no es igual a ",
        "≈": " es aproximadamente ",
        "±": " más o menos ",
        "∞": " infinito ",
        "∫": " la integral de ",
        "Σ": " la suma de ",
        "→": " da ",
        "°": " grados ",
    },
    "hi": {
        "√": " का वर्गमूल ",
        "≤": " से छोटा या बराबर ",
        "≥": " से बड़ा या बराबर ",
        "≠": " के बराबर नहीं ",
        "≈": " लगभग ",
        "±": " प्लस माइनस ",
        "∞": " अनंत ",
        "∫": " का समाकल ",
        "Σ": " का योग ",
        "→": " देता है ",
        "°": " डिग्री ",
    },
}

#: Words for the exponent, per language.
EXPONENT_WORDS = {"en": " to the power of ", "es": " elevado a ", "hi": " की घात "}

#: Fraction names. Only the ones a script actually uses; anything else falls back to "x over y".
FRACTIONS = {
    "en": {"1/2": "one half", "1/3": "one third", "2/3": "two thirds", "1/4": "one quarter",
           "3/4": "three quarters", "1/8": "one eighth"},
    "es": {"1/2": "un medio", "1/3": "un tercio", "2/3": "dos tercios", "1/4": "un cuarto",
           "3/4": "tres cuartos", "1/8": "un octavo"},
    "hi": {"1/2": "आधा", "1/3": "एक तिहाई", "2/3": "दो तिहाई", "1/4": "एक चौथाई",
           "3/4": "तीन चौथाई", "1/8": "एक आठवाँ"},
}

#: Acronyms that are *said as words*, not spelled out. Everything else in capitals is spelled.
PRONOUNCEABLE_ACRONYMS = frozenset(
    {"NASA", "NATO", "UNESCO", "UNICEF", "OPEC", "AIDS", "SARS", "COVID", "LASER", "RADAR", "SCUBA", "GIF", "JPEG"}
)

#: A capitals token longer than this is not an initialism this rule can reason about.
MAX_ACRONYM_LENGTH = 6

#: Tokens that look like acronyms but are units: the unit pass turns "4 GB" into "four gigabytes", which is
#: better than "four G B", so they are excluded from the spelling rule.
UNIT_TOKENS = frozenset({"KB", "MB", "GB", "TB", "PB", "Hz", "KHZ", "MHZ", "GHZ", "KW", "KWH", "MW"})

_SUPERSCRIPT_DIGITS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻", "0123456789-")
_EMAIL = re.compile(r"\b([\w.+-]+)@([\w-]+(?:\.[\w-]+)+)\b")
_URL = re.compile(r"\bhttps?://([^\s/]+)(/[^\s]*)?")


def _spell_out(token: str) -> str:
    """`API` -> `A P I`, which is how these are read aloud."""
    return " ".join(letter for letter in token)


def _fraction_words(text: str, language: str, rules: list[str]) -> str:
    table = FRACTIONS.get(language, FRACTIONS["en"])

    def replace(match: re.Match[str]) -> str:
        numerator, denominator = int(match.group(1)), int(match.group(2))
        if denominator == 0:
            return match.group(0)
        written = f"{numerator}/{denominator}"
        if written in table:
            rules.append(f"fraction {written}")
            return table[written]
        rules.append("fraction")
        return (
            f"{number_words(numerator, language)} {_template(language, 'over')} "
            f"{number_words(denominator, language)}"
        )

    return re.sub(r"(?<![\w/])(\d{1,3})/(\d{1,3})(?![\w/])", replace, text)


def _devanagari_digits(text: str, language: str, rules: list[str]) -> str:
    """Devanagari digits are digits: `४८२१३` has to be said as a number, not skipped."""
    if not any("०" <= char <= "९" for char in text):
        return text
    rules.append("devanagari digits")

    def replace(match: re.Match[str]) -> str:
        digits = "".join(str("०१२३४५६७८९".index(char)) for char in match.group(0))
        return number_words(int(digits), language)

    return re.sub("[०-९]+", replace, text)


def _indian_grouping(text: str, language: str, rules: list[str]) -> str:
    """`1,20,000` is one lakh twenty thousand, not a malformed number."""
    pattern = re.compile(r"(?<![\w.,])(\d{1,2}(?:,\d{2})+,\d{3})(?![\w.,])")

    def replace(match: re.Match[str]) -> str:
        rules.append("indian digit grouping")
        return str(int(match.group(1).replace(",", "")))

    return pattern.sub(replace, text)


# ------------------------------------------------------------------ pronunciation


@dataclass(frozen=True)
class PronunciationEntry:
    """One term the writer wants said a specific way.

    `say_as` is the safe, provider-independent path (a respelling in the language's own script).
    `phonemes` is used only when the chosen provider reports phoneme input support. `ipa` is recorded and
    reported so a reviewer can see the intended pronunciation, but it is never silently converted into a
    provider's phoneme alphabet.
    """

    term: str
    language: str | None = None
    say_as: str | None = None
    phonemes: str | None = None
    ipa: str | None = None
    case_sensitive: bool = False
    note: str = ""

    def applies_to(self, language: str) -> bool:
        return self.language is None or self.language == language


class PronunciationDictionary:
    """A lookup of terms → pronunciation, applied before normalisation."""

    def __init__(self, entries: list[PronunciationEntry] | None = None) -> None:
        self.entries = list(entries or [])

    @classmethod
    def from_payload(cls, payload: list[dict] | None) -> PronunciationDictionary:
        entries = []
        for raw in payload or []:
            if not isinstance(raw, dict) or not raw.get("term"):
                continue
            entries.append(
                PronunciationEntry(
                    term=str(raw["term"]),
                    language=raw.get("language"),
                    say_as=raw.get("say_as"),
                    phonemes=raw.get("phonemes"),
                    ipa=raw.get("ipa"),
                    case_sensitive=bool(raw.get("case_sensitive", False)),
                    note=str(raw.get("note") or ""),
                )
            )
        return cls(entries)

    def apply(self, text: str, language: str) -> tuple[str, tuple[str, ...]]:
        """Replace each applicable term with its respelling; return the text and what was applied."""
        spoken = text
        applied: list[str] = []
        for entry in self.entries:
            if not entry.applies_to(language) or not entry.say_as:
                continue
            flags = 0 if entry.case_sensitive else re.IGNORECASE
            pattern = re.compile(rf"(?<![\w\u0900-\u097F]){re.escape(entry.term)}(?![\w\u0900-\u097F])", flags)
            spoken, count = pattern.subn(entry.say_as, spoken)
            if count:
                applied.append(f"{entry.term} → {entry.say_as}")
        return spoken, tuple(applied)


# ------------------------------------------------------------------ markup

_MARKUP = re.compile(r"\[(pause|rate|emphasis|slow|/rate|/emphasis|/slow)(?::(\d+|[0-9]*\.?[0-9]+))?\]", re.IGNORECASE)


@dataclass(frozen=True)
class Span:
    """A piece of text with its own pacing, plus the silence to insert after it."""

    text: str
    rate: float = 1.0
    pause_after_ms: int = 0
    emphasis: bool = False
    reason: str = ""


@dataclass(frozen=True)
class NormalizedText:
    """What will actually be spoken, and how it was derived."""

    raw: str
    spoken: str
    spans: tuple[Span, ...]
    rules: tuple[str, ...] = field(default_factory=tuple)
    pronunciation: tuple[str, ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = field(default_factory=tuple)

    @property
    def characters(self) -> int:
        return len(self.spoken)

    def to_dict(self) -> dict[str, object]:
        return {
            "raw": self.raw,
            "spoken": self.spoken,
            "characters": self.characters,
            "rules": list(self.rules),
            "pronunciation": list(self.pronunciation),
            "warnings": list(self.warnings),
            "spans": [
                {"text": s.text, "rate": s.rate, "pause_after_ms": s.pause_after_ms, "emphasis": s.emphasis}
                for s in self.spans
            ],
        }


def strip_markup(text: str) -> str:
    """The text with every prosody marker removed — used by QA, which compares words, not direction."""
    return _MARKUP.sub("", text)


def _split_markup(text: str) -> tuple[list[Span], list[str]]:
    """Parse inline prosody into ordered spans."""
    spans: list[Span] = []
    rules: list[str] = []
    rate = 1.0
    emphasis = False
    cursor = 0
    pending_pause = 0

    def flush(end: int, pause_ms: int = 0) -> None:
        chunk = text[cursor:end]
        if chunk.strip():
            spans.append(Span(chunk, rate, pause_ms, emphasis, "markup" if rules else "plain"))
        elif pause_ms and spans:
            last = spans[-1]
            spans[-1] = Span(last.text, last.rate, last.pause_after_ms + pause_ms, last.emphasis, last.reason)

    for match in _MARKUP.finditer(text):
        flush(match.start())
        cursor = match.end()
        command = match.group(1).lower()
        argument = match.group(2)
        if command == "pause":
            pending_pause = int(float(argument)) if argument else 250
            rules.append(f"pause {pending_pause} ms")
            flush_end = cursor
            if spans:
                last = spans[-1]
                spans[-1] = Span(last.text, last.rate, last.pause_after_ms + pending_pause, last.emphasis, last.reason)
            else:
                spans.append(Span("", rate, pending_pause, emphasis, "pause"))
            cursor = flush_end
        elif command == "rate" and argument:
            rate = max(0.5, min(2.0, float(argument)))
            rules.append(f"rate {rate:.2f}×")
        elif command == "/rate":
            rate = 1.0
        elif command == "slow":
            rate = 0.85
            rules.append("slow")
        elif command == "/slow":
            rate = 1.0
        elif command == "emphasis":
            emphasis = True
            rules.append("emphasis")
        elif command == "/emphasis":
            emphasis = False
    flush(len(text))
    return spans, rules


# ------------------------------------------------------------------ normalisation

_SCI = re.compile(r"(?<![\w.])(-?\d+(?:\.\d+)?)[eE]([+-]?\d+)(?![\w])")
_MONEY = re.compile(r"([$€£₹])\s?(\d[\d,]*(?:\.\d+)?)")
_CHEM = re.compile(r"(?<![\w])((?:[A-Z][a-z]?\d*){2,})(?![\w])")
_SUB = re.compile(r"[₀-₉]")
_ORDINAL = re.compile(r"(?<!\w)(\d+)(?:st|nd|rd|th)\b", re.IGNORECASE)
_PERCENT = re.compile(r"(?<![\w.])(-?\d[\d,]*(?:\.\d+)?)\s?%")
_TEMP = re.compile(r"(?<![\w.])(-?\d+(?:\.\d+)?)\s?(°C|°F|°|degrees? (?:Celsius|Fahrenheit))")
_UNIT = re.compile(
    r"(?<![\w.])(-?\d[\d,]*(?:\.\d+)?)\s?"
    r"(km/h|m/s|km|kg|mg|mL|kWh|kW|kHz|MHz|GHz|Hz|GB|MB|TB|kB|cm|mm|ms|hrs|hr|min|h|s|g|m|L)\b"
)
_TIME = re.compile(r"(?<![\w:])(\d{1,2}):(\d{2})(?::(\d{2}))?\s?([ap]\.?m\.?)?", re.IGNORECASE)
_DATE_NUM = re.compile(r"(?<![\w/])(\d{1,2})[/.](\d{1,2})(?:[/.](\d{2,4}))?(?![\w/])")
_DATE_ISO = re.compile(r"(?<![\w-])(\d{4})-(\d{2})-(\d{2})(?![\w-])")
_DATE_DMY = re.compile(
    r"(?<!\w)(\d{1,2})(?:st|nd|rd|th)?\s+(" + "|".join(MONTHS["en"]) + r")\s+(\d{4})(?!\w)"
)
_DATE_MDY = re.compile(
    r"(?<!\w)(" + "|".join(MONTHS["en"]) + r")\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})(?!\w)"
)
_VERSION = re.compile(r"(?<![\w])(?:v|ver\.?|version)\s?(\d+(?:\.\d+)+)", re.IGNORECASE)
_RANGE = re.compile(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)\s?[-–—]\s?(\d[\d,]*(?:\.\d+)?)(?![\w])")
_BIG_NUMBER = re.compile(r"(?<![\w.,])(\d[\d,]{4,})(?![\w.,])")
_NUMBER = re.compile(r"(?<![\w.])(-?\d{1,4}(?:,\d{3})*(?:\.\d+)?)(?![\w.])")
_SYMBOLS = {
    "&": " and ",
    "@": " at ",
    "#": " number ",
    "+": " plus ",
    "=": " equals ",
    "×": " times ",
    "÷": " divided by ",
}


def _ordinal_suffix(value: int, language: str) -> str:
    lang = base_language(language)
    if lang == "en":
        if 10 <= value % 100 <= 20:
            return "th"
        return {1: "st", 2: "nd", 3: "rd"}.get(value % 10, "th")
    return ""


_JA_IDENTIFIER = re.compile(
    r"(注文番号|注文ID|注文|予約番号|追跡番号|受付番号|伝票番号|請求番号|顧客番号|商品番号)"
    r"\s*(\d{4,})(?![\d.,円個件月日])"
)
_JA_DIGITS = ("ゼロ", "いち", "に", "さん", "よん", "ご", "ろく", "なな", "はち", "きゅう")


def japanese_identifier_words(text: str) -> str:
    """Read labelled identifiers digit by digit, not as a large cardinal quantity."""
    return _JA_IDENTIFIER.sub(lambda match: match[1] + "".join(_JA_DIGITS[int(d)] for d in match[2]), text)


class TextNormalizer:
    """Turns written text into the words a speaker would say, in the target language."""

    def __init__(self, dictionary: PronunciationDictionary | None = None) -> None:
        self.dictionary = dictionary or PronunciationDictionary()

    # -- individual passes -------------------------------------------------

    def _numbers(self, text: str, language: str, rules: list[str]) -> str:
        lang = base_language(language)

        def sci(match: re.Match[str]) -> str:
            rules.append("scientific notation")
            mantissa, exponent = match.group(1), int(match.group(2))
            return _template(language, "power").format(
                a=number_words(float(mantissa), lang),
                b=number_words(abs(exponent), lang) + (" " + _template(language, "minus") if exponent < 0 else ""),
            )

        def ordinal(match: re.Match[str]) -> str:
            rules.append("ordinal")
            value = int(match.group(1))
            words = number_words(value, lang, ordinal=lang != "hi")
            if lang == "en":
                return f"{words}"
            return words

        def money(match: re.Match[str]) -> str:
            rules.append("currency")
            symbol, raw = match.group(1), match.group(2).replace(",", "")
            value = float(raw)
            singular, plural = CURRENCY.get(lang, CURRENCY["en"])[symbol]
            unit = singular if abs(value - 1) < 1e-9 else plural
            return f"{number_words(value, lang)} {unit}"

        def chem(match: re.Match[str]) -> str:
            formula = match.group(1)
            if not re.fullmatch(r"(?:[A-Z][a-z]?\d*)+", formula) or len(formula) < 2:
                return formula
            # A digit is what separates a formula from an acronym: the same pattern matches "NASA" and "CO2",
            # and spelling NASA out letter by letter as chemical elements is how Phase 15 found this.
            if not re.search(r"\d", formula):
                return formula
            rules.append("chemical formula")
            parts = re.findall(r"([A-Z][a-z]?)(\d*)", formula)
            spoken = []
            for element, count in parts:
                spoken.append(" ".join(element))
                if count and count != "1":
                    spoken.append(number_words(int(count), lang))
            return " ".join(spoken)

        def percent(match: re.Match[str]) -> str:
            rules.append("percent")
            value = float(match.group(1).replace(",", ""))
            return _template(language, "percent").format(n=number_words(value, lang))

        def temperature(match: re.Match[str]) -> str:
            rules.append("temperature")
            value = float(match.group(1))
            unit = match.group(2).replace("degree", "").replace("s", "").strip() or "°C"
            table = UNITS.get(lang, UNITS["en"])
            unit_key = "°C" if "C" in unit else "°F" if "F" in unit else "°C"
            if unit_key not in table:
                return f"{number_words(value, lang)} {unit_key}"
            return f"{number_words(value, lang)} {_plural_unit(table, unit_key, value)}"

        def unit(match: re.Match[str]) -> str:
            table = UNITS.get(lang, UNITS["en"])
            token = match.group(2)
            if token not in table:
                return match.group(0)
            rules.append("unit")
            value = float(match.group(1).replace(",", ""))
            return f"{number_words(value, lang)} {_plural_unit(table, token, value)}"

        def date_numeric(match: re.Match[str]) -> str:
            day, month, year = match.group(1), int(match.group(2)), match.group(3)
            if not 1 <= month <= 12:
                return match.group(0)
            rules.append("date")
            months = MONTHS.get(lang, MONTHS["en"])
            if lang == "ja":
                return (
                    _template(language, "date").format(
                        year=number_words(int(year), lang) if year else "",
                        month=month,
                        day=number_words(int(day), lang),
                    )
                    if year
                    else _template(language, "day_month").format(month=month, day=number_words(int(day), lang))
                )
            if lang in {"es", "pt"}:
                return _template(language, "date").format(
                    day=number_words(int(day), lang), month=months[month - 1], year=number_words(int(year or 0), lang)
                ) if year else _template(language, "day_month").format(
                    day=number_words(int(day), lang), month=months[month - 1]
                )
            return _template(language, "date").format(
                month=months[month - 1],
                day=number_words(int(day), lang),
                ordinal=_ordinal_suffix(int(day), lang),
                year=number_words(int(year), lang) if year else "",
            ).strip().rstrip(",") if year else f"{months[month - 1]} {number_words(int(day), lang)}"

        def date_iso(match: re.Match[str]) -> str:
            return date_numeric(_FakeMatch((match.group(3), match.group(2), match.group(1))))

        def date_dmy(match: re.Match[str]) -> str:
            month = str(MONTHS["en"].index(match.group(2)) + 1)
            return date_numeric(_FakeMatch((match.group(1), month, match.group(3))))

        def date_mdy(match: re.Match[str]) -> str:
            month = str(MONTHS["en"].index(match.group(1)) + 1)
            return date_numeric(_FakeMatch((match.group(2), month, match.group(3))))

        def time_of_day(match: re.Match[str]) -> str:
            rules.append("time")
            hour, minute = int(match.group(1)), int(match.group(2))
            suffix = (match.group(4) or "").replace(".", "").lower()
            if suffix and hour > 12:
                hour -= 12
            spoken = f"{number_words(hour, lang)} {number_words(minute, lang) if minute else ''}".strip()
            if lang == "en":
                if suffix == "am":
                    return f"{spoken} {_template(language, 'am')}"
                if suffix == "pm":
                    return f"{spoken} {_template(language, 'pm')}"
                return f"{spoken} o'clock" if minute == 0 else spoken
            if lang == "es":
                marker = _template(language, "am") if suffix == "am" else _template(language, "pm")
                return f"{spoken} {marker}".strip() if suffix else spoken
            return spoken

        def version(match: re.Match[str]) -> str:
            rules.append("version")
            parts = match.group(1).split(".")
            spoken = ", ".join(number_words(int(p), lang) if p.isdigit() else p for p in parts[:4])
            return _template(language, "version").format(v=spoken)

        def number_range(match: re.Match[str]) -> str:
            rules.append("range")
            low = float(match.group(1).replace(",", ""))
            high = float(match.group(2).replace(",", ""))
            return f"{number_words(low, lang)} {_template(language, 'to')} {number_words(high, lang)}"

        def big_number(match: re.Match[str]) -> str:
            rules.append("digit string")
            return digit_words(match.group(1).replace(",", ""), lang)

        def number(match: re.Match[str]) -> str:
            raw = match.group(1)
            value = float(raw.replace(",", ""))
            if raw.endswith("."):
                return raw
            return number_words(value, lang)

        if lang == "ja":
            spoken = japanese_identifier_words(text)
            if spoken != text:
                rules.append("Japanese labelled identifier digits")
                text = spoken
        text = _SCI.sub(sci, text)
        text = _VERSION.sub(version, text)
        text = _MONEY.sub(money, text)
        text = _PERCENT.sub(percent, text)
        text = _TEMP.sub(temperature, text)
        text = _UNIT.sub(unit, text)
        text = _DATE_ISO.sub(date_iso, text)
        text = _DATE_NUM.sub(date_numeric, text)
        text = _DATE_DMY.sub(date_dmy, text)
        text = _DATE_MDY.sub(date_mdy, text)
        text = _TIME.sub(time_of_day, text)
        text = _ORDINAL.sub(ordinal, text)
        text = _RANGE.sub(number_range, text)
        text = _CHEM.sub(chem, text)
        text = _BIG_NUMBER.sub(big_number, text)
        text = _NUMBER.sub(number, text)
        return text

    def _abbreviations(self, text: str, language: str, rules: list[str]) -> str:
        table = ABBREVIATIONS.get(base_language(language), {})
        for written, spoken in sorted(table.items(), key=lambda item: -len(item[0])):
            pattern = re.compile(rf"(?<![\w]){re.escape(written)}(?![\w])")
            text, count = pattern.subn(spoken, text)
            if count:
                rules.append(f"abbreviation {written}")
        return text

    def _technical(self, text: str, language: str, rules: list[str]) -> str:
        """Say technical, mathematical and written-only forms the way a reader says them.

        Phase 15.06. Order matters here: fractions and exponents become words before the generic number pass
        sees their digits, and the acronym rule runs last so it cannot spell out something an earlier pass
        produced.
        """
        lang = base_language(language)

        def caret_exponent(match: re.Match[str]) -> str:
            words = number_words(abs(int(match.group(2))), lang)
            if match.group(2).startswith("-"):
                words = f"{_template(language, 'minus')} {words}"
            return f"{match.group(1)}{_template(language, 'power_short').format(b=words)}"

        text = re.sub(r"(?<![\w])(\w+)\^(\d+|-[0-9])", caret_exponent, text)

        # Roots written with a radicand: `√16` is "the square root of sixteen".
        text = re.sub(
            r"√\s?(\d[\d,]*)",
            lambda m: f"{_template(language, 'square_root')} {number_words(int(m.group(1).replace(',', '')), lang)}",
            text,
        )
        if "√" in text:
            rules.append("square root")

        for glyph, spoken in MATH_WORDS.get(lang, MATH_WORDS["en"]).items():
            if glyph in text:
                rules.append(f"maths {glyph}")
                text = text.replace(glyph, spoken)

        text = _fraction_words(text, lang, rules)
        text = _indian_grouping(text, lang, rules)
        text = _devanagari_digits(text, lang, rules)

        # Addresses. A reader says "at" and "dot", not the glyphs.
        def email(match: re.Match[str]) -> str:
            rules.append("email address")
            local = match.group(1).replace(".", " dot ").replace("_", " underscore ").replace("+", " plus ")
            domain = match.group(2).replace(".", " dot ")
            return f"{local} {_template(language, 'at')} {domain}"

        text = _EMAIL.sub(email, text)

        def url(match: re.Match[str]) -> str:
            rules.append("web address")
            host = match.group(1).replace(".", " dot ").replace("/", " slash ")
            path = (match.group(2) or "").lstrip("/")
            path = path.replace("/", " slash ").replace(".", " dot ").replace("_", " underscore ")
            return f"{host} slash {path}".strip()

        text = _URL.sub(url, text)

        # `HTTP/2`, `I/O`, `and/or`: a slash between two short tokens is said aloud. Fractions were already
        # converted above, and units ("km/h") are handled by their own pass, which runs next.
        def slash(match: re.Match[str]) -> str:
            left, right = match.group(1), match.group(2)
            # `km/h` is a unit, not two words: the units pass owns it and would no longer recognise it.
            if f"{left}/{right}".lower() in {"km/h", "m/s", "mps", "g/l", "ml/l"}:
                return match.group(0)
            rules.append("slash")
            return f"{left} slash {right}"

        if lang in {"en", "es"}:
            text = re.sub(r"(?<![\w/])([A-Za-z]{1,4})/([A-Za-z0-9]{1,4})(?![\w/])", slash, text)

        # Acronyms: spell out what is not a word, leave what is (NASA is not "N A S A").
        def acronym(match: re.Match[str]) -> str:
            token = match.group(0)
            if token in PRONOUNCEABLE_ACRONYMS or token in UNIT_TOKENS or len(token) > MAX_ACRONYM_LENGTH:
                return token
            rules.append(f"acronym {token}")
            return _spell_out(token)

        if lang in {"en", "es"}:
            text = re.sub(r"(?<![\w])([A-Z]{2,})(?![\w])", acronym, text)
        return text

    def _symbols(self, text: str, language: str, rules: list[str]) -> str:
        for symbol, spoken in _SYMBOLS.items():
            if symbol in text:
                rules.append(f"symbol {symbol}")
                text = text.replace(symbol, spoken)
        return text

    def _punctuation(self, text: str, language: str) -> str:
        text = _SUB.sub(lambda m: str("₀₁₂₃₄₅₆₇₈₉".index(m.group(0))), text)
        text = text.replace("—", ", ").replace("–", ", ").replace("(", ", ").replace(")", ", ")
        text = text.replace(";", ".").replace("&", " and ")
        # After replacing a semicolon the next word begins a sentence; TTS prosody and a recogniser both read
        # a lowercase sentence start as an error, and a listener hears an odd pause.
        text = re.sub(r"\.\s+([a-zà-ÿа-я])", lambda m: ". " + m.group(1).upper(), text)
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r"\s+([,.!?।])", r"\1", text)
        text = re.sub(r"([,.!?।])(?=[^\s.,!?।])", r"\1 ", text)
        text = re.sub(r",\s*,+", ",", text)
        text = re.sub(r"\.{2,}", ".", text)
        return text.strip()

    # -- public API --------------------------------------------------------

    def normalize(self, text: str, language: str, *, max_chars: int = 4000, markup: bool = True) -> NormalizedText:
        """Normalise one segment's text for `language`."""
        raw = (text or "").strip()
        if not raw:
            raise EmptyInput("nothing to speak: the segment text is empty", details={"code": "TTS_EMPTY_INPUT"})
        if len(raw) > max_chars:
            raise TextTooLong(
                f"segment text is {len(raw)} characters; the limit is {max_chars}",
                details={"code": "TTS_TEXT_TOO_LONG", "characters": len(raw), "limit": max_chars},
            )
        rules: list[str] = []
        warnings: list[str] = []

        spans: list[Span] = []
        if markup:
            spans, markup_rules = _split_markup(raw)
            rules.extend(markup_rules)

        def prepare(chunk: str) -> str:
            # Exponents first: NFKC (which the rest of this pipeline needs, for ligatures and full-width
            # forms) turns `r²` into `r2`, and by then the fact that it was a power is gone.
            def exponent(match: re.Match[str]) -> str:
                rules.append("superscript")
                digits = match.group(2).translate(_SUPERSCRIPT_DIGITS)
                value = int(digits.lstrip("-"))
                words = number_words(value, base_language(language))
                if digits.startswith("-"):
                    words = f"{_template(language, 'minus')} {words}"
                return f"{match.group(1)}{_template(language, 'power_short').format(b=words)}"

            chunk = re.sub(r"(\w)([⁰¹²³⁴⁵⁶⁷⁸⁹⁻]+)", exponent, chunk)
            chunk = unicodedata.normalize("NFKC", chunk)
            chunk, applied = self.dictionary.apply(chunk, language)
            if applied:
                rules.extend(f"pronunciation {item}" for item in applied)
            chunk = self._abbreviations(chunk, language, rules)
            chunk = self._technical(chunk, language, rules)
            chunk = self._symbols(chunk, language, rules)
            chunk = self._numbers(chunk, language, rules)
            chunk = self._punctuation(chunk, language)
            return chunk

        if not spans:
            spans = [Span(raw, 1.0, 0, False)]

        normalized_spans: list[Span] = []
        for span in spans:
            prepared = prepare(span.text)
            if not prepared:
                if span.pause_after_ms:
                    normalized_spans.append(Span("", span.rate, span.pause_after_ms, span.emphasis, "pause"))
                continue
            if span.emphasis:
                warnings.append(
                    "emphasis is approximated by a slower rate and surrounding pauses; the model has no "
                    "emphasis control"
                )
            normalized_spans.append(Span(prepared, span.rate, span.pause_after_ms, span.emphasis, span.reason))

        spoken = " ".join(span.text for span in normalized_spans if span.text).strip()
        if not spoken:
            raise EmptyInput(
                "nothing to speak after normalisation (the text was only markup)",
                details={"code": "TTS_EMPTY_INPUT"},
            )
        if spoken[-1] not in ".!?।。":
            spoken += "."
            normalized_spans[-1] = Span(
                normalized_spans[-1].text + ".",
                normalized_spans[-1].rate,
                normalized_spans[-1].pause_after_ms,
                normalized_spans[-1].emphasis,
                normalized_spans[-1].reason,
            )
        # Stable de-duplication so the report reads as a list of passes, not a repeat of them.
        seen: dict[str, None] = {}
        for rule in rules:
            seen.setdefault(rule, None)
        return NormalizedText(
            raw=raw,
            spoken=spoken,
            spans=tuple(normalized_spans),
            rules=tuple(seen),
            pronunciation=tuple(item for item in seen if item.startswith("pronunciation ")),
            warnings=tuple(dict.fromkeys(warnings)),
        )


class _FakeMatch:
    """Adapter so the ISO/worded date paths reuse one date formatter."""

    def __init__(self, groups: tuple[str, str, str]) -> None:
        self._groups = groups

    def group(self, index: int) -> str:
        return self._groups[index - 1]


def normalize(text: str, language: str, *, dictionary: PronunciationDictionary | None = None,
              max_chars: int = 4000, markup: bool = True) -> NormalizedText:
    """Convenience wrapper used by the pipeline and the tests."""
    return TextNormalizer(dictionary).normalize(text, language, max_chars=max_chars, markup=markup)


def hinglish_to_devanagari(text: str) -> str:
    """Romanised Hindi → Devanagari, for the one language where the script is wrong for the voice.

    Reuses the translation engine's `hinglish-1` tables; the conversion is lossy by nature, so the caller
    records it as an approximation in the run report.
    """
    from ..mt.transliterate import to_devanagari

    result = to_devanagari(text)
    return result.text
