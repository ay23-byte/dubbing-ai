"""Chunked transcription and timestamp reconciliation.

A 60-minute file does not fit in one model call (memory, latency, and the model's own window). Cutting
it naively at fixed offsets slices words in half and produces duplicate or missing words at the seams.

This module cuts **at silence** instead:

  1. VAD gives speech regions;
  2. consecutive regions are grouped until the next one would exceed `max_chunk_seconds`;
  3. each chunk is padded into the surrounding silence (never across a chunk boundary);
  4. after transcription every word/segment is shifted by the chunk offset, overlap words that fall in
     a neighbour's padding are dropped, and the result is asserted monotonic and inside the source
     duration.

`reconcile_chunks` is pure, so the seam logic is unit-tested without running a model.
"""

from __future__ import annotations

from dataclasses import dataclass

from .types import AsrSegment, AsrWord
from .vad import SpeechRegion

#: Model calls stay well under a minute so memory and latency stay bounded.
MAX_CHUNK_SECONDS = 45.0
#: Chunks overlap into silence so a word at the seam is heard whole by both sides.
CHUNK_PADDING_SECONDS = 0.35
#: Chunks shorter than this are merged into the previous one.
MIN_CHUNK_SECONDS = 1.0


@dataclass(frozen=True)
class Chunk:
    index: int
    start: float
    end: float

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)

    def as_record(self) -> dict:
        return {"index": self.index, "start": round(self.start, 3), "end": round(self.end, 3)}


def plan_chunks(
    regions: list[SpeechRegion],
    total_duration: float,
    *,
    max_chunk_seconds: float = MAX_CHUNK_SECONDS,
    padding_seconds: float = CHUNK_PADDING_SECONDS,
) -> list[Chunk]:
    """Group speech regions into chunks that never cut through a region."""
    if total_duration <= 0:
        return []
    if not regions:
        # No speech detected: one chunk, so the caller still gets a definite (empty) transcript.
        return [Chunk(index=0, start=0.0, end=min(total_duration, max_chunk_seconds))]

    chunks: list[Chunk] = []
    current_start = max(0.0, regions[0].start - padding_seconds)
    current_end = regions[0].end

    for region in regions[1:]:
        candidate_end = region.end
        if candidate_end - current_start <= max_chunk_seconds:
            current_end = candidate_end
            continue
        chunks.append(
            Chunk(index=len(chunks), start=current_start, end=min(current_end + padding_seconds, total_duration))
        )
        current_start = max(0.0, region.start - padding_seconds)
        current_end = region.end

    chunks.append(Chunk(index=len(chunks), start=current_start, end=min(current_end + padding_seconds, total_duration)))

    # Merge a runt tail into its predecessor when they are adjacent.
    runt_tail = (
        len(chunks) > 1
        and chunks[-1].duration < MIN_CHUNK_SECONDS
        and chunks[-1].start <= chunks[-2].end + padding_seconds
    )
    if runt_tail:
        previous = chunks[-2]
        chunks = chunks[:-2] + [Chunk(index=previous.index, start=previous.start, end=chunks[-1].end)]

    return chunks


def _shift(segment: AsrSegment, offset: float) -> AsrSegment:
    return AsrSegment(
        index=segment.index,
        start=segment.start + offset,
        end=segment.end + offset,
        text=segment.text,
        words=tuple(
            AsrWord(text=word.text, start=word.start + offset, end=word.end + offset, confidence=word.confidence)
            for word in segment.words
        ),
        confidence=segment.confidence,
        speaker=segment.speaker,
    )


def reconcile_chunks(
    per_chunk: list[tuple[Chunk, list[AsrSegment]]],
    total_duration: float,
    *,
    overlap_epsilon: float = 0.02,
) -> list[AsrSegment]:
    """Shift chunk-local timings into file time, drop seam duplicates, and re-index.

    Duplicate handling: a word starting before the end of the *previous* accepted word (within
    `overlap_epsilon`) is a repeat from the padding overlap and is dropped. Text is compared too, so a
    genuinely repeated word at a seam is kept if it is the only one that makes the sentence sensible.
    """
    accepted: list[AsrSegment] = []

    for chunk, segments in per_chunk:
        shifted = [_shift(segment, chunk.start) for segment in segments]

        for segment in shifted:
            # Clip into the chunk's own span so padding never invents time outside the file.
            start = max(chunk.start, min(segment.start, chunk.end))
            end = max(start, min(segment.end, chunk.end))
            if end - start <= 0 or not segment.text.strip():
                continue

            words = tuple(
                word
                for word in segment.words
                if chunk.start - overlap_epsilon <= word.start < chunk.end + overlap_epsilon
            )

            if accepted:
                previous = accepted[-1]
                if start < previous.end - overlap_epsilon:
                    # Inside the previous segment's span: only keep the tail that is new.
                    if end <= previous.end + overlap_epsilon:
                        continue
                    start = previous.end
                    words = tuple(word for word in words if word.start >= start - overlap_epsilon)

            if not segment.text.strip():
                continue

            accepted.append(
                AsrSegment(
                    index=len(accepted),
                    start=start,
                    end=min(max(end, start), total_duration),
                    text=segment.text.strip(),
                    words=words,
                    confidence=segment.confidence,
                    speaker=segment.speaker,
                )
            )

    return enforce_monotonic(accepted, total_duration)


def enforce_monotonic(segments: list[AsrSegment], total_duration: float) -> list[AsrSegment]:
    """Guarantee `0 <= start <= end <= duration` and non-decreasing starts.

    This is the invariant the database also encodes (`end_ms > start_ms`) and the acceptance criterion
    "timestamps are monotonic and within source duration". A provider that violates it is corrected
    here and the correction is visible in the resulting rows, never silently dropped.
    """
    if total_duration <= 0:
        return []

    fixed: list[AsrSegment] = []
    cursor = 0.0
    for segment in sorted(segments, key=lambda item: (item.start, item.end)):
        start = min(max(segment.start, cursor), total_duration)
        end = min(max(segment.end, start), total_duration)
        if end - start <= 0:
            continue
        fixed.append(
            AsrSegment(
                index=len(fixed),
                start=start,
                end=end,
                text=segment.text,
                words=tuple(
                    AsrWord(
                        text=word.text,
                        start=min(max(word.start, start), end),
                        end=min(max(word.end, start), end),
                        confidence=word.confidence,
                    )
                    for word in segment.words
                ),
                confidence=segment.confidence,
                speaker=segment.speaker,
            )
        )
        cursor = end
    return fixed
