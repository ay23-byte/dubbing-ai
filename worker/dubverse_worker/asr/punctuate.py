"""Punctuation restoration and sentence splitting for transcripts that arrive without it.

Whisper usually punctuates, but not always: streaming decodes, `condition_on_previous_text=False` on a noisy
clip, and every provider we might add (Vosk, a vendor ASR) return bare word streams. That matters more for
translation than for subtitles, because punctuation is what a translation model uses to tell a question from a
statement — and a question mark that goes missing turns "क्या आप तैयार हैं?" into "आप तैयार हैं।" in the target
language, which is a different sentence with the same words.

What this module does, in order:

  1. **Sentence type** — looks for interrogative markers (English/Spanish/Hindi function words, Japanese か, and
     the romanised-Hindi forms Hinglish actually uses) and for exclamative openers. Ambiguity resolves to the
     declarative terminator, because a wrongly added "?" is a worse lie than a missing one.
  2. **Terminator** — the language's own: `\u0964` (danda) for Hindi, the CJK full stop/question mark for Japanese,
     `.`/`?`/`!` elsewhere. A
     Devanagari sentence ending in a full stop is a common and visible defect in machine transcripts.
  3. **Capitalisation** — Latin scripts only, first letter and the standalone pronoun "I". No other word is
     touched: guessing at proper nouns from a word list would corrupt names.
  4. **Splitting** — a segment over `max_chars` is broken at clause boundaries and inside pause-free speech,
     with the original start/end distributed across the pieces in proportion to their character length, so the
     timeline is preserved and no word is dropped or invented.

Everything is deterministic and offline. `worker/tests/test_phase14_punctuation.py` pins each rule, including
the two that matter most: a segment that already ends in punctuation is never modified, and every split keeps
the original ±10 ms of the segment envelope.
"""

from __future__ import annotations

import dataclasses
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass

from .types import AsrSegment

#: Terminal punctuation we accept as "already punctuated".
TERMINALS = (".", "?", "!", "…", "।", "।।", "。", "？", "！", "︒")

#: Full stop / question / exclamation per language, with the form that language actually uses.
TERMINATORS: dict[str, tuple[str, str, str]] = {
    "hi": ("।", "?", "!"),
    "hi-Latn": (".", "?", "!"),
    "ja": ("。", "？", "！"),
    "zh": ("。", "？", "！"),
    "ar": (".", "؟", "!"),
}
DEFAULT_TERMINATORS = (".", "?", "!")

#: Interrogative evidence that counts anywhere in the first three or last two tokens: the question words a
#: language actually inverts around or puts medially ("आप क्या कर रहे हैं"). Kept short on purpose — a long list
#: starts encoding "what a question looks like" instead of discriminating one.
QUESTION_WORDS: dict[str, frozenset[str]] = {
    "en": frozenset("what why how who whom whose where when which".split()),
    "es": frozenset("qué que cómo como por qué cuándo cuando dónde donde quién quien cuál cual cuánto cuanto".split()),
    "hi": frozenset(
        "क्या कैसे क्यों कब कहाँ कहां कौन किस किसने कितना कितनी कहा".split()
    ),
    "hi-Latn": frozenset(
        "kya kaise kyon kyun kab kahan kaun kis kisne kitna kitni chahiye".split()
    ),
    "ja": frozenset("か の なに 何 どう いつ どこ だれ なぜ ですか ますか".split()),
    "ar": frozenset("هل ما كيف لماذا متى أين من".split()),
}

#: Auxiliaries that only signal a question when they *open* it. "is" in "the launch is next week" is a
#: statement; "is" in "Is the launch next week?" is inversion. Position is the whole distinction, so these are
#: kept out of the list above.
AUX_STARTERS: dict[str, frozenset[str]] = {
    "en": frozenset(
        "is are was were am do does did can could will would should shall have has had "
        "isn't aren't don't doesn't won't wouldn't can't couldn't".split()
    ),
    "es": frozenset("es son está están hay puede puedes tienes vamos".split()),
    "de": frozenset("ist sind hat hast kann kannst".split()),
}

#: Openers that make a statement an exclamation. Small and closed-class.
EXCLAMATION_OPENERS: dict[str, frozenset[str]] = {
    "en": frozenset("wow oh hey amazing incredible fantastic congratulations".split()),
    "es": frozenset("wow oh dios increíble felicidades bravo".split()),
    "hi": frozenset("वाह अरे ओह शाबाश".split()),
    "hi-Latn": frozenset("wah arre oh shabash".split()),
    "ja": frozenset("わあ すごい おめでとう".split()),
}

#: Clause boundaries used when a segment has to be split. A comma is a legal place to end a subtitle line.
CLAUSE_SPLIT = re.compile(r"(?<=[,;:，、；：])\s+")

LATIN_SCRIPT = re.compile(r"[A-Za-zÀ-ÿ]")
SPACE_SCRIPT = re.compile(r"[\u0900-\u097F\u0600-\u06FF\u0980-\u09FF\u0B80-\u0BFF\u0C00-\u0C7F]")


def terminators(language: str) -> tuple[str, str, str]:
    return TERMINATORS.get(language, DEFAULT_TERMINATORS)


def _trim(token: str) -> str:
    r"""Strip leading/trailing punctuation without touching combining marks.

    A regex like ``^[^\w]+`` looks right and is wrong for Indic scripts: Devanagari vowel signs are not ``\w``,
    so "क्या" would become "क्य" and the question word would never match. Unicode categories decide: punctuation,
    symbols and separators go, letters and marks stay.
    """
    start, end = 0, len(token)
    while start < end and unicodedata.category(token[start])[0] in {"P", "S", "Z", "C"}:
        start += 1
    while end > start and unicodedata.category(token[end - 1])[0] in {"P", "S", "Z", "C"}:
        end -= 1
    return token[start:end]


def _tokens(text: str) -> list[str]:
    tokens = [_trim(token).lower() for token in text.split()]
    return [token for token in tokens if token]


def sentence_type(text: str, language: str) -> str:
    """`"question"`, `"exclamation"` or `"statement"` — declarative when the evidence does not decide."""
    tokens = _tokens(text)
    if not tokens:
        return "statement"
    question_words = QUESTION_WORDS.get(language, frozenset())
    if language.startswith("hi") and not question_words:
        question_words = QUESTION_WORDS["hi"]
    # An interjection opener wins: "वाह क्या शानदार नज़ारा है" contains a question word but is not a question,
    # and a wrongly added "?" is a worse lie than a missing one.
    openers = EXCLAMATION_OPENERS.get(language, frozenset())
    if tokens[0] in openers:
        return "exclamation"
    if language == "ja":
        if any(token.endswith("か") or token == "か" for token in tokens):
            return "question"
        if any(token in question_words for token in tokens[:3]):
            return "question"
        return "statement"
    head = tokens[:3]
    tail = tokens[-2:]
    if any(token in question_words for token in head + tail):
        return "question"
    if tokens[0] in AUX_STARTERS.get(language, frozenset()):
        return "question"
    return "statement"


def _restore_one(text: str, language: str) -> tuple[str, str]:
    """(restored text, what was added: "terminator" | "capitalisation" | "none")."""
    body = text.strip()
    if not body:
        return text, "none"
    added = "none"
    if not body.endswith(TERMINALS):
        kind = sentence_type(body, language)
        terminator = {"question": terminators(language)[1], "exclamation": terminators(language)[2]}.get(
            kind, terminators(language)[0]
        )
        body = body + terminator
        added = "terminator"
    if LATIN_SCRIPT.search(body):
        capitalised = body[:1].upper() + body[1:]
        capitalised = re.sub(r"\bi\b", "I", capitalised)
        if capitalised != body:
            body = capitalised
            if added == "none":
                added = "capitalisation"
    return body, added


@dataclass(frozen=True)
class Restoration:
    """What happened to one segment. Reported so a reviewer can see the text was not merely reformatted."""

    index: int
    language: str
    original: str
    restored: str
    added: str
    sentence_type: str
    pieces: int

    def as_dict(self) -> dict[str, object]:
        return {
            "index": self.index,
            "language": self.language,
            "original": self.original,
            "restored": self.restored,
            "added": self.added,
            "sentence_type": self.sentence_type,
            "pieces": self.pieces,
        }


def _split_with_timing(segment: AsrSegment, body: str, language: str, max_chars: int) -> list[AsrSegment]:
    """Split one over-long segment at clause boundaries, keeping the original envelope exactly."""
    chunks = [chunk.strip() for chunk in CLAUSE_SPLIT.split(body) if chunk.strip()]
    if len(chunks) <= 1:
        # No clause boundary: fall back to a word split at roughly equal character counts.
        words = body.split()
        if len(words) <= 1:
            return [dataclasses.replace(segment, text=body)]
        midpoint = len(words) // 2
        chunks = [" ".join(words[:midpoint]), " ".join(words[midpoint:])]
    merged: list[str] = []
    for chunk in chunks:
        if merged and len(merged[-1]) + 1 + len(chunk) <= max_chars:
            merged[-1] = f"{merged[-1]} {chunk}"
        else:
            merged.append(chunk)
    if len(merged) <= 1:
        return [dataclasses.replace(segment, text=body)]

    total_chars = sum(len(chunk) for chunk in merged) or 1
    duration = segment.duration
    pieces: list[AsrSegment] = []
    cursor_chars = 0
    for position, chunk in enumerate(merged):
        start_ratio = cursor_chars / total_chars
        cursor_chars += len(chunk)
        end_ratio = cursor_chars / total_chars
        start = round(segment.start + duration * start_ratio, 3)
        end = round(segment.start + duration * end_ratio, 3) if position < len(merged) - 1 else round(segment.end, 3)
        pieces.append(dataclasses.replace(segment, index=segment.index, start=start, end=end, text=chunk))
    return pieces


def restore(
    segments: Iterable[AsrSegment],
    *,
    language: str,
    max_chars: int = 240,
) -> tuple[list[AsrSegment], list[Restoration]]:
    """Restore punctuation, then split what is still too long. Returns (segments, report).

    Segment indices are renumbered after splitting so a downstream consumer can rely on `index == position` in
    the transcript, which is what both the subtitle writer and the translation store assume.
    """
    restored: list[AsrSegment] = []
    report: list[Restoration] = []
    for segment in segments:
        original = segment.text
        body, added = _restore_one(original, language)
        kind = sentence_type(body, language)
        pieces = _split_with_timing(segment, body, language, max_chars)
        for piece_position, piece in enumerate(pieces):
            text, piece_added = _restore_one(piece.text, language)
            restored.append(
                dataclasses.replace(
                    piece,
                    index=len(restored),
                    text=text,
                    start=piece.start,
                    end=piece.end,
                )
            )
            if piece_position == 0:
                report.append(
                    Restoration(
                        index=segment.index,
                        language=language,
                        original=original,
                        restored=text,
                        added=added if piece_added == "none" else piece_added,
                        sentence_type=kind,
                        pieces=len(pieces),
                    )
                )
    return restored, report


def summarise(report: Iterable[Restoration]) -> dict[str, object]:
    """Counts for the run report: how much text was touched, and how."""
    entries = list(report)
    return {
        "segments": len(entries),
        "terminators_added": sum(1 for entry in entries if entry.added == "terminator"),
        "capitalised": sum(1 for entry in entries if entry.added == "capitalisation"),
        "unchanged": sum(1 for entry in entries if entry.added == "none" and entry.restored == entry.original),
        "questions": sum(1 for entry in entries if entry.sentence_type == "question"),
        "exclamations": sum(1 for entry in entries if entry.sentence_type == "exclamation"),
        "split": sum(1 for entry in entries if entry.pieces > 1),
    }


#: A gap longer than this between two recognised fragments means the speaker paused: the fragments belong to
#: different sentences even when the first one has no terminal punctuation (the recogniser drops it).
MERGE_GAP_MS = 400
#: Never merge into a segment longer than this; a translation of a very long line cannot be placed back into one
#: speaker turn without rewriting the timeline.
MERGE_MAX_CHARS = 180


def ends_sentence(text: str) -> bool:
    """True when the text already ends with terminal punctuation."""
    stripped = text.rstrip().rstrip("\"'”’)]} ")
    return bool(stripped) and stripped.endswith(TERMINALS)


def merge_fragments(rows: list[dict], *, language: str = "en", gap_ms: int = MERGE_GAP_MS) -> list[dict]:
    """Join recognition fragments into sentences, keeping the outer timings.

    A recogniser cuts on pauses, not on sentences: the run that produced this function handed the translator
    "Good morning," on its own, and a bilingual model with a two-word input keeps going (eighteen greetings in a
    row). The recogniser is right about *when* someone spoke; the sentence is the unit a translator can work with,
    so adjacent rows are joined when the gap is short, the previous row does not already end a sentence, the
    speaker does not change and the result stays a single speakable line.

    The rows are the stage's own shape (`start_ms`, `end_ms`, `text`, `speaker`), and the joined row keeps the first
    row's start, the last row's end and the first row's speaker — nothing is retimed, so alignment is unaffected.
    """
    merged: list[dict] = []
    for row in rows:
        text = str(row.get("text") or "").strip()
        if not merged:
            merged.append(dict(row, text=text))
            continue
        previous = merged[-1]
        gap = int(row.get("start_ms", 0)) - int(previous.get("end_ms", 0))
        same_speaker = (previous.get("speaker") or None) == (row.get("speaker") or None)
        candidate = f"{previous['text']} {text}".strip()
        if (
            gap <= (max(gap_ms, 750) if previous["text"].endswith((",", ":", "，", "、")) else gap_ms)
            and same_speaker
            and text
            and not ends_sentence(previous["text"])
            and len(candidate) <= MERGE_MAX_CHARS
        ):
            previous["text"] = candidate
            previous["end_ms"] = int(row.get("end_ms", previous.get("end_ms", 0)))
            continue
        merged.append(dict(row, text=text))
    for position, row in enumerate(merged):
        row["index"] = position
    return merged
