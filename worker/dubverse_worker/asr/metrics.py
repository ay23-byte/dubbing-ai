"""WER and CER, computed against real reference transcripts.

Definitions used here (stated so the numbers in `docs/phase03/` can be checked):

  * normalisation: lower-case, punctuation removed, whitespace collapsed. For scripts written without
    spaces (Japanese, Chinese) the unit is the character and CER is the primary metric — a WER computed
    on space-separated "words" would be meaningless there.
  * WER = (S + D + I) / N, where N is the number of reference units.
  * CER is the same formula over characters, ignoring spaces.
  * edits come from a full Levenshtein alignment with backtrace, so the reported S/D/I counts are the
    ones the distance was made of, not an estimate.

Hinglish is handled explicitly: romanised Hindi has no orthography to normalise towards, so
`language="hi-Latn"` measures at the word level, and `hinglish_note()` records the caveat in the
artifact. Metric choice is data, not opinion.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

#: Scripts where the character, not the space-delimited token, is the unit of meaning.
CHARACTER_LANGUAGES = ("ja", "zh", "yue", "th", "lo", "my", "km")

PUNCTUATION = re.compile(r"[^\w\s\u0900-\u097F\u3040-\u30FF\u4E00-\u9FFF']", re.UNICODE)
WHITESPACE = re.compile(r"\s+")


def normalise_text(text: str, *, language: str = "en") -> str:
    """Lower-case, strip punctuation, collapse whitespace; keep scripts intact."""
    folded = unicodedata.normalize("NFKC", text).lower()
    stripped = PUNCTUATION.sub(" ", folded)
    stripped = stripped.replace("'", "")
    return WHITESPACE.sub(" ", stripped).strip()


def units(text: str, *, language: str = "en") -> list[str]:
    """Tokenise into the metric's unit: words for spaced scripts, characters otherwise."""
    normalized = normalise_text(text, language=language)
    if language.split("-")[0] in CHARACTER_LANGUAGES:
        return [character for character in normalized if not character.isspace()]
    return [token for token in normalized.split(" ") if token]


@dataclass(frozen=True)
class EditCounts:
    substitutions: int
    deletions: int
    insertions: int
    reference_units: int
    hypothesis_units: int

    @property
    def edits(self) -> int:
        return self.substitutions + self.deletions + self.insertions

    @property
    def error_rate(self) -> float:
        if self.reference_units == 0:
            return 0.0 if self.hypothesis_units == 0 else 1.0
        return self.edits / self.reference_units

    def as_record(self) -> dict:
        return {
            "substitutions": self.substitutions,
            "deletions": self.deletions,
            "insertions": self.insertions,
            "reference_units": self.reference_units,
            "hypothesis_units": self.hypothesis_units,
            "edits": self.edits,
            "rate": round(self.error_rate, 4),
        }


def align(reference: list[str], hypothesis: list[str]) -> EditCounts:
    """Levenshtein alignment with backtrace, returning S/D/I counts."""
    n, m = len(reference), len(hypothesis)
    costs = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        costs[i][0] = i
    for j in range(1, m + 1):
        costs[0][j] = j

    for i in range(1, n + 1):
        for j in range(1, m + 1):
            substitute = costs[i - 1][j - 1] + (0 if reference[i - 1] == hypothesis[j - 1] else 1)
            costs[i][j] = min(substitute, costs[i - 1][j] + 1, costs[i][j - 1] + 1)

    substitutions = deletions = insertions = 0
    i, j = n, m
    while i > 0 or j > 0:
        if i > 0 and j > 0 and costs[i][j] == costs[i - 1][j - 1] + (0 if reference[i - 1] == hypothesis[j - 1] else 1):
            if reference[i - 1] != hypothesis[j - 1]:
                substitutions += 1
            i, j = i - 1, j - 1
        elif i > 0 and costs[i][j] == costs[i - 1][j] + 1:
            deletions += 1
            i -= 1
        else:
            insertions += 1
            j -= 1

    return EditCounts(
        substitutions=substitutions,
        deletions=deletions,
        insertions=insertions,
        reference_units=n,
        hypothesis_units=m,
    )


@dataclass(frozen=True)
class TextScore:
    language: str
    wer: float
    cer: float
    word_counts: EditCounts
    char_counts: EditCounts
    reference: str
    hypothesis: str

    def as_record(self) -> dict:
        return {
            "language": self.language,
            "wer": round(self.wer, 4),
            "cer": round(self.cer, 4),
            "words": self.word_counts.as_record(),
            "characters": self.char_counts.as_record(),
            "reference_chars": len(self.reference),
            "hypothesis_chars": len(self.hypothesis),
        }


def score_transcript(reference: str, hypothesis: str, *, language: str = "en") -> TextScore:
    """WER and CER for one recording. Both are always reported, with the primary metric noted."""
    word_reference = units(reference, language=language)
    word_hypothesis = units(hypothesis, language=language)
    char_reference = [c for c in normalise_text(reference, language=language) if not c.isspace()]
    char_hypothesis = [c for c in normalise_text(hypothesis, language=language) if not c.isspace()]

    word_counts = align(word_reference, word_hypothesis)
    char_counts = align(char_reference, char_hypothesis)

    return TextScore(
        language=language,
        wer=word_counts.error_rate,
        cer=char_counts.error_rate,
        word_counts=word_counts,
        char_counts=char_counts,
        reference=reference,
        hypothesis=hypothesis,
    )


def primary_metric(language: str) -> str:
    return "cer" if language.split("-")[0] in CHARACTER_LANGUAGES else "wer"


def hinglish_note(language: str) -> str | None:
    if language.lower() in {"hinglish", "hi-latn"}:
        return (
            "Romanised Hindi has no canonical orthography: the same utterance has many accepted "
            "spellings, so WER here over-states errors (e.g. 'nahi'/'nahin', 'dost'/'dhost'). "
            "Read the CER and the sample alignment alongside the WER; neither is a verdict on quality."
        )
    return None
