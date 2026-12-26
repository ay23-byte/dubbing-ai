"""Persisting translation runs, translated segments and the quality report behind them.

The rules this module enforces:

* **A translated row is attributable.** Every row carries the run it came from, the provider, the model,
  the tone, the prompt version and a hash of the exact source text it was translated from. If the
  transcript is later corrected, the hash no longer matches and the row is visibly stale rather than
  silently wrong (`stale_segments()`).
* **A flagged row is flagged.** `status='flagged'` requires a non-empty `flags` array — enforced by a
  database constraint, not by convention. There is no state in which a translation is uncertain and says
  it is fine.
* **An empty translation is a failure, not a blank.** `status` becomes `missing`/`rejected` and the text
  stays empty; nothing is invented to fill it.
* **Selective regeneration touches only what it was asked to touch.** `replace_segments()` updates the
  named rows (via `ON CONFLICT (transcript_segment_id, language)`) and leaves every other row — including
  a human edit — byte-identical.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from .errors import WorkerError
from .mt.pipeline import TranslationOutcome
from .mt.types import LengthDecision, TranslatedSegment, TranslationSegment


class TranslationStoreError(WorkerError):
    code = "TRANSLATION_STORE_FAILED"


INSERT_RUN_SQL = """
INSERT INTO translation_runs (
    project_id, status, source_language, target_language, tone, provider, model, prompt_version,
    glossary_id, segment_count, translated_count, flagged_count, error_count, batches,
    chars_in, chars_out, input_tokens, output_tokens, requests, retries, latency_ms,
    cost_usd, cost_status, price, quality, attempts, error_code, error_message, created_at, completed_at
) VALUES (
    %(project_id)s, %(status)s, %(source_language)s, %(target_language)s, %(tone)s, %(provider)s,
    %(model)s, %(prompt_version)s, %(glossary_id)s, %(segment_count)s, %(translated_count)s,
    %(flagged_count)s, %(error_count)s, %(batches)s, %(chars_in)s, %(chars_out)s, %(input_tokens)s,
    %(output_tokens)s, %(requests)s, %(retries)s, %(latency_ms)s, %(cost_usd)s, %(cost_status)s,
    %(price)s::jsonb, %(quality)s::jsonb, %(attempts)s::jsonb, %(error_code)s, %(error_message)s,
    now(), now()
)
RETURNING id;
"""

FINISH_RUN_SQL = """
UPDATE translation_runs SET status = %(status)s, completed_at = now() WHERE id = %(run_id)s;
"""

DELETE_LANGUAGE_SQL = """
DELETE FROM translation_segments WHERE project_id = %(project_id)s AND language = %(language)s;
"""

INSERT_SEGMENT_SQL = """
INSERT INTO translation_segments (
    project_id, transcript_segment_id, language, text, model, run_id, provider, tone, prompt_version,
    source_hash, speaker_label, status, flags, qa, confidence, length, transliteration, pronunciation,
    edit_count, created_at, updated_at
) VALUES (
    %(project_id)s, %(transcript_segment_id)s, %(language)s, %(text)s, %(model)s, %(run_id)s,
    %(provider)s, %(tone)s, %(prompt_version)s, %(source_hash)s, %(speaker_label)s, %(status)s,
    %(flags)s::jsonb, %(qa)s::jsonb, %(confidence)s, %(length)s::jsonb, %(transliteration)s,
    %(pronunciation)s, 0, now(), now()
)
ON CONFLICT (transcript_segment_id, language) DO UPDATE SET
    text = EXCLUDED.text,
    model = EXCLUDED.model,
    run_id = EXCLUDED.run_id,
    provider = EXCLUDED.provider,
    tone = EXCLUDED.tone,
    prompt_version = EXCLUDED.prompt_version,
    source_hash = EXCLUDED.source_hash,
    speaker_label = EXCLUDED.speaker_label,
    status = EXCLUDED.status,
    flags = EXCLUDED.flags,
    qa = EXCLUDED.qa,
    confidence = EXCLUDED.confidence,
    length = EXCLUDED.length,
    transliteration = EXCLUDED.transliteration,
    pronunciation = EXCLUDED.pronunciation,
    edited_at = null,
    updated_at = now();
"""

LOAD_SEGMENTS_SQL = """
SELECT ts.id, ts.sequence, ts.start_ms, ts.end_ms, ts.text, ts.language, ts.speaker_label
  FROM transcript_segments ts
 WHERE ts.project_id = %(project_id)s
 ORDER BY ts.sequence;
"""

LOAD_TRANSLATIONS_SQL = """
SELECT tr.id, tr.transcript_segment_id, tr.language, tr.text, tr.status, tr.flags, tr.qa,
       tr.provider, tr.model, tr.tone, tr.prompt_version, tr.source_hash, tr.transliteration,
       tr.edit_count, tr.edited_at, ts.sequence, ts.start_ms, ts.end_ms, ts.text AS source_text,
       ts.speaker_label
  FROM translation_segments tr
  JOIN transcript_segments ts ON ts.id = tr.transcript_segment_id
 WHERE tr.project_id = %(project_id)s AND tr.language = %(language)s
 ORDER BY ts.sequence;
"""

LOAD_GLOSSARY_SQL = """
SELECT id, name, source_language, target_language, terms, version
  FROM glossaries
 WHERE workspace_id = %(workspace_id)s
   AND source_language = %(source_language)s
   AND target_language = %(target_language)s
 ORDER BY version DESC
 LIMIT 1;
"""

LOAD_GLOSSARY_BY_ID_SQL = """
SELECT id, name, source_language, target_language, terms, version
  FROM glossaries
 WHERE id = %(glossary_id)s
 LIMIT 1;
"""


def _glossary_from_row(row: Mapping[str, Any]):
    """Build a validated glossary from a `glossaries` row, or None when it holds no usable terms."""
    from .mt.glossary import Glossary, GlossaryTerm

    entries = row["terms"] if isinstance(row["terms"], list) else []
    terms = tuple(
        GlossaryTerm(
            source=str(entry.get("source") or ""),
            target=(str(entry["target"]) if entry.get("target") else None),
            do_not_translate=bool(entry.get("do_not_translate")),
            case_sensitive=bool(entry.get("case_sensitive")),
            note=(str(entry["note"]) if entry.get("note") else None),
        )
        for entry in entries
    )
    if not terms:
        return None
    return Glossary(
        name=row["name"],
        source_language=row["source_language"],
        target_language=row["target_language"],
        terms=terms,
        version=int(row["version"]),
        id=int(row["id"]),
    )


@dataclass(frozen=True)
class WrittenTranslation:
    run_id: int
    segments: int
    flagged: int
    status: str
    language: str = ""
    missing: int = 0

    def as_record(self) -> dict[str, Any]:
        return {
            "translation_run_id": self.run_id,
            "language": self.language,
            "segments": self.segments,
            "flagged": self.flagged,
            "missing": self.missing,
            "status": self.status,
        }


class Connection(Protocol):  # pragma: no cover - structural typing only
    def cursor(self): ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...


def _run_status(outcome: TranslationOutcome) -> str:
    return {"passed": "succeeded", "flagged": "flagged", "failed": "failed"}.get(outcome.report.status, "failed")


def _row_status(segment: TranslatedSegment) -> str:
    if not segment.text.strip():
        return "missing" if any(flag.startswith("missing") for flag in segment.flags) else "rejected"
    if segment.status == "edited":
        return "edited"
    return "flagged" if segment.flags else "machine"


def _segment_row(
    project_id: int, run_id: int, segment: TranslatedSegment, outcome: TranslationOutcome
) -> dict[str, Any]:
    status = _row_status(segment)
    flags = list(segment.flags)
    if status == "flagged" and not flags:  # cannot happen through the pipeline; never a silent DB error
        status = "machine"
    return {
        "project_id": project_id,
        "transcript_segment_id": segment.segment_id,
        "language": outcome.target_language,
        "text": segment.text,
        "model": segment.model,
        "run_id": run_id,
        "provider": segment.provider,
        "tone": segment.tone,
        "prompt_version": segment.prompt_version,
        "source_hash": segment.source_hash,
        "speaker_label": segment.speaker_label,
        "status": status,
        "flags": json.dumps(flags),
        "qa": json.dumps({"detail": segment.qa, "run_status": outcome.report.status}),
        "confidence": segment.confidence,
        "length": json.dumps(segment.length.as_dict()) if segment.length else None,
        "transliteration": segment.transliteration,
        "pronunciation": segment.pronunciation,
    }


class TranslationStore:
    """Transactional writer/reader for translation runs and their segments."""

    def __init__(self, connect) -> None:
        """`connect` is a zero-argument callable returning a DB-API connection (psycopg.connect)."""
        self._connect = connect

    # ------------------------------------------------------------------ read
    def load_transcript(self, project_id: int) -> list[TranslationSegment]:
        rows = self._fetch(LOAD_SEGMENTS_SQL, {"project_id": project_id})
        return [
            TranslationSegment(
                segment_id=int(row["id"]),
                sequence=int(row["sequence"]),
                start_ms=int(row["start_ms"]),
                end_ms=int(row["end_ms"]),
                source_text=row["text"],
                source_language=row["language"],
                speaker_label=row["speaker_label"],
            )
            for row in rows
        ]

    def load_existing(self, project_id: int, language: str) -> list[dict[str, Any]]:
        return self._fetch(LOAD_TRANSLATIONS_SQL, {"project_id": project_id, "language": language})

    def load_glossary_by_id(self, glossary_id: int, *, source_language: str, target_language: str):
        """Fetch one glossary by id. The pair must match, or the run would apply the wrong terms."""
        rows = self._fetch(LOAD_GLOSSARY_BY_ID_SQL, {"glossary_id": glossary_id})
        if not rows:
            raise TranslationStoreError(
                f"glossary {glossary_id} does not exist",
                details={"code": "TRANSLATION_GLOSSARY_NOT_FOUND", "glossary_id": glossary_id},
            )
        row = rows[0]
        if (row["source_language"], row["target_language"]) != (source_language, target_language):
            raise TranslationStoreError(
                f"glossary {glossary_id} is for {row['source_language']} -> {row['target_language']}, "
                f"not {source_language} -> {target_language}",
                details={"code": "TRANSLATION_GLOSSARY_PAIR_MISMATCH", "glossary_id": glossary_id},
            )
        return _glossary_from_row(row)

    def load_glossary(self, workspace_id: str, *, source_language: str, target_language: str):
        rows = self._fetch(
            LOAD_GLOSSARY_SQL,
            {
                "workspace_id": workspace_id,
                "source_language": source_language,
                "target_language": target_language,
            },
        )
        return _glossary_from_row(rows[0]) if rows else None

    # ------------------------------------------------------------------ write
    def write_run(
        self,
        project_id: int,
        outcome: TranslationOutcome,
        *,
        glossary_id: int | None = None,
    ) -> WrittenTranslation:
        """Record the run and replace this language's segments with the run's output."""
        return self._write(
            project_id,
            _run_row(project_id, outcome, glossary_id=glossary_id),
            outcome,
            replace_language=True,
        )

    def replace_segments(self, project_id: int, outcome: TranslationOutcome) -> WrittenTranslation:
        """Record a *selective* regeneration: only the returned segments are touched."""
        return self._write(
            project_id,
            _run_row(project_id, outcome, glossary_id=None),
            outcome,
            replace_language=False,
        )

    def record_failure(
        self,
        project_id: int,
        *,
        source_language: str,
        target_language: str,
        tone: str = "neutral",
        provider: str | None = None,
        model: str | None = None,
        prompt_version: str | None = None,
        error_code: str = "TRANSLATION_FAILED",
        error_message: str = "",
    ) -> int:
        """A run that produced nothing still gets a row, so the UI can say why."""
        return self._insert_run(
            {
                "project_id": project_id,
                "status": "failed",
                "source_language": source_language or "und",
                "target_language": target_language or "und",
                "tone": tone,
                "provider": provider,
                "model": model,
                "prompt_version": prompt_version,
                "glossary_id": None,
                "segment_count": 0,
                "translated_count": 0,
                "flagged_count": 0,
                "error_count": 0,
                "batches": 0,
                "chars_in": 0,
                "chars_out": 0,
                "input_tokens": None,
                "output_tokens": None,
                "requests": 0,
                "retries": 0,
                "latency_ms": None,
                "cost_usd": None,
                "cost_status": "unknown",
                "price": json.dumps({}),
                "quality": json.dumps({}),
                "attempts": json.dumps([]),
                "error_code": error_code,
                "error_message": str(error_message)[:500],
            }
        )

    # ------------------------------------------------------------------ internals
    def _write(
        self,
        project_id: int,
        run_row: Mapping[str, Any],
        outcome: TranslationOutcome,
        *,
        replace_language: bool,
    ) -> WrittenTranslation:
        connection = self._connect()
        try:
            with connection.cursor() as cursor:
                cursor.execute(INSERT_RUN_SQL, dict(run_row))
                run_id = int(cursor.fetchone()[0])
                if replace_language:
                    cursor.execute(
                        DELETE_LANGUAGE_SQL,
                        {"project_id": project_id, "language": outcome.target_language},
                    )
                for segment in outcome.segments:
                    cursor.execute(INSERT_SEGMENT_SQL, _segment_row(project_id, run_id, segment, outcome))
                cursor.execute(FINISH_RUN_SQL, {"run_id": run_id, "status": run_row["status"]})
            connection.commit()
        except Exception as error:
            connection.rollback()
            raise TranslationStoreError(
                f"the translation could not be stored: {error}",
                details={"project_id": project_id, "language": outcome.target_language},
            ) from error
        finally:
            close = getattr(connection, "close", None)
            if callable(close):
                close()
        return WrittenTranslation(
            run_id=run_id,
            segments=len(outcome.segments),
            flagged=int(run_row["flagged_count"]),
            status=str(run_row["status"]),
            language=outcome.target_language,
            missing=int(run_row["error_count"]),
        )

    def _insert_run(self, row: Mapping[str, Any]) -> int:
        connection = self._connect()
        try:
            with connection.cursor() as cursor:
                cursor.execute(INSERT_RUN_SQL, dict(row))
                run_id = int(cursor.fetchone()[0])
            connection.commit()
        except Exception as error:
            connection.rollback()
            raise TranslationStoreError(
                f"the failed run could not be recorded: {error}",
                details={"project_id": row.get("project_id")},
            ) from error
        finally:
            close = getattr(connection, "close", None)
            if callable(close):
                close()
        return run_id

    def _fetch(self, sql: str, params: Mapping[str, Any]) -> list[dict[str, Any]]:
        connection = self._connect()
        try:
            with connection.cursor() as cursor:
                cursor.execute(sql, dict(params))
                columns = [description[0] for description in cursor.description or []]
                return [dict(zip(columns, values, strict=False)) for values in cursor.fetchall()]
        except Exception as error:
            raise TranslationStoreError(
                f"the translation data could not be read: {error}", details={"sql": sql.split()[0]}
            ) from error
        finally:
            close = getattr(connection, "close", None)
            if callable(close):
                close()


def _run_row(
    project_id: int,
    outcome: TranslationOutcome,
    *,
    glossary_id: int | None,
) -> dict[str, Any]:
    return {
        "project_id": project_id,
        "status": _run_status(outcome),
        "source_language": outcome.source_language,
        "target_language": outcome.target_language,
        "tone": outcome.tone,
        "provider": outcome.provider,
        "model": outcome.model,
        "prompt_version": outcome.prompt_version,
        "glossary_id": glossary_id,
        "segment_count": len(outcome.segments),
        "translated_count": outcome.translated_count,
        "flagged_count": sum(1 for segment in outcome.segments if segment.flags),
        "error_count": sum(1 for segment in outcome.segments if not segment.text.strip()),
        "batches": outcome.batches,
        "chars_in": outcome.accounting.usage.input_chars,
        "chars_out": outcome.accounting.usage.output_chars,
        "input_tokens": outcome.accounting.usage.input_tokens,
        "output_tokens": outcome.accounting.usage.output_tokens,
        "requests": outcome.accounting.usage.requests,
        "retries": outcome.accounting.usage.retries,
        "latency_ms": int(outcome.accounting.usage.latency_ms),
        "cost_usd": float(outcome.cost.cost_usd) if outcome.cost.cost_usd is not None else None,
        "cost_status": outcome.cost.status,
        "price": json.dumps(outcome.cost.quote.as_dict()),
        "quality": json.dumps(outcome.report.as_dict()),
        "attempts": json.dumps([attempt.as_dict() for attempt in outcome.attempts]),
        "error_code": None,
        "error_message": None,
    }


def connect_from_dsn(dsn: str):
    """psycopg connection factory (imported lazily so the module imports without a driver)."""
    import psycopg

    return psycopg.connect(dsn, row_factory=psycopg.rows.dict_row)


def stale_segments(
    existing: Iterable[Mapping[str, Any]], segments: Sequence[TranslationSegment]
) -> list[int]:
    """Rows translated from text that has since been edited in the transcript.

    They are not wrong exactly — they are translations of a sentence that no longer exists, so they must be
    re-run rather than silently kept next to a corrected transcript.
    """
    current = {segment.segment_id: segment.source_hash for segment in segments}
    return sorted(
        int(row["transcript_segment_id"])
        for row in existing
        if current.get(int(row["transcript_segment_id"])) not in {None, row["source_hash"]}
    )


def length_decision_from_row(row: Mapping[str, Any]) -> LengthDecision | None:
    payload = row.get("length")
    if not isinstance(payload, dict) or not payload:
        return None
    try:
        return LengthDecision(**payload)
    except TypeError:
        return None
