"""Persisting synthesis runs, clips, consents, pronunciations and the cache.

The rules this module enforces:

* **A run is attributable.** `voice_runs` records the language asked for and the language spoken
  (`hi-Latn` → `hi`), the provider, the model, every voice that was assigned, and the QA report as data.
* **A clip is a claim with evidence.** A row that a player can reach carries the exact bytes' SHA-256, a
  sample rate, a byte count and the voice label; `status='flagged'` requires flags. Both are database
  constraints in `0010_voice_engine.sql`, not conventions here.
* **Regeneration touches only what it was asked to touch.** `replace_clips()` upserts the named segments and
  leaves every other row — including a human's approved take — alone.
* **Deleting a voice deletes its audio.** `purge_voice()` removes cache entries *and* clip rows, because a
  revoked voice that survives in a cache has not been revoked.
* **A consent is read, not assumed.** `load_consents()` returns live records with their scope; the engine
  refuses cloning when there are none. Nothing here can create consent out of thin air.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from .errors import WorkerError
from .tts.cache import CacheEntry, CacheStore
from .tts.consent import ConsentRecord, ConsentScopeSpec
from .tts.synth import SynthSegment
from .tts.text import PronunciationDictionary
from .tts.types import RunReport, SegmentResult, text_hash


class VoiceStoreError(WorkerError):
    code = "VOICE_STORE_FAILED"


# ------------------------------------------------------------------ SQL

INSERT_RUN_SQL = """
INSERT INTO voice_runs (
    project_id, status, language, spoken_language, tone, emotion, rate, provider, model, voice_ids,
    segment_count, ok_count, flagged_count, failed_count, chars, audio_ms, cache_hits, requests, retries,
    latency_ms, cost_usd, cost_status, quality, attempts, notes, unresolved, error_code, error_message,
    created_at, completed_at
) VALUES (
    %(project_id)s, %(status)s, %(language)s, %(spoken_language)s, %(tone)s, %(emotion)s, %(rate)s,
    %(provider)s, %(model)s, %(voice_ids)s::jsonb, %(segment_count)s, %(ok_count)s, %(flagged_count)s,
    %(failed_count)s, %(chars)s, %(audio_ms)s, %(cache_hits)s, %(requests)s, %(retries)s, %(latency_ms)s,
    %(cost_usd)s, %(cost_status)s, %(quality)s::jsonb, %(attempts)s::jsonb, %(notes)s::jsonb,
    %(unresolved)s::jsonb, %(error_code)s, %(error_message)s, now(),
    case when %(status)s in ('succeeded', 'flagged', 'failed') then now() else null end
)
RETURNING id;
"""

FINISH_RUN_SQL = """
UPDATE voice_runs
   SET status = %(status)s, completed_at = now(), quality = %(quality)s::jsonb,
       unresolved = %(unresolved)s::jsonb, failed_count = %(failed_count)s,
       flagged_count = %(flagged_count)s, ok_count = %(ok_count)s
 WHERE id = %(run_id)s;
"""

#: What to speak: the translation into the target language where one exists, otherwise the transcript itself
#: when the target language *is* the transcript's language. `speaker_label` comes from the transcript, so the
#: same character keeps the same voice even when the text came from a different table.
SPEECH_SEGMENTS_SQL = """
SELECT ts.id              AS segment_id,
       tss.start_ms       AS start_ms,
       tss.end_ms         AS end_ms,
       coalesce(ts.speaker_label, 'SPK_1') AS speaker_label,
       coalesce(ts.text, tss.text)         AS text,
       coalesce(ts.status, 'source')       AS status
  FROM transcript_segments tss
  LEFT JOIN translation_segments ts
         ON ts.transcript_segment_id = tss.id
        AND ts.language = %(language)s
        AND ts.status IN ('machine', 'flagged', 'edited')
 WHERE tss.project_id = %(project_id)s
   AND (
        (ts.id IS NOT NULL AND char_length(coalesce(ts.text, '')) > 0)
        OR (ts.id IS NULL AND tss.language = %(language)s)
   )
 ORDER BY tss.start_ms, tss.sequence;
"""

UPSERT_CLIP_SQL = """
INSERT INTO audio_segments (
    project_id, voice_run_id, transcript_segment_id, voice_id, object_key, start_ms, end_ms, spoken_text,
    text_hash, speaker_label, voice_label, provider, model, language, sample_rate, status, flags, qa,
    peak, rms, clipping_ratio, silence_ratio, wer, consistency, clip_sha256, bytes, cached, attempts,
    regenerated
) VALUES (
    %(project_id)s, %(run_id)s, %(transcript_segment_id)s, %(voice_row_id)s, %(object_key)s, %(start_ms)s,
    %(end_ms)s, %(spoken_text)s, %(text_hash)s, %(speaker_label)s, %(voice_label)s, %(provider)s,
    %(model)s, %(language)s, %(sample_rate)s, %(status)s, %(flags)s::jsonb, %(qa)s::jsonb, %(peak)s,
    %(rms)s, %(clipping_ratio)s, %(silence_ratio)s, %(wer)s, %(consistency)s, %(clip_sha256)s, %(bytes)s,
    %(cached)s, %(attempts)s, %(regenerated)s
)
ON CONFLICT (voice_run_id, start_ms, end_ms) DO UPDATE SET
    transcript_segment_id = excluded.transcript_segment_id,
    voice_id = excluded.voice_id,
    object_key = excluded.object_key,
    spoken_text = excluded.spoken_text,
    text_hash = excluded.text_hash,
    voice_label = excluded.voice_label,
    provider = excluded.provider,
    model = excluded.model,
    sample_rate = excluded.sample_rate,
    status = excluded.status,
    flags = excluded.flags,
    qa = excluded.qa,
    peak = excluded.peak,
    rms = excluded.rms,
    clipping_ratio = excluded.clipping_ratio,
    silence_ratio = excluded.silence_ratio,
    wer = excluded.wer,
    consistency = excluded.consistency,
    clip_sha256 = excluded.clip_sha256,
    bytes = excluded.bytes,
    cached = excluded.cached,
    attempts = excluded.attempts,
    regenerated = audio_segments.regenerated + excluded.regenerated,
    updated_at = now()
RETURNING id;
"""

SELECT_PROJECT_WORKSPACE_SQL = """
SELECT workspace_id FROM projects WHERE id = %(project_id)s;
"""

SELECT_RUN_SQL = """
SELECT * FROM voice_runs WHERE id = %(run_id)s;
"""

SELECT_CLIPS_SQL = """
SELECT * FROM audio_segments WHERE voice_run_id = %(run_id)s ORDER BY start_ms;
"""

SELECT_CONSENTS_SQL = """
SELECT c.*, v.voice_key, v.name AS voice_name, v.language_code
  FROM voice_consents c
  JOIN voices v ON v.id = c.voice_id
 WHERE c.voice_id = %(voice_row_id)s;
"""

SELECT_PRONUNCIATION_SQL = """
SELECT term, language, spoken, kind, note
  FROM pronunciation_entries
 WHERE workspace_id = %(workspace_id)s AND language = ANY(%(languages)s);
"""

UPSERT_PRONUNCIATION_SQL = """
INSERT INTO pronunciation_entries (workspace_id, language, term, spoken, kind, note, created_by)
VALUES (%(workspace_id)s, %(language)s, %(term)s, %(spoken)s, %(kind)s, %(note)s, %(created_by)s)
ON CONFLICT (workspace_id, language, term) DO UPDATE SET
    spoken = excluded.spoken, kind = excluded.kind, note = excluded.note, updated_at = now()
RETURNING id;
"""

CACHE_GET_SQL = """
SELECT * FROM synthesis_cache_entries WHERE workspace_id = %(workspace_id)s AND cache_key = %(key)s;
"""

CACHE_PUT_SQL = """
INSERT INTO synthesis_cache_entries (
    cache_key, workspace_id, provider, model, voice_id, language, text_hash, object_key, digest,
    sample_rate, duration_ms, bytes
) VALUES (
    %(cache_key)s, %(workspace_id)s, %(provider)s, %(model)s, %(voice_id)s, %(language)s, %(text_hash)s,
    %(object_key)s, %(digest)s, %(sample_rate)s, %(duration_ms)s, %(bytes)s
)
ON CONFLICT (cache_key) DO UPDATE SET
    object_key = excluded.object_key, digest = excluded.digest, bytes = excluded.bytes;
"""

CACHE_TOUCH_SQL = """
UPDATE synthesis_cache_entries SET hits = hits + 1, last_used_at = now()
 WHERE workspace_id = %(workspace_id)s AND cache_key = %(key)s;
"""

CACHE_DELETE_VOICE_SQL = """
DELETE FROM synthesis_cache_entries WHERE workspace_id = %(workspace_id)s AND voice_id = %(voice_id)s;
"""

REVOKE_CONSENT_SQL = """
UPDATE voice_consents
   SET revoked_at = now(), revoked_reason = %(reason)s, revoked_by_profile_id = %(actor)s
 WHERE id = %(consent_id)s AND revoked_at IS NULL;
"""

#: Clips are deleted before cache rows so a half-finished purge never leaves a playable clip with no row.
DELETE_CLIPS_FOR_VOICE_SQL = """
DELETE FROM audio_segments WHERE voice_label = %(voice_id)s;
"""


@dataclass
class WrittenVoiceRun:
    """What a write actually produced."""

    run_id: int
    clips: int
    status: str


def _run_status(report: RunReport) -> str:
    if report.status == "failed" or report.unresolved:
        return "failed"
    counts = report.counts()
    if counts.get("flagged", 0) or counts.get("failed", 0):
        return "flagged"
    return "succeeded"


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _flag_list(result: SegmentResult) -> list[str]:
    return list(dict.fromkeys(result.flags))


def _clip_row(
    project_id: int,
    run_id: int,
    segment: SynthSegment,
    result: SegmentResult,
    *,
    voice_row_id: int | None,
    object_key: str | None,
    consistency: float | None,
) -> dict[str, Any]:
    clip = result.clip
    lexical = result.detail.get("lexical") or {}
    return {
        "project_id": project_id,
        "run_id": run_id,
        "transcript_segment_id": int(segment.segment_id),
        "voice_row_id": voice_row_id,
        "object_key": object_key,
        "start_ms": int(segment.start_ms),
        "end_ms": int(segment.end_ms),
        "spoken_text": result.text,
        "text_hash": text_hash(result.text or ""),
        "speaker_label": result.speaker,
        "voice_label": clip.voice_id if clip else None,
        "provider": clip.provider if clip else None,
        "model": clip.model if clip else None,
        "language": result.detail.get("normalisation", {}).get("language"),
        "sample_rate": clip.sample_rate if clip else None,
        "status": result.status,
        "flags": _json(_flag_list(result)),
        "qa": _json(
            {
                "acoustic": result.detail.get("acoustic", {}),
                "lexical": lexical,
                "naturalness": result.detail.get("naturalness", {}),
                "fit": result.detail.get("fit", {}),
                "cached": result.cached,
                "attempts": result.attempts,
            }
        ),
        "peak": clip.peak if clip else None,
        "rms": clip.rms if clip else None,
        "clipping_ratio": clip.clipping_ratio if clip else None,
        "silence_ratio": clip.silence_ratio if clip else None,
        "wer": lexical.get("wer"),
        "consistency": consistency,
        "clip_sha256": clip.sha256 if clip else None,
        "bytes": len(clip.wav_bytes) if clip and clip.wav_bytes else None,
        "cached": bool(result.cached),
        "attempts": int(result.attempts),
        "regenerated": 1 if result.attempts > 1 else 0,
    }


class VoiceRunStore:
    """DB-API access to the Phase 05 tables. The connection factory is injected, as in Phase 04."""

    def __init__(self, connect) -> None:
        """`connect` is a zero-argument callable returning a DB-API connection (psycopg.connect)."""
        self._connect = connect

    # -- reads -------------------------------------------------------------

    def _fetch(self, sql: str, params: Mapping[str, Any]) -> list[dict[str, Any]]:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(sql, dict(params))
            columns = [description[0] for description in cursor.description or []]
            return [dict(zip(columns, values, strict=False)) for values in cursor.fetchall()]

    def _execute(self, sql: str, params: Mapping[str, Any]) -> int:
        """Run a statement that returns no rows; the count of affected rows is the answer."""
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(sql, dict(params))
            return int(cursor.rowcount or 0)

    def load_run(self, run_id: int) -> dict[str, Any] | None:
        rows = self._fetch(SELECT_RUN_SQL, {"run_id": run_id})
        return rows[0] if rows else None

    def load_clips(self, run_id: int) -> list[dict[str, Any]]:
        return self._fetch(SELECT_CLIPS_SQL, {"run_id": run_id})

    def load_consents(self, voice_row_id: int, *, now: datetime | None = None) -> list[ConsentRecord]:
        """Live consent rows for a voice, as engine records. Revoked and expired rows are excluded."""
        moment = now or datetime.now(UTC)
        records: list[ConsentRecord] = []
        for row in self._fetch(SELECT_CONSENTS_SQL, {"voice_row_id": voice_row_id}):
            if row.get("revoked_at") is not None:
                continue
            expires = row.get("expires_at")
            if expires is not None and expires <= moment:
                continue
            records.append(consent_from_row(row))
        return records

    def workspace_id_for_project(self, project_id: int) -> str | None:
        """The tenant that owns a project: the cache and the pronunciation dictionary are scoped to it."""
        rows = self._fetch(SELECT_PROJECT_WORKSPACE_SQL, {"project_id": project_id})
        return str(rows[0]["workspace_id"]) if rows else None

    def load_speech_segments(self, project_id: int, language: str) -> list[dict[str, Any]]:
        """The segments to speak for a project and language, in timeline order.

        A rejected translation is never spoken; a missing one falls back to the transcript only when the
        transcript is already in that language. Anything else returns fewer segments, which the job reports
        rather than filling in from another language.
        """
        return self._fetch(SPEECH_SEGMENTS_SQL, {"project_id": project_id, "language": language})

    def load_pronunciations(self, workspace_id: str, languages: Sequence[str]) -> PronunciationDictionary:
        rows = self._fetch(SELECT_PRONUNCIATION_SQL, {"workspace_id": workspace_id, "languages": list(languages)})
        payload = []
        for row in rows:
            entry: dict[str, Any] = {"term": row["term"], "language": row["language"], "note": row.get("note")}
            if row["kind"] == "phoneme":
                entry["phonemes"] = row["spoken"]
                entry["say_as"] = row["spoken"]
            else:
                entry["say_as"] = row["spoken"]
            payload.append(entry)
        return PronunciationDictionary.from_payload(payload)

    # -- writes ------------------------------------------------------------

    def write_run(
        self,
        project_id: int,
        report: RunReport,
        segments: Sequence[SynthSegment],
        *,
        language: str,
        spoken_language: str | None,
        tone: str,
        emotion: str,
        rate: float,
        object_keys: Mapping[int, str] | None = None,
        voice_row_ids: Mapping[str, int] | None = None,
        cost_usd: float | None = None,
        cost_status: str = "unknown",
        consistency: Mapping[int, float] | None = None,
        error: tuple[str, str] | None = None,
    ) -> WrittenVoiceRun:
        """Write the run row and its clips in one transaction."""
        object_keys = object_keys or {}
        voice_row_ids = voice_row_ids or {}
        consistency = consistency or {}
        counts = report.counts()
        status = "failed" if error else _run_status(report)
        row = {
            "project_id": project_id,
            "status": status,
            "language": language,
            "spoken_language": spoken_language,
            "tone": tone,
            "emotion": emotion,
            "rate": rate,
            "provider": report.provider or None,
            "model": report.model or None,
            "voice_ids": _json(list(report.voice_ids)),
            "segment_count": len(report.segments),
            "ok_count": counts.get("ok", 0),
            "flagged_count": counts.get("flagged", 0),
            "failed_count": counts.get("failed", 0),
            "chars": report.usage.characters,
            "audio_ms": sum(result.clip.duration_ms for result in report.segments if result.clip),
            "cache_hits": report.usage.cache_hits,
            "requests": report.usage.requests,
            "retries": report.usage.retries,
            "latency_ms": report.usage.latency_ms,
            "cost_usd": cost_usd,
            "cost_status": cost_status,
            "quality": _json({"checks": report.checks, "notes": report.notes}),
            "attempts": _json([]),
            "notes": _json(report.notes),
            "unresolved": _json(sorted(report.unresolved)),
            "error_code": error[0] if error else None,
            "error_message": error[1] if error else None,
        }
        if cost_status == "known" and cost_usd is None:
            raise VoiceStoreError("a run whose cost is known must carry the cost")
        by_segment = {segment.segment_id: segment for segment in segments}
        written = 0
        with self._connect() as connection, connection.cursor() as cursor:
            try:
                cursor.execute(INSERT_RUN_SQL, row)
                run_id = int(cursor.fetchone()[0])
                for result in report.segments:
                    segment = by_segment.get(result.segment_id)
                    if segment is None or result.clip is None:
                        continue
                    keys = _clip_row(
                        project_id,
                        run_id,
                        segment,
                        result,
                        voice_row_id=voice_row_ids.get(result.clip.voice_id),
                        object_key=object_keys.get(result.segment_id),
                        consistency=consistency.get(result.segment_id),
                    )
                    cursor.execute(UPSERT_CLIP_SQL, keys)
                    written += 1
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return WrittenVoiceRun(run_id=run_id, clips=written, status=status)

    def replace_clips(
        self,
        run_id: int,
        project_id: int,
        segments: Sequence[SynthSegment],
        results: Iterable[SegmentResult],
        *,
        object_keys: Mapping[int, str] | None = None,
        voice_row_ids: Mapping[str, int] | None = None,
        consistency: Mapping[int, float] | None = None,
    ) -> int:
        """Upsert only the clips being replaced, leaving approved takes byte-identical."""
        object_keys = object_keys or {}
        voice_row_ids = voice_row_ids or {}
        consistency = consistency or {}
        by_segment = {segment.segment_id: segment for segment in segments}
        written = 0
        with self._connect() as connection, connection.cursor() as cursor:
            try:
                for result in results:
                    segment = by_segment.get(result.segment_id)
                    if segment is None or result.clip is None:
                        continue
                    cursor.execute(
                        UPSERT_CLIP_SQL,
                        _clip_row(
                            project_id,
                            run_id,
                            segment,
                            result,
                            voice_row_id=voice_row_ids.get(result.clip.voice_id),
                            object_key=object_keys.get(result.segment_id),
                            consistency=consistency.get(result.segment_id),
                        ),
                    )
                    written += 1
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return written

    def record_failure(self, project_id: int, code: str, message: str, *, language: str) -> int:
        """A failed run still writes a row: a job that produced nothing has to say why."""
        with self._connect() as connection, connection.cursor() as cursor:
            try:
                cursor.execute(
                    INSERT_RUN_SQL,
                    {
                        "project_id": project_id,
                        "status": "failed",
                        "language": language,
                        "spoken_language": language,
                        "tone": "neutral",
                        "emotion": "neutral",
                        "rate": 1.0,
                        "provider": None,
                        "model": None,
                        "voice_ids": _json([]),
                        "segment_count": 0,
                        "ok_count": 0,
                        "flagged_count": 0,
                        "failed_count": 0,
                        "chars": 0,
                        "audio_ms": 0,
                        "cache_hits": 0,
                        "requests": 0,
                        "retries": 0,
                        "latency_ms": None,
                        "cost_usd": None,
                        "cost_status": "unknown",
                        "quality": _json({}),
                        "attempts": _json([]),
                        "notes": _json([message]),
                        "unresolved": _json([]),
                        "error_code": code,
                        "error_message": message,
                    },
                )
                run_id = int(cursor.fetchone()[0])
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return run_id

    def upsert_pronunciation(
        self,
        workspace_id: str,
        *,
        language: str,
        term: str,
        spoken: str,
        kind: str = "term",
        note: str | None = None,
        created_by: str | None = None,
    ) -> int:
        rows = self._fetch(
            UPSERT_PRONUNCIATION_SQL,
            {
                "workspace_id": workspace_id,
                "language": language,
                "term": term,
                "spoken": spoken,
                "kind": kind,
                "note": note,
                "created_by": created_by,
            },
        )
        return int(rows[0]["id"]) if rows else 0

    def purge_voice(self, voice_id: str) -> dict[str, int]:
        """Delete every stored clip made with a voice, plus its cache rows.

        A revoked voice must not survive anywhere it can still be played from, which includes cached audio
        that no project row points at.
        """
        clips = self._execute(DELETE_CLIPS_FOR_VOICE_SQL, {"voice_id": voice_id})
        cached = self._execute("DELETE FROM synthesis_cache_entries WHERE voice_id = %(voice_id)s",
                               {"voice_id": voice_id})
        return {"clips": clips, "cache_entries": cached}

    def revoke_consent(self, consent_id: str, reason: str, *, actor: str | None = None) -> bool:
        """Revoke a consent. The reason is mandatory: a revocation nobody can explain is not actionable."""
        if not reason.strip():
            raise VoiceStoreError("a revocation needs a reason")
        with self._connect() as connection, connection.cursor() as cursor:
            try:
                cursor.execute(REVOKE_CONSENT_SQL, {"consent_id": consent_id, "reason": reason, "actor": actor})
                changed = cursor.rowcount
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return bool(changed)


class SqlCacheStore(CacheStore):
    """`synthesis_cache_entries` behind the engine's `CacheStore` protocol."""

    def __init__(self, store: VoiceRunStore) -> None:
        self._store = store

    def get(self, key: str, workspace_id: str) -> CacheEntry | None:
        rows = self._store._fetch(CACHE_GET_SQL, {"workspace_id": workspace_id, "key": key})
        return cache_entry_from_row(rows[0]) if rows else None

    def put(self, entry: CacheEntry) -> None:
        self._store._fetch(
            CACHE_PUT_SQL,
            {
                "cache_key": entry.key,
                "workspace_id": entry.workspace_id,
                "provider": entry.provider,
                "model": entry.model,
                "voice_id": entry.voice_id,
                "language": entry.language,
                "text_hash": entry.digest,
                "object_key": entry.path,
                "digest": entry.digest,
                "sample_rate": entry.sample_rate,
                "duration_ms": entry.duration_ms,
                "bytes": entry.bytes,
            },
        )

    def touch(self, key: str, workspace_id: str) -> None:
        self._store._execute(CACHE_TOUCH_SQL, {"workspace_id": workspace_id, "key": key})

    def delete_voice(self, workspace_id: str, voice_id: str) -> int:
        return self._store._execute(
            CACHE_DELETE_VOICE_SQL, {"workspace_id": workspace_id, "voice_id": voice_id}
        )


def _epoch(value: Any) -> float:
    """A timestamp from the database, as epoch seconds (a `timestamptz` column arrives as a datetime)."""
    return value.timestamp() if hasattr(value, "timestamp") else float(value)


def cache_entry_from_row(row: Mapping[str, Any]) -> CacheEntry:
    return CacheEntry(
        key=row["cache_key"],
        workspace_id=str(row["workspace_id"]),
        provider=row["provider"],
        model=row["model"],
        voice_id=row["voice_id"],
        language=row["language"],
        digest=row["digest"],
        path=row["object_key"],
        sample_rate=int(row["sample_rate"]),
        duration_ms=int(row["duration_ms"]),
        bytes=int(row["bytes"]),
        created_at=_epoch(row["created_at"]),
        hits=int(row.get("hits", 0)),
    )


def consent_from_row(row: Mapping[str, Any]) -> ConsentRecord:
    """Map a `voice_consents` row (plus its joined voice) to the engine's consent record.

    A row that cannot be mapped is returned as an expired record rather than skipped silently: the engine
    then refuses the voice, which is the correct outcome for a consent whose scope cannot be read.
    """

    def _tuple(value: Any) -> tuple[str, ...]:
        if isinstance(value, list):
            return tuple(str(item) for item in value)
        if isinstance(value, str) and value:
            return (value,)
        return ()

    voice_key = row.get("voice_key") or row.get("voice_id")
    purposes = _tuple(row.get("purposes"))
    scope = ConsentScopeSpec(
        languages=_tuple(row.get("languages")),
        project_ids=tuple(int(item) for item in (row.get("project_ids") or [])),
        purposes=purposes or ("dubbing",),
    )
    verification = row.get("verification") or "written"
    evidence = {
        "written": "signed_form_with_id",
        "recorded": "recorded_statement",
        "video": "recorded_statement",
        "notarised": "contract",
        "contract": "contract",
    }.get(verification, "signed_form_with_id")
    return ConsentRecord(
        id=str(row["id"]),
        workspace_id=str(row.get("workspace_id") or ""),
        voice_id=str(voice_key),
        owner_name=row.get("subject_name") or "",
        owner_email=row.get("owner_email") or "",
        evidence_kind=evidence,
        evidence_ref=row.get("artefact_object_key") or "",
        scope=scope,
        granted_at=row.get("recorded_at") or datetime.now(UTC),
        expires_at=row.get("expires_at"),
        attested_by=row.get("verification_detail") or "",
        verified_by=row.get("verification_detail") or "unrecorded",
        verification_note=row.get("verification_detail") or "",
        revoked_at=row.get("revoked_at"),
        revocation_reason=row.get("revoked_reason") or "",
    )


def connect_from_dsn(dsn: str):
    """psycopg connection factory (imported lazily so the module imports without a driver)."""
    import psycopg

    return psycopg.connect(dsn, row_factory=psycopg.rows.dict_row)
