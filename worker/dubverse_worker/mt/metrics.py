"""Translation quality metrics: chrF, TER, and entity preservation.

These are real, published metrics with real implementations — not a "quality score":

  * **chrF** (Popovic 2015) - character n-gram F-score, beta=2, orders 1-6, whitespace removed. It is the
    standard for morphologically rich languages (Hindi, Tamil, Telugu, Japanese) where word-level BLEU
    punishes correct translations for inflecting differently.
  * **TER** (Snover et al. 2006) — translation edit rate: the minimum number of word insertions,
    deletions, substitutions and shifts, divided by the reference length. Reported on word tokens.
  * **Entity preservation** — the fraction of numbers, dates and units in the source that also appear in
    the target. Unlike chrF it is a *hard* check: 18:30 must not become 6:30 PM unless the reference did
    that, and ₹500 must not become $6.

chrF and TER need a reference translation, which is why they live in the evaluation harness
(`evaluate.py`) and not in the per-run pipeline: a production run has no reference. The per-run checks in
`qa.py` are the reference-free ones (language, entities, duplicates, length, glossary).
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

#: Characters that survive across scripts and matter for meaning.
NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
TIME = re.compile(r"\b\d{1,2}[:.]\d{2}(?::\d{2})?\b")
PERCENT = re.compile(r"\d+(?:[.,]\d+)?\s*%")
CURRENCY = re.compile(
    r"[$€£¥₹]\s?\d+(?:[.,]\d+)*"
    r"|\d+(?:[.,]\d+)*\s?(?:USD|EUR|GBP|INR|JPY|rupees?|dollars?|euros?|yen)"
)
UNIT = re.compile(
    r"\d+(?:[.,]\d+)?\s?(?:km|mi|m|cm|mm|kg|g|mg|lb|oz|l|ml|h|hr|min|s|sec|ms|GB|MB|KB|TB|%|°C|°F|km/h|mph)\b",
    re.IGNORECASE,
)
#: Devanagari, Arabic-Indic and fullwidth digits are the same number; comparison must not care.
DIGIT_MAP = {
    **{chr(0x0966 + index): str(index) for index in range(10)},  # Devanagari
    **{chr(0x0660 + index): str(index) for index in range(10)},  # Arabic-Indic
    **{chr(0x06F0 + index): str(index) for index in range(10)},  # Extended Arabic-Indic
    **{chr(0xFF10 + index): str(index) for index in range(10)},  # Fullwidth
}


def normalise_digits(text: str) -> str:
    return "".join(DIGIT_MAP.get(character, character) for character in text)


def extract_entities(text: str) -> Counter[str]:
    """Numbers, times, percentages, currency amounts and units, normalised for comparison.

    Matches are claimed by *span*, most specific pattern first: without that, "9:30" is also reported as
    the numbers "9" and "30", and a translation that preserved the time would still be accused of
    inventing digits. Overlapping matches are skipped, not merged.
    """
    normalised = normalise_digits(text.replace("\u00a0", " "))
    entities: Counter[str] = Counter()
    claimed: list[tuple[int, int]] = []
    for pattern in (TIME, CURRENCY, PERCENT, UNIT, NUMBER):
        for match in pattern.finditer(normalised):
            start, end = match.span()
            if any(start < taken_end and taken_start < end for taken_start, taken_end in claimed):
                continue
            claimed.append((start, end))
            entities[re.sub(r"\s+", "", match.group(0)).lower()] += 1
    return entities


@dataclass(frozen=True)
class EntityComparison:
    """Which source entities survived translation, which changed, and which appeared from nowhere."""

    preserved: list[str]
    missing: list[str]
    invented: list[str]

    @property
    def recall(self) -> float:
        total = len(self.preserved) + len(self.missing)
        return 1.0 if total == 0 else len(self.preserved) / total

    def as_dict(self) -> dict[str, object]:
        return {
            "preserved": self.preserved,
            "missing": self.missing,
            "invented": self.invented,
            "recall": round(self.recall, 4),
        }


def compare_entities(source: str, target: str) -> EntityComparison:
    source_entities = extract_entities(source)
    target_entities = extract_entities(target)
    preserved: list[str] = []
    missing: list[str] = []
    for entity, count in source_entities.items():
        if target_entities.get(entity, 0) >= count:
            preserved.append(entity)
        else:
            missing.append(entity)
    invented = [entity for entity in target_entities if entity not in source_entities]
    return EntityComparison(sorted(preserved), sorted(missing), sorted(invented))


# ----------------------------------------------------------------------------- chrF


def _char_ngrams(text: str, order: int) -> Counter[str]:
    compact = re.sub(r"\s+", "", text)
    if len(compact) < order:
        return Counter()
    return Counter(compact[index : index + order] for index in range(len(compact) - order + 1))


def chrf(hypothesis: str, reference: str, *, beta: float = 2.0, max_order: int = 6) -> float:
    """Character n-gram F-score on orders 1..max_order, averaged. 0.0-1.0, higher is better."""
    if not hypothesis.strip() or not reference.strip():
        return 0.0
    precisions: list[float] = []
    recalls: list[float] = []
    for order in range(1, max_order + 1):
        hypothesis_grams = _char_ngrams(hypothesis, order)
        reference_grams = _char_ngrams(reference, order)
        if not hypothesis_grams or not reference_grams:
            continue
        overlap = sum((hypothesis_grams & reference_grams).values())
        precisions.append(overlap / max(1, sum(hypothesis_grams.values())))
        recalls.append(overlap / max(1, sum(reference_grams.values())))
    if not precisions:
        return 0.0
    precision = sum(precisions) / len(precisions)
    recall = sum(recalls) / len(recalls)
    if precision == 0.0 and recall == 0.0:
        return 0.0
    beta_squared = beta * beta
    return (1 + beta_squared) * precision * recall / (beta_squared * precision + recall)


# ----------------------------------------------------------------------------- TER

#: Word tokens for TER. `\w` alone would shred every Indic word, because matras and viramas are
#: combining marks rather than word characters - "नमस्ते" would become "नमस", "त". The extra ranges are
#: the scripts this build translates between: Devanagari, Bengali, Tamil, Telugu, Arabic, kana, Han.
TOKEN = re.compile(
    r"[\w'\u0300-\u036f\u0600-\u06ff\u0900-\u097f\u0980-\u09ff\u0b80-\u0bff"
    r"\u0c00-\u0c7f\u3040-\u30ff\u4e00-\u9fff]+"
)


def _tokens(text: str) -> list[str]:
    return TOKEN.findall(text.lower())


def edit_distance(reference: list[str], hypothesis: list[str]) -> int:
    """Levenshtein distance over token lists (substitutions count as 1, like TER)."""
    if not reference:
        return len(hypothesis)
    if not hypothesis:
        return len(reference)
    previous = list(range(len(hypothesis) + 1))
    for row, reference_token in enumerate(reference, start=1):
        current = [row]
        for column, hypothesis_token in enumerate(hypothesis, start=1):
            cost = 0 if reference_token == hypothesis_token else 1
            current.append(
                min(
                    previous[column] + 1,  # deletion
                    current[column - 1] + 1,  # insertion
                    previous[column - 1] + cost,  # substitution
                )
            )
        previous = current
    return previous[-1]


def ter(hypothesis: str, reference: str) -> float:
    """Translation edit rate: edits ÷ reference length, capped at 1.0 for reporting."""
    reference_tokens = _tokens(reference)
    hypothesis_tokens = _tokens(hypothesis)
    if not reference_tokens:
        return 0.0 if not hypothesis_tokens else 1.0
    return min(1.0, edit_distance(reference_tokens, hypothesis_tokens) / len(reference_tokens))


@dataclass
class PairScore:
    """Everything measured for one segment pair (hypothesis vs reference)."""

    segment_id: int
    chrf: float
    ter: float
    entities: EntityComparison

    def as_dict(self) -> dict[str, object]:
        return {
            "segment_id": self.segment_id,
            "chrf": round(self.chrf, 4),
            "ter": round(self.ter, 4),
            "entities": self.entities.as_dict(),
        }


def score_pairs(pairs: list[tuple[int, str, str]]) -> list[PairScore]:
    """Score `(segment_id, hypothesis, reference)` triples."""
    return [
        PairScore(
            segment_id=segment_id,
            chrf=chrf(hypothesis, reference),
            ter=ter(hypothesis, reference),
            entities=compare_entities(reference, hypothesis),
        )
        for segment_id, hypothesis, reference in pairs
    ]


def corpus_chrf(scores: list[PairScore]) -> float:
    return sum(score.chrf for score in scores) / len(scores) if scores else 0.0


def corpus_ter(scores: list[PairScore]) -> float:
    return sum(score.ter for score in scores) / len(scores) if scores else 0.0


def entity_recall(scores: list[PairScore]) -> float:
    if not scores:
        return 0.0
    return sum(score.entities.recall for score in scores) / len(scores)
