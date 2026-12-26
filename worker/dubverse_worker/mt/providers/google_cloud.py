"""Google Cloud Translation (v2, "Basic") adapter.

Wire facts (checked 2026-12-26):

  * `POST https://translation.googleapis.com/language/translate/v2?key=...` with a JSON body
    `{q: [...], target, source, format: "text"}`;
  * up to 128 strings and 30,000 characters per request, results matched **by position**;
  * the response is HTML-escaped when `format` is left at its default, so `format: "text"` is sent and
    entities are still unescaped defensively;
  * v2 has **no register control and no glossaries** (those are v3). The capability registry therefore
    advertises only the neutral tone for this provider, and the pipeline enforces glossary terms by
    placeholder masking plus verification instead of pretending the API supports them.

That last point is the reason this adapter exists in the registry at all: it is cheap, fast and has
excellent language coverage, which makes it a good *fallback* — as long as nothing about it is
overstated.
"""

from __future__ import annotations

import html
import json
import urllib.parse
from typing import Any

from ..capabilities import GOOGLE_CLOUD, ProviderAvailability, ProviderCapability
from ..languages import resolve
from ..prompts import PromptPayload
from ..types import (
    BatchRequest,
    InvalidStructuredOutput,
    MtError,
    ProviderResponse,
    Usage,
)
from .base import DEFAULT_TIMEOUT_SECONDS, Transport, UrllibTransport, raise_for_status

DEFAULT_BASE_URL = "https://translation.googleapis.com"
#: Documented request limits for v2.
MAX_STRINGS = 128
MAX_CHARS = 30_000


class GoogleCloudProvider:
    """`POST /language/translate/v2`, one `q` per segment, results by position."""

    name = "google_cloud"

    def __init__(
        self,
        *,
        api_key: str,
        model: str | None = None,
        base_url: str = DEFAULT_BASE_URL,
        transport: Transport | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        capability: ProviderCapability = GOOGLE_CLOUD,
    ) -> None:
        if not api_key:
            raise MtError(
                "no API key is configured for the Google Cloud Translation provider",
                details={"code": "MT_PROVIDER_NOT_CONFIGURED", "provider": self.name},
            )
        self.capability = capability
        self.model_spec = capability.model(model)
        self.model_name = self.model_spec.name
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.transport: Transport = transport or UrllibTransport()
        self.timeout_seconds = timeout_seconds

    def validate(self) -> ProviderAvailability:
        notes = ["no register control (neutral tone only)", "no glossary support in v2"]
        if self.model_name != "nmt":
            return ProviderAvailability(
                name=self.name,
                configured=True,
                available=False,
                detail=f"model {self.model_name!r} needs the v3 API; this adapter speaks v2",
                model=self.model_name,
            )
        return ProviderAvailability(
            name=self.name,
            configured=True,
            available=True,
            detail=f"{self.model_name} configured; " + "; ".join(notes),
            model=self.model_name,
        )

    def translate(self, batch: BatchRequest, *, prompt: PromptPayload | None = None) -> ProviderResponse:
        if len(batch.segments) > MAX_STRINGS:
            raise MtError(
                f"Google v2 accepts at most {MAX_STRINGS} strings per request; got {len(batch.segments)}",
                details={"code": "MT_BATCH_TOO_LARGE", "provider": self.name, "segments": len(batch.segments)},
            )
        total_chars = sum(len(segment.source_text) for segment in batch.segments)
        if total_chars > MAX_CHARS:
            raise MtError(
                f"Google v2 accepts at most {MAX_CHARS} characters per request; got {total_chars}",
                details={"code": "MT_BATCH_TOO_LARGE", "provider": self.name, "chars": total_chars},
            )
        target = resolve(batch.target_language).code
        source = resolve(batch.source_language).code
        if target == "hi-Latn":
            raise MtError(
                "Google Cloud Translation has no romanised-Hindi target",
                details={"code": "MT_UNSUPPORTED_PAIR", "provider": self.name, "target": target},
            )

        body = {
            "q": [segment.source_text for segment in batch.segments],
            "target": target,
            "source": source,
            "format": "text",
            "model": self.model_name,
        }
        url = f"{self.base_url}/language/translate/v2?" + urllib.parse.urlencode({"key": self.api_key})
        response = self.transport.post(
            url,
            headers={"content-type": "application/json"},
            body=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            timeout=self.timeout_seconds,
        )
        raise_for_status(response, provider=self.name)
        document = response.json()
        entries = (((document or {}).get("data") or {}).get("translations")) if isinstance(document, dict) else None
        if not isinstance(entries, list) or len(entries) != len(batch.segments):
            raise InvalidStructuredOutput(
                "the Google response did not contain one translation per segment",
                details={
                    "code": "MT_INVALID_STRUCTURED_OUTPUT",
                    "provider": self.name,
                    "expected": len(batch.segments),
                    "got": len(entries) if isinstance(entries, list) else None,
                },
            )
        mapped: dict[int, str] = {}
        for segment, entry in zip(batch.segments, entries, strict=False):
            text = entry.get("translatedText") if isinstance(entry, dict) else None
            if not isinstance(text, str):
                raise InvalidStructuredOutput(
                    f"the Google translation for segment {segment.segment_id} is missing",
                    details={"code": "MT_INVALID_STRUCTURED_OUTPUT", "provider": self.name, "id": segment.segment_id},
                )
            mapped[segment.segment_id] = html.unescape(text).strip()

        detected = next(
            (
                str(entry.get("detectedSourceLanguage", "")).lower()
                for entry in entries
                if isinstance(entry, dict) and entry.get("detectedSourceLanguage")
            ),
            "",
        )
        return ProviderResponse(
            translations=mapped,
            usage=Usage(
                requests=1,
                input_chars=total_chars,
                output_chars=sum(len(value) for value in mapped.values()),
                latency_ms=response.latency_ms,
            ),
            model=self.model_name,
            raw=document if isinstance(document, dict) else None,
            detected_source_language=detected or None,
        )


def billed_chars(response: Any) -> int:  # pragma: no cover - diagnostics helper
    """Google bills input characters only; kept explicit so the cost report cannot drift."""
    return int(getattr(response, "input_chars", 0))
