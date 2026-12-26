"""The `translate` job: transcript → real translation → persisted segments + quality report.

Job payload (`dubbing_jobs.payload`):

```json
{
  "target_languages": ["hi", "ja"],
  "source_language": "en",          // optional; defaults to the transcript's language
  "tone": "formal",                  // optional
  "glossary_id": 12,                 // optional
  "segment_ids": [3, 8],             // optional: selective regeneration
  "only_flagged": true,              // optional: re-translate just what review flagged
  "back_translate": true             // optional: independent check when a second provider exists
}
```

Failure semantics, mirroring the ASR job because the same reasoning applies:

  * **no provider configured** → the job is *released* back to `queued` and no run row claims success;
  * **provider answered with garbage** → validation raises, the job fails with a specific code, and a
    `translation_runs` row records the failure so the UI can explain it;
  * **provider answered for only some segments** → the answered segments are stored, the rest are stored
    empty with `status = 'missing'` and a flag. Nothing is filled in from the source language.

Selective regeneration is the same code path with `segment_ids`/`only_flagged` set: the untouched
segments keep their previous rows (including human edits), which is the whole point of the feature.
"""

from __future__ import annotations

import contextlib
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .errors import ProviderNotConfigured, WorkerError
from .log import log_event
from .mt.editor import plan_regeneration
from .mt.glossary import Glossary
from .mt.languages import resolve
from .mt.pipeline import TranslationOptions, TranslationOutcome, translate_segments
from .mt.prompts import PROMPT_VERSION
from .mt.providers.base import FallbackChain
from .mt.types import MtError, TranslatedSegment, TranslationSegment
from .queue import QueuedJob
from .translations import TranslationStore, WrittenTranslation


@dataclass
class TranslateJobRunner:
    """Runs `kind = 'translate'` jobs. Everything is injected, so this is unit-testable."""

    chain: FallbackChain
    store: TranslationStore
    work_dir: Path | str = "."
    fallback_chain: FallbackChain | None = None
    default_targets: tuple[str, ...] = ()
    log: object | None = None
    stage: str = "translate"
    #: Defaults to `store.load_glossary_by_id`; injected when the glossary lives somewhere else.
    glossary_loader: Any | None = None

    def run(self, job: QueuedJob, *, queue) -> list[WrittenTranslation]:
        payload = job.payload or {}
        try:
            targets = _targets(payload, self.default_targets)
        except MtError as error:
            # A job that names no usable target language fails now, with a code, instead of sitting
            # `running` until its lease expires.
            queue.fail(job, stage=self.stage, code=error.code, message=error.message)
            raise
        segment_ids = payload.get("segment_ids")
        only_flagged = bool(payload.get("only_flagged"))
        tone = str(payload.get("tone") or "neutral")
        back_translate = bool(payload.get("back_translate"))

        try:
            segments = self.store.load_transcript(job.project_id)
        except Exception as error:  # a missing transcript is a job-level failure, not a crash
            raise WorkerError(
                f"the transcript could not be read: {error}",
                details={"code": "TRANSLATION_NO_TRANSCRIPT"},
            ) from error
        if not segments:
            # Nothing to translate is a result, not a crash: say so and finish.
            queue.complete(job)
            if self.log:
                log_event(self.log, "warn", "translate.empty", jobId=job.id, projectId=job.project_id)
            return []

        declared = str(payload.get("source_language") or "").strip()
        transcript_language = str(segments[0].source_language or "").strip()
        source_language = declared or transcript_language
        if declared and declared != transcript_language:
            # An explicit `source_language` is the caller asserting the language the transcript metadata
            # could not establish. Carry that assertion onto the segments, so the pipeline's own
            # "every segment is in the run's source language" check is a real check and not a formality.
            resolved = resolve(source_language).code
            segments = [replace(segment, source_language=resolved) for segment in segments]
            source_language = resolved
        if not source_language or source_language.lower() in {"und", "auto", "unknown"}:
            # Guessing here would label a translation with a language nobody verified. Refuse instead:
            # the caller either fixes the transcript or names `source_language` explicitly.
            error = MtError(
                "the transcript language is unknown and the job names no source_language",
                details={"code": "MT_LANGUAGE_UNKNOWN", "declared": declared, "transcript": transcript_language},
            )
            self._record_failure(job, target_language=targets[0], tone=tone, error=error)
            queue.fail(job, stage=self.stage, code=error.code, message=error.message)
            raise error
        written: list[WrittenTranslation] = []
        for target_language in targets:
            queue.progress(job, stage=self.stage, percent=20)
            options = self._options(
                payload,
                source_language=source_language,
                target_language=target_language,
                tone=tone,
                back_translate=back_translate,
            )
            try:
                outcome = self._run_language(
                    job,
                    segments,
                    options,
                    segment_ids=segment_ids,
                    only_flagged=only_flagged,
                )
            except ProviderNotConfigured as error:
                queue.release(job, stage=self.stage, code=error.code, message=str(error))
                raise
            except MtError as error:
                self._record_failure(job, target_language=target_language, tone=tone, error=error, options=options)
                queue.fail(job, stage=self.stage, code=error.code, message=error.message)
                raise
            written.append(outcome)
            queue.progress(job, stage=self.stage, percent=80)
        queue.complete(job)
        if self.log:
            log_event(
                self.log,
                "info",
                "translate.completed",
                jobId=job.id,
                projectId=job.project_id,
                languages=[entry.target_language for entry in written],
                segments=sum(entry.segments for entry in written),
                flagged=sum(entry.flagged for entry in written),
            )
        return written

    # ------------------------------------------------------------------ internals
    def _options(
        self,
        payload: dict[str, Any],
        *,
        source_language: str,
        target_language: str,
        tone: str,
        back_translate: bool,
    ) -> TranslationOptions:
        glossary: Glossary | None = None
        glossary_id = payload.get("glossary_id")
        if glossary_id:
            load = self.glossary_loader or self.store.load_glossary_by_id
            glossary = load(
                glossary_id=glossary_id,
                source_language=source_language,
                target_language=target_language,
            )
        return TranslationOptions(
            source_language=source_language,
            target_language=target_language,
            tone=tone,
            glossary=glossary,
            back_translate=back_translate,
        ).validated()

    def _run_language(
        self,
        job: QueuedJob,
        segments: Sequence[TranslationSegment],
        options: TranslationOptions,
        *,
        segment_ids: Sequence[int] | None,
        only_flagged: bool,
    ) -> WrittenTranslation:
        selective = bool(segment_ids) or only_flagged
        if not selective:
            outcome = translate_segments(
                segments,
                options,
                chain=self.chain,
                back_translation_chain=self.fallback_chain,
            )
            return self.store.write_run(
                job.project_id,
                outcome,
                glossary_id=options.glossary.id if options.glossary is not None else None,
            )

        existing_rows = self.store.load_existing(job.project_id, options.target_language)
        if not existing_rows:
            # Nothing to be selective about yet: translate everything.
            outcome = translate_segments(
                segments,
                options,
                chain=self.chain,
                back_translation_chain=self.fallback_chain,
            )
            return self.store.write_run(
                job.project_id,
                outcome,
                glossary_id=options.glossary.id if options.glossary is not None else None,
            )

        existing = [_row_to_segment(row) for row in existing_rows]
        plan = plan_regeneration(
            existing,
            segment_ids=[int(value) for value in segment_ids] if segment_ids else None,
            only_flagged=only_flagged,
        )
        if plan.empty:
            return WrittenTranslation(run_id=0, segments=0, flagged=0, status="succeeded")

        by_id = {segment.segment_id: segment for segment in segments}
        targets = [by_id[segment.segment_id] for segment in plan.targets if segment.segment_id in by_id]
        outcome = translate_segments(
            targets,
            options,
            chain=self.chain,
            back_translation_chain=self.fallback_chain,
        )
        # `replace_segments` inserts exactly the returned rows: everything else in this language —
        # including a human edit the reviewer already approved — keeps its stored text.
        selective_outcome = TranslationOutcome(
            segments=outcome.segments,
            report=outcome.report,
            accounting=outcome.accounting,
            cost=outcome.cost,
            provider=outcome.provider,
            model=outcome.model,
            source_language=outcome.source_language,
            target_language=outcome.target_language,
            tone=outcome.tone,
            attempts=outcome.attempts,
            batches=outcome.batches,
            glossary_name=outcome.glossary_name,
        )
        return self.store.replace_segments(job.project_id, selective_outcome)

    def _record_failure(
        self,
        job: QueuedJob,
        *,
        target_language: str,
        tone: str,
        error: MtError,
        options: TranslationOptions | None = None,
    ) -> None:
        """Record the failure so review can explain it; never let bookkeeping mask the real error."""
        with contextlib.suppress(Exception):
            self.store.record_failure(
                job.project_id,
                source_language=options.source_language if options else "und",
                target_language=target_language,
                tone=tone,
                provider=getattr(self.chain.providers[0], "name", None),
                model=getattr(self.chain.providers[0], "model_name", None),
                prompt_version=PROMPT_VERSION,
                error_code=error.code,
                error_message=error.message,
            )


def _row_to_segment(row: dict[str, Any]) -> TranslatedSegment:
    """Rebuild the in-memory shape from a stored row (used for selective regeneration)."""
    from .mt.types import LengthDecision

    length = row.get("length")
    return TranslatedSegment(
        segment_id=int(row["transcript_segment_id"]),
        sequence=int(row["sequence"]),
        start_ms=int(row["start_ms"]),
        end_ms=int(row["end_ms"]),
        speaker_label=row.get("speaker_label"),
        source_text=row.get("source_text") or "",
        source_hash=row.get("source_hash") or "",
        text=row.get("text") or "",
        language=row["language"],
        provider=row.get("provider") or "",
        model=row.get("model") or "",
        tone=row.get("tone") or "neutral",
        prompt_version=row.get("prompt_version") or "",
        status=row.get("status") or "machine",
        flags=list(row.get("flags") or []),
        qa=dict(row.get("qa") or {}),
        confidence=row.get("confidence"),
        length=(LengthDecision(**length) if isinstance(length, dict) and length else None),
        transliteration=row.get("transliteration"),
    )


def _targets(payload: dict[str, Any], defaults: Sequence[str]) -> list[str]:
    raw = payload.get("target_languages") or payload.get("target_language")
    if isinstance(raw, str):
        candidates = [raw]
    elif isinstance(raw, list | tuple):
        candidates = [str(value) for value in raw]
    else:
        candidates = list(defaults)
    resolved: list[str] = []
    for candidate in candidates:
        try:
            code = resolve(candidate).code
        except Exception as error:
            raise MtError(
                f"{candidate!r} is not a language this build can translate into",
                details={"code": "MT_UNSUPPORTED_LANGUAGE", "language": str(candidate)},
            ) from error
        if code not in resolved:
            resolved.append(code)
    if not resolved:
        raise MtError(
            "the translate job names no target language",
            details={"code": "MT_UNSUPPORTED_LANGUAGE", "value": raw},
        )
    return resolved


def is_translate_job(job: QueuedJob) -> bool:
    """`dubbing_jobs.kind` is authoritative; the payload is only a fallback for old rows."""
    if str(getattr(job, "kind", "") or "") == "translate":
        return True
    return str((job.payload or {}).get("kind") or "") == "translate"
