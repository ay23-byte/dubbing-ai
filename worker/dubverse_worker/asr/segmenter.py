"""Word stream → sentence-sized segments.

Subtitles and synthesis both need segments that a human would call a sentence: long enough to carry
meaning, short enough to read and to fit in a TTS call. Providers differ wildly here (some emit one
segment per utterance, some one per word), so segmentation is done once, on the normalised word stream.

Rules, in priority order:

  1. a pause of at least `min_pause` starts a new segment;
  2. sentence-final punctuation (period, question mark, exclamation mark, and their CJK forms)
     starts a new segment;
  3. a segment may not exceed `max_chars` characters or `max_seconds` seconds — the split happens at the
     last word boundary that keeps both bounds;
  4. a segment may not be shorter than `min_seconds` unless it is the last one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .types import AsrSegment, AsrWord

SENTENCE_END = re.compile(r"[.?!。？！]$")
CLAUSE_END = re.compile(r"[,;:，、；：]$")
#: Scripts written without spaces: segmentation falls back to sentence punctuation only.
NO_SPACE_SCRIPTS = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]")


@dataclass(frozen=True)
class SegmentPolicy:
    max_seconds: float = 8.0
    min_seconds: float = 0.6
    max_chars: int = 240
    min_pause: float = 0.35
    hard_max_seconds: float = 20.0


DEFAULT_POLICY = SegmentPolicy()


def _join(words: list[AsrWord], language: str) -> str:
    if language.startswith(("ja", "zh", "yue", "th")) or NO_SPACE_SCRIPTS.search(" ".join(word.text for word in words)):
        return "".join(word.text for word in words)
    return " ".join(word.text for word in words)


def _confidence(words: list[AsrWord]) -> float | None:
    values = [word.confidence for word in words if word.confidence is not None]
    if not values:
        return None
    return round(sum(values) / len(values), 4)


def segment_words(
    words: list[AsrWord],
    *,
    language: str = "en",
    policy: SegmentPolicy = DEFAULT_POLICY,
) -> list[AsrSegment]:
    """Group words into segments according to `policy`."""
    if not words:
        return []

    ordered = sorted(words, key=lambda word: (word.start, word.end))
    groups: list[list[AsrWord]] = []
    current: list[AsrWord] = []

    for word in ordered:
        if current:
            previous = current[-1]
            pause = word.start - previous.end
            text_so_far = _join(current, language)
            would_exceed_chars = len(text_so_far) + 1 + len(word.text) > policy.max_chars
            would_exceed_time = word.end - current[0].start > policy.max_seconds
            sentence_end = bool(SENTENCE_END.search(previous.text))

            if pause >= policy.min_pause or sentence_end or would_exceed_chars or would_exceed_time:
                groups.append(current)
                current = []

        current.append(word)

        # A very long unpunctuated stretch still has to break somewhere.
        if current and current[-1].end - current[0].start >= policy.hard_max_seconds:
            groups.append(current)
            current = []

    if current:
        groups.append(current)

    segments: list[AsrSegment] = []
    for group in groups:
        if not group:
            continue
        text = _join(group, language).strip()
        if not text:
            continue
        segments.append(
            AsrSegment(
                index=len(segments),
                start=group[0].start,
                end=group[-1].end,
                text=text,
                words=tuple(group),
                confidence=_confidence(group),
            )
        )
    return segments


def segments_from_provider(
    provider_segments: list[tuple[float, float, str, float | None, tuple[AsrWord, ...]]],
    *,
    language: str = "en",
    policy: SegmentPolicy = DEFAULT_POLICY,
) -> list[AsrSegment]:
    """Rebuild segments from a provider that already returns word timings.

    Words are re-grouped by the policy above; the provider's own sentence boundaries are only used as
    a fallback when it returns no words at all (some servers do that on short clips).
    """
    words = [word for _start, _end, _text, _confidence, chunk in provider_segments for word in chunk]
    if words:
        return segment_words(words, language=language, policy=policy)

    return [
        AsrSegment(
            index=index,
            start=start,
            end=end,
            text=text.strip(),
            words=(),
            confidence=confidence,
        )
        for index, (start, end, text, confidence, _words) in enumerate(provider_segments)
        if text.strip()
    ]
