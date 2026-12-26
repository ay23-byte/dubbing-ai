"""Structured-output validation.

Models return JSON *most* of the time. The failure modes are boring and specific, and each one has a
name here, because "the translation failed" is not an actionable sentence in a job log:

  * the response is not JSON at all, or is JSON of the wrong shape;
  * an id came back twice (a model that lost count), or an id nobody sent;
  * an id is missing (the model truncated its output; `MAX_TOKENS` looks exactly like this);
  * the text is empty, whitespace, or the id echoed back instead of the translation;
  * the model wrapped everything in quotes, or prefixed the text with "12: ".

Nothing here decides whether a translation is *good* — that is `qa.py`. This module decides whether the
provider answered the question that was asked, and it never repairs text silently: it records a problem
per segment and lets the pipeline retry or flag.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from .types import AllSegmentsRejected, InvalidStructuredOutput

#: `"12: text"` / `"12 - text"` / `"[12] text"` — a model echoing the id into the text field.
ID_PREFIX = re.compile(r"^\s*\[?\(?(?P<id>\d{1,9})\)?\]?\s*[:\-\u2013)]\s*")
#: A whole-text wrapping in quotes, straight or typographic.
WRAPPED_QUOTES = re.compile(r"^\s*(?P<quote>[\"'\"\u201c\u2018])(?P<inner>.*)(?P=quote)\s*$", re.DOTALL)


@dataclass(frozen=True)
class ParsedTranslations:
    """What came back, what was wrong with it, and which ids need another attempt."""

    translations: dict[int, str]
    problems: dict[int, str] = field(default_factory=dict)
    missing_ids: list[int] = field(default_factory=list)
    duplicate_ids: list[int] = field(default_factory=list)
    unknown_ids: list[int] = field(default_factory=list)

    @property
    def rejected_ids(self) -> list[int]:
        """Ids whose text cannot be used and which are worth retrying."""
        return sorted({*self.problems, *self.missing_ids} - set(self.unknown_ids))

    @property
    def ok(self) -> bool:
        return not self.problems and not self.missing_ids and not self.duplicate_ids and bool(self.translations)

    def as_dict(self) -> dict[str, Any]:
        return {
            "returned": len(self.translations),
            "problems": self.problems,
            "missing_ids": self.missing_ids,
            "duplicate_ids": self.duplicate_ids,
            "unknown_ids": self.unknown_ids,
        }


def extract_items(payload: Any) -> list[Any]:
    """Find the list of `{id, text}` objects in whatever envelope the provider used."""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("translations", "segments", "data", "results", "items"):
            value = payload.get(key)
            if isinstance(value, list):
                return value
        # A single-segment answer as an object.
        if "id" in payload and "text" in payload:
            return [payload]
    raise InvalidStructuredOutput(
        "the provider did not return a translations array",
        details={"code": "MT_INVALID_STRUCTURED_OUTPUT", "shape": _shape(payload)},
    )


def parse_json_text(raw: str) -> Any:
    """Parse JSON from a model response, tolerating a fenced code block around it."""
    text = (raw or "").strip()
    if not text:
        raise InvalidStructuredOutput("the provider returned an empty body", details={"code": "MT_EMPTY_OUTPUT"})
    fenced = re.match(r"^```(?:json)?\s*(?P<body>.*?)\s*```$", text, re.DOTALL)
    if fenced:
        text = fenced.group("body").strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise InvalidStructuredOutput(
            f"the provider response is not valid JSON: {error.msg} at position {error.pos}",
            details={
                "code": "MT_INVALID_STRUCTURED_OUTPUT",
                "position": error.pos,
                "excerpt": text[:200],
            },
        ) from error


def coerce_translations(
    payload: Any,
    expected_ids: Sequence[int],
    *,
    max_chars_per_segment: int = 4_000,
) -> ParsedTranslations:
    """Normalise a provider answer against the ids that were requested."""
    expected = list(expected_ids)
    expected_set = set(expected)
    items = extract_items(payload)

    translations: dict[int, str] = {}
    problems: dict[int, str] = {}
    duplicates: list[int] = []
    unknown: list[int] = []

    for item in items:
        if not isinstance(item, Mapping):
            raise InvalidStructuredOutput(
                "a translation entry is not an object",
                details={"code": "MT_INVALID_STRUCTURED_OUTPUT", "entry": str(item)[:120]},
            )
        raw_id = item.get("id", item.get("segment_id", item.get("index")))
        if raw_id is None:
            raise InvalidStructuredOutput(
                "a translation entry has no id",
                details={"code": "MT_INVALID_STRUCTURED_OUTPUT", "entry_keys": sorted(map(str, item))},
            )
        try:
            segment_id = int(str(raw_id).strip().strip("[]"))
        except (TypeError, ValueError) as error:
            raise InvalidStructuredOutput(
                f"a translation entry has a non-numeric id {raw_id!r}",
                details={"code": "MT_INVALID_STRUCTURED_OUTPUT", "id": str(raw_id)[:40]},
            ) from error

        raw_text = item.get("text", item.get("translation", item.get("target")))
        if not isinstance(raw_text, str):
            raise InvalidStructuredOutput(
                f"translation for segment {segment_id} is not a string",
                details={"code": "MT_INVALID_STRUCTURED_OUTPUT", "id": segment_id, "type": type(raw_text).__name__},
            )

        text, entry_problem = _clean_text(raw_text, segment_id, max_chars_per_segment=max_chars_per_segment)

        if segment_id not in expected_set:
            unknown.append(segment_id)
            continue
        if segment_id in translations:
            duplicates.append(segment_id)
            # Keep the first usable answer; a second, different one is a duplicate, not an update.
            continue
        translations[segment_id] = text
        if entry_problem:
            problems[segment_id] = entry_problem

    missing = [segment_id for segment_id in expected if segment_id not in translations and segment_id not in problems]
    for segment_id in missing:
        problems[segment_id] = "missing"
    # A segment that came back but was unusable is still "returned"; drop it so callers cannot use it.
    clean = {segment_id: text for segment_id, text in translations.items() if segment_id not in problems}
    if expected and not clean:
        raise AllSegmentsRejected(
            "no usable translation came back for any segment",
            details={
                "code": "MT_ALL_SEGMENTS_REJECTED",
                "missing_ids": missing,
                "problems": problems,
            },
        )
    return ParsedTranslations(
        translations=clean,
        problems=problems,
        missing_ids=missing,
        duplicate_ids=sorted(set(duplicates)),
        unknown_ids=sorted(set(unknown)),
    )


def _clean_text(raw: str, segment_id: int, *, max_chars_per_segment: int) -> tuple[str, str | None]:
    """Trim what is unambiguously packaging; report (never repair) everything else."""
    text = raw.strip()
    if not text:
        return "", "empty"
    wrapped = WRAPPED_QUOTES.match(text)
    note: str | None = None
    if wrapped and len(wrapped.group("inner")) > 0:
        text = wrapped.group("inner").strip()
        note = "wrapped_quotes"
    prefixed = ID_PREFIX.match(text)
    if prefixed and int(prefixed.group("id")) == segment_id:
        text = text[prefixed.end() :].strip()
        note = note or "id_prefix"
    if not text:
        return "", "empty"
    if len(text) > max_chars_per_segment:
        return text, "too_long"
    return text, note


def _shape(payload: Any) -> str:
    if isinstance(payload, dict):
        return "object:" + ",".join(sorted(map(str, payload))[:6])
    return type(payload).__name__


def merge_batches(results: Iterable[ParsedTranslations]) -> ParsedTranslations:
    """Combine per-batch results without losing a single problem."""
    merged = ParsedTranslations(translations={})
    problems: dict[int, str] = {}
    missing: list[int] = []
    duplicates: list[int] = []
    unknown: list[int] = []
    for result in results:
        merged.translations.update(result.translations)
        problems.update(result.problems)
        missing.extend(result.missing_ids)
        duplicates.extend(result.duplicate_ids)
        unknown.extend(result.unknown_ids)
    return ParsedTranslations(
        translations=merged.translations,
        problems=problems,
        missing_ids=missing,
        duplicate_ids=sorted(set(duplicates)),
        unknown_ids=sorted(set(unknown)),
    )
