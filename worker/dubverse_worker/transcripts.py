"""Persisting genuine transcript segments.

The rule this module enforces: a row in `transcript_segments` must be traceable to a transcription run
that actually happened. So a write is always two things in one transaction —

  1. an insert into `transcription_runs` recording provider, model, language, chunking, timing and the
     real-time factor (or the failure code when the run produced nothing);
  2. the replacement of the project's segments with the run's segments.

Replacement, not append: re-running ASR must not leave the previous hypothesis behind for the UI to
mix with the new one. `delete` then `insert` inside one transaction does that atomically.

Speaker labels are written to `speakers` (label only, `SPK_n`) and referenced by `speaker_id`; the
label is duplicated on the segment for convenience, but nothing anywhere claims who the person is.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Protocol

from .asr.transcribe import TranscriptionReport
from .errors import WorkerError


class TranscriptStoreError(WorkerError):
    code = "TRANSCRIPT_STORE_FAILED"


INSERT_RUN_SQL = """
INSERT INTO transcription_runs (
    project_id, status, provider, model, language, language_probability,
    chunks, segment_count, word_count, duration_ms, wall_ms, realtime_factor,
    vad_detector, speech_ms, silent_ratio, error_code, error_message, created_at
) VALUES (
    %(project_id)s, %(status)s, %(provider)s, %(model)s, %(language)s, %(language_probability)s,
    %(chunks)s, %(segment_count)s, %(word_count)s, %(duration_ms)s, %(wall_ms)s, %(realtime_factor)s,
    %(vad_detector)s, %(speech_ms)s, %(silent_ratio)s, %(error_code)s, %(error_message)s, now()
)
RETURNING id;
"""

DELETE_SEGMENTS_SQL = "DELETE FROM transcript_segments WHERE project_id = %(project_id)s;"

UPSERT_SPEAKER_SQL = """
INSERT INTO speakers (project_id, label, detected_language)
VALUES (%(project_id)s, %(label)s, %(language)s)
ON CONFLICT (project_id, label) DO UPDATE SET detected_language = EXCLUDED.detected_language
RETURNING id;
"""

INSERT_SEGMENT_SQL = """
INSERT INTO transcript_segments (
    project_id, speaker_id, speaker_label, sequence, start_ms, end_ms, text, language,
    confidence, words, source, asr_provider, asr_model, language_probability, created_at, updated_at
) VALUES (
    %(project_id)s, %(speaker_id)s, %(speaker_label)s, %(sequence)s, %(start_ms)s, %(end_ms)s, %(text)s,
    %(language)s, %(confidence)s, %(words)s::jsonb, 'asr', %(provider)s, %(model)s,
    %(language_probability)s, now(), now()
)
RETURNING id;
"""


@dataclass(frozen=True)
class WrittenTranscript:
    run_id: int
    segments: int
    speakers: int
    language: str

    def as_record(self) -> dict:
        return {
            "transcription_run_id": self.run_id,
            "segments": self.segments,
            "speakers": self.speakers,
            "language": self.language,
        }


class Connection(Protocol):  # pragma: no cover - structural typing only
    def cursor(self): ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...


def _ms(seconds: float) -> int:
    return int(round(seconds * 1000))


class TranscriptStore:
    """Transactional writer for transcription runs and their segments."""

    def __init__(self, connect) -> None:
        """`connect` is a zero-argument callable returning a DB-API connection (psycopg.connect)."""
        self._connect = connect

    def write(self, project_id: int, report: TranscriptionReport) -> WrittenTranscript:
        result = report.result
        for segment in result.segments:
            if segment.text.strip() == "":
                raise TranscriptStoreError(
                    "refusing to write a segment with no text", details={"code": "TRANSCRIPT_EMPTY_SEGMENT"}
                )
            if _ms(segment.end) <= _ms(segment.start):
                raise TranscriptStoreError(
                    "refusing to write a segment with no duration",
                    details={"code": "TRANSCRIPT_ZERO_LENGTH_SEGMENT"},
                )

        rows = [
            {
                "sequence": index,
                "start_ms": _ms(segment.start),
                # Sub-millisecond segments are rounded up to 1 ms so the database constraint holds.
                "end_ms": max(_ms(segment.end), _ms(segment.start) + 1),
                "text": segment.text,
                "speaker_label": segment.speaker,
                "confidence": segment.confidence,
                "words": json.dumps([word.as_record() for word in segment.words]),
            }
            for index, segment in enumerate(result.segments)
        ]
        # The database constraint and the pipeline agree: a segment must have positive length.
        for row in rows:
            if row["text"].strip() == "" or row["end_ms"] <= row["start_ms"]:
                raise TranscriptStoreError(
                    "refusing to write a segment with no text or no duration",
                    details={"sequence": row["sequence"]},
                )

        connection = self._connect()
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    INSERT_RUN_SQL,
                    {
                        "project_id": project_id,
                        "status": "succeeded" if rows else "empty",
                        "provider": result.provider,
                        "model": result.model,
                        "language": result.language,
                        "language_probability": result.language_probability,
                        "chunks": result.chunks,
                        "segment_count": len(rows),
                        "word_count": sum(len(segment.words) for segment in result.segments),
                        "duration_ms": _ms(result.duration_seconds),
                        "wall_ms": _ms(report.realtime_factor * 1000),
                        "realtime_factor": round(report.realtime_factor, 4),
                        "vad_detector": report.vad_detector,
                        "speech_ms": _ms(report.speech_seconds),
                        "silent_ratio": round(report.silent_ratio, 4),
                        "error_code": None,
                        "error_message": None,
                    },
                )
                run_id = int(cursor.fetchone()[0])

                speaker_ids: dict[str, Any] = {}
                for label in sorted({row["speaker_label"] for row in rows if row["speaker_label"]}):
                    cursor.execute(
                        UPSERT_SPEAKER_SQL,
                        {"project_id": project_id, "label": label, "language": result.language},
                    )
                    speaker_ids[label] = cursor.fetchone()[0]

                cursor.execute(DELETE_SEGMENTS_SQL, {"project_id": project_id})
                for row in rows:
                    cursor.execute(
                        INSERT_SEGMENT_SQL,
                        {
                            "project_id": project_id,
                            "speaker_id": speaker_ids.get(row["speaker_label"]) if row["speaker_label"] else None,
                            "speaker_label": row["speaker_label"],
                            "sequence": row["sequence"],
                            "start_ms": row["start_ms"],
                            "end_ms": row["end_ms"],
                            "text": row["text"],
                            "language": result.language,
                            "confidence": row["confidence"],
                            "words": row["words"],
                            "provider": result.provider,
                            "model": result.model,
                            "language_probability": result.language_probability,
                        },
                    )
            connection.commit()
        except Exception as error:
            connection.rollback()
            raise TranscriptStoreError(
                f"the transcript could not be stored: {error}",
                details={"project_id": project_id},
            ) from error
        finally:
            close = getattr(connection, "close", None)
            if callable(close):
                close()

        return WrittenTranscript(
            run_id=run_id,
            segments=len(rows),
            speakers=len(speaker_ids),
            language=result.language,
        )

    def record_failure(self, project_id: int, *, code: str, message: str, provider: str | None = None) -> int:
        """Record a failed run so the UI can explain *why* there is no transcript."""
        connection = self._connect()
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    INSERT_RUN_SQL,
                    {
                        "project_id": project_id,
                        "status": "failed",
                        "provider": provider,
                        "model": None,
                        "language": None,
                        "language_probability": None,
                        "chunks": 0,
                        "segment_count": 0,
                        "word_count": 0,
                        "duration_ms": None,
                        "wall_ms": None,
                        "realtime_factor": None,
                        "vad_detector": None,
                        "speech_ms": None,
                        "silent_ratio": None,
                        "error_code": code,
                        "error_message": message[:2000],
                    },
                )
                run_id = int(cursor.fetchone()[0])
            connection.commit()
            return run_id
        finally:
            close = getattr(connection, "close", None)
            if callable(close):
                close()


def connect_from_dsn(dsn: str):
    """Lazily import psycopg so the rest of the module works without it installed."""
    import psycopg

    return psycopg.connect(dsn, autocommit=False)
