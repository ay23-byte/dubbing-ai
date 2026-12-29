"""Conservative candidate generation and QA for measured dubbing overruns.

No truncation: source variants retain facts, and neural alternatives are compared with the
original source and the first translation before they may be synthesized. The caller measures
the actual WAV and keeps the original take if no alternative fits.
"""

from __future__ import annotations

import re
from collections import Counter

from .metrics import chrf, normalise_digits
from .qa import ERROR_FLAGS, check_segment
from .types import TranslationSegment

# Equivalent spoken-English constructions. Match constructions, never particular names,
# dates, order IDs or fixture sentences. The unmodified input is always an alternative.
_ENGLISH = (
    (r"\bthis is ([A-Z][\w'-]+) calling from\b", r"\1 from"),
    (r"\b(?:was|were) shipped on(?=\s+\d)", "shipped"),
    (r"\b(?:was|were) sent on(?=\s+\d)", "sent"),
    (r"\barrives on\b", "arrives"),
    (r"\bthank you\b", "thanks"),
    (r"\bin order to\b", "to"),
    (r"\bat this point in time\b", "now"),
)

# Compact grammatical equivalents, not content-word deletion. Used only as candidates,
# subject to the same entity/round-trip check and measured speech fit as neural outputs.
_TARGET = {
    "hi": (
        (r"अच्छी सुबह", "सुप्रभात"),
        (r"भेजा गया था", "भेजा गया"),
        (r"किया गया था", "किया गया"),
    ),
    "ja": (
        (r"あなたの注文", "ご注文"),
        (r"に送られており、", "に発送され、"),
        (r"に発送され、", "発送、"),
        (r"に到着します", "到着します"),
        (r"することができます", "できます"),
        (r"ということです", "です"),
    ),
}


def concise_source(text: str, language: str) -> str:
    if language != "en":
        return text
    result = re.sub(r"(?<=\w)\s+\.(?=(?:com|org|net|edu|gov)\b)", ".", text)
    for pattern, replacement in _ENGLISH:
        result = re.sub(pattern, replacement, result, flags=re.IGNORECASE)
    return result


def compact_target(text: str, language: str, *, source_text: str = "") -> str:
    result = text
    for pattern, replacement in _TARGET.get(language, ()):
        result = re.sub(pattern, replacement, result)
    # Scheduled delivery in a single shipment update permits a future form; do
    # not turn habitual present-tense customer statements into future promises.
    if language == "hi" and re.search(r"\b(?:shipped|dispatched|sent)\b", source_text, re.I) and re.search(
        r"\b(?:arrives|will arrive)\b", source_text, re.I
    ):
        result = re.sub(
            r"((?:सोम|मंगल|बुध|गुरु|शुक्र|शनि|रवि)वार) को प(?:हुं|हुँ)चता है",
            r"\1 पहुँचेगा", result,
        )
    if language == "ja":
        result = re.sub(r"([月火水木金土日])曜日(?=到着)", r"\1曜", result)
        result = result.replace("到着します。", "到着です。")
    return result


_MONTHS = {
    "en": ("January", "February", "March", "April", "May", "June", "July", "August",
           "September", "October", "November", "December"),
    "hi": ("जनवरी", "फ़रवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई", "अगस्त",
           "सितंबर", "अक्टूबर", "नवंबर", "दिसंबर"),
}


def calendar_facts(text: str, language: str) -> tuple[Counter, Counter]:
    """Compare calendar dates as month/day facts rather than surface digit counts.

    March 12 and 3月12日 carry the same date, whereas 4月12日 or 3月21日 do not.
    Numeric identifiers outside recognised dates remain counted exactly.
    """
    text = normalise_digits(text)
    dates: Counter = Counter()

    def record(day: int, month: int) -> str:
        if not 1 <= day <= 31 or not 1 <= month <= 12:
            return f"{month} {day}"
        dates[(month, day)] += 1
        return " "

    if language == "ja":
        text = re.sub(
            r"(\d{1,2})月\s*(\d{1,2})日",
            lambda m: record(int(m[2]), int(m[1])), text,
        )
    elif language in _MONTHS:
        months = {month.casefold(): i for i, month in enumerate(_MONTHS[language], 1)}
        if language == "hi":
            months.update({"फरवरी": 2, "सितम्बर": 9, "नवम्बर": 11, "दिसम्बर": 12})
        names = "|".join(months)
        text = re.sub(
            rf"(?<!\d)(\d{{1,2}})(?:st|nd|rd|th)?\s+({names})(?![A-Za-z])",
            lambda m: record(int(m[1]), months[m[2].casefold()]), text, flags=re.I,
        )
        text = re.sub(
            rf"(?<![A-Za-z])({names})\s+(\d{{1,2}})(?:st|nd|rd|th)?(?!\d)",
            lambda m: record(int(m[2]), months[m[1].casefold()]), text, flags=re.I,
        )
    return dates, _numbers(text)


def _numbers(text: str) -> Counter[str]:
    return Counter(re.findall(r"\d+", normalise_digits(text)))


def acceptable(
    source: TranslationSegment, original: str, candidate: str, *, target: str,
    glossary, original_back: str, candidate_back: str,
) -> bool:
    if not candidate.strip() or candidate == original:
        return False
    # Require all literal numeric facts that the source provided, including counts.
    if calendar_facts(candidate, target) != calendar_facts(source.source_text, source.source_language):
        return False
    before = check_segment(source, original, target_language=target, glossary=glossary)
    after = check_segment(source, candidate, target_language=target, glossary=glossary)
    before_errors = {f.split(":")[0] for f in before.flags} & ERROR_FLAGS
    after_errors = {f.split(":")[0] for f in after.flags} & ERROR_FLAGS
    if after_errors - before_errors:
        return False
    # Preserve Latin proper names already rendered by the original (including Japanese,
    # whose name check otherwise reports unverified). Compare both QA details and literals.
    for name in re.findall(r"\b[A-Z][a-z]+(?:[A-Z][a-z]+)*\b", source.source_text):
        if name.casefold() in original.casefold() and (
            name.casefold() not in candidate.casefold() and name.casefold() not in candidate_back.casefold()
        ):
            return False
    for field in ("missing_names", "glossary_violations", "missing_entities"):
        if set(after.detail.get(field, ())) - set(before.detail.get(field, ())):
            return False
    # Same-model reverse translation is a conservative screening signal, NOT independent
    # bilingual review. Require source agreement and no substantial regression relative
    # to the original model output.
    from .qa import BACK_TRANSLATION_FLOOR

    score = chrf(candidate_back, source.source_text)
    return score >= max(BACK_TRANSLATION_FLOOR, chrf(original_back, source.source_text) - 0.03)


def hindi_time_variants(text: str) -> list[str]:
    """Offer optional temporal postposition elision without changing verb tense or facts.

    Keep object markers intact. Restrict elision to calendar expressions immediately
    followed by a known event verb. Each form still goes through reverse MT and QA.
    """
    months = "|".join(_MONTHS["hi"])
    weekday = r"(?:सोम|मंगल|बुध|गुरु|शुक्र|शनि|रवि)वार"
    date = rf"(?<!\d)\d{{1,2}}\s+(?:{months})"
    event = r"(?=\s+(?:भेज|मिल|आए|पहुं|पहुँ|हो|गया|गई|निकले|रवाना|शुरू))"
    forms = []
    for when in (rf"{date}|{weekday}", date, weekday):
        variant = re.sub(rf"((?:{when}))\s+को{event}", r"\1", text)
        if variant != text and variant not in forms:
            forms.append(variant)
    return forms
