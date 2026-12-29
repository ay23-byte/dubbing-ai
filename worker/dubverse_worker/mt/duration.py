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


def compact_target(text: str, language: str) -> str:
    result = text
    for pattern, replacement in _TARGET.get(language, ()):
        result = re.sub(pattern, replacement, result)
    return result


def _numbers(text: str) -> Counter[str]:
    return Counter(re.findall(r"\d+", normalise_digits(text)))


def acceptable(
    source: TranslationSegment, original: str, candidate: str, *, target: str,
    glossary, original_back: str, candidate_back: str,
) -> bool:
    if not candidate.strip() or candidate == original:
        return False
    # Require all literal numeric facts that the source provided, including counts.
    if _numbers(candidate) != _numbers(source.source_text):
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
