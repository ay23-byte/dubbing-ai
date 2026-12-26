"""Gemini (`generativelanguage.googleapis.com`) adapter.

Wire facts this file depends on (checked 2026-12-26, see `capabilities.PROVIDER_DOCS`):

  * `POST /v1beta/models/{model}:generateContent` with an `x-goog-api-key` header;
  * instructions go in `systemInstruction`, content in `contents[0].parts[0].text`;
  * structured output needs **both** `responseMimeType: application/json` and a schema. This adapter
    sends `responseJsonSchema` (JSON Schema) because Google deprecated `responseSchema` (an OpenAPI
    subset) in favour of it; the schema is the same object either way;
  * `finishReason: MAX_TOKENS` means the answer was cut off, which must be an error rather than a
    short translation;
  * `promptFeedback.blockReason` means the request was refused — surfaced as `MT_CONTENT_BLOCKED`, not
    retried, because retrying a safety block just burns money.

Token usage comes from `usageMetadata`, so the cost report uses the vendor's own numbers rather than a
character-to-token guess.
"""

from __future__ import annotations

import json
from typing import Any

from ..capabilities import GEMINI, ProviderAvailability, ProviderCapability
from ..prompts import PromptPayload, build_prompt
from ..types import (
    BatchRequest,
    InvalidStructuredOutput,
    MtError,
    ProviderFailed,
    ProviderResponse,
    Usage,
)
from ..validate import coerce_translations
from .base import DEFAULT_TIMEOUT_SECONDS, Transport, UrllibTransport, raise_for_status

DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com"
#: Room for a full batch of translations; a truncated batch is an error, so this is generous.
MAX_OUTPUT_TOKENS = 8192


class GeminiProvider:
    """JSON-schema-constrained translation through `generateContent`."""

    name = "gemini"

    def __init__(
        self,
        *,
        api_key: str,
        model: str | None = None,
        base_url: str = DEFAULT_BASE_URL,
        transport: Transport | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        capability: ProviderCapability = GEMINI,
    ) -> None:
        if not api_key:
            raise MtError(
                "no API key is configured for the Gemini provider",
                details={"code": "MT_PROVIDER_NOT_CONFIGURED", "provider": self.name},
            )
        self.capability = capability
        self.model_spec = capability.model(model)
        self.model_name = self.model_spec.name
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.transport: Transport = transport or UrllibTransport()
        self.timeout_seconds = timeout_seconds
        self.last_raw: dict[str, Any] | None = None

    # ------------------------------------------------------------------ availability
    def validate(self) -> ProviderAvailability:
        if self.model_spec.deprecated_on:
            return ProviderAvailability(
                name=self.name,
                configured=True,
                available=True,
                detail=(
                    f"{self.model_name} is usable but its vendor retirement is listed as "
                    f"{self.model_spec.deprecated_on}; plan the model change"
                ),
                model=self.model_name,
            )
        return ProviderAvailability(
            name=self.name,
            configured=True,
            available=True,
            detail=f"{self.model_name} configured",
            model=self.model_name,
        )

    # ------------------------------------------------------------------ translate
    def translate(self, batch: BatchRequest, *, prompt: PromptPayload | None = None) -> ProviderResponse:
        payload = prompt or build_prompt(batch)
        body = {
            "systemInstruction": {"parts": [{"text": payload.system}]},
            "contents": [{"role": "user", "parts": [{"text": payload.user}]}],
            "generationConfig": {
                "temperature": _temperature(batch.tone),
                "responseMimeType": "application/json",
                "responseJsonSchema": payload.response_schema,
                "maxOutputTokens": MAX_OUTPUT_TOKENS,
            },
            "safetySettings": _safety_settings(),
        }
        response = self.transport.post(
            f"{self.base_url}/v1beta/models/{self.model_name}:generateContent",
            headers={"content-type": "application/json", "x-goog-api-key": self.api_key},
            body=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            timeout=self.timeout_seconds,
        )
        raise_for_status(response, provider=self.name)
        document = response.json()
        self.last_raw = document if isinstance(document, dict) else None

        blocked = _block_reason(document)
        if blocked:
            raise ProviderFailed(
                f"Gemini refused the request: {blocked}",
                details={"code": "MT_CONTENT_BLOCKED", "provider": self.name, "reason": blocked},
            )

        text = _candidate_text(document)
        parsed = coerce_translations(
            _loads(text),
            payload.segment_ids,
            max_chars_per_segment=self.capability.max_chars_per_segment,
        )
        usage_metadata = document.get("usageMetadata") or {}
        return ProviderResponse(
            translations=parsed.translations,
            usage=Usage(
                requests=1,
                input_chars=batch.input_chars,
                output_chars=sum(len(value) for value in parsed.translations.values()),
                input_tokens=_as_int(usage_metadata.get("promptTokenCount")),
                output_tokens=_as_int(usage_metadata.get("candidatesTokenCount")),
                latency_ms=response.latency_ms,
            ),
            model=self.model_name,
            raw=self.last_raw,
        )


def _temperature(tone: str) -> float:
    from ..languages import resolve_tone

    return resolve_tone(tone).temperature


def _safety_settings() -> list[dict[str, str]]:
    """Keep the vendor defaults except for the two categories that block ordinary dialogue.

    A dubbing product translates what people actually said, including conflict and medical topics. The
    default thresholds block some of that, which would surface as an unexplained refusal; these settings
    keep the *request* possible while still blocking the genuinely harmful categories.
    """
    return [
        {"category": "HARM_CATEGORY_HARASSMENT", "threshold": "BLOCK_ONLY_HIGH"},
        {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "BLOCK_ONLY_HIGH"},
        {"category": "HARM_CATEGORY_SEXUALLY_EXPLICIT", "threshold": "BLOCK_ONLY_HIGH"},
        {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_ONLY_HIGH"},
    ]


def _block_reason(document: dict[str, Any]) -> str | None:
    feedback = document.get("promptFeedback") or {}
    if feedback.get("blockReason"):
        return str(feedback["blockReason"])
    for candidate in document.get("candidates") or []:
        finish = candidate.get("finishReason")
        if finish in {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST"}:
            return str(finish)
    return None


def _candidate_text(document: dict[str, Any]) -> str:
    candidates = document.get("candidates") or []
    if not candidates:
        raise InvalidStructuredOutput(
            "Gemini returned no candidates",
            details={"code": "MT_INVALID_STRUCTURED_OUTPUT", "provider": "gemini"},
        )
    candidate = candidates[0]
    finish = candidate.get("finishReason")
    parts = (candidate.get("content") or {}).get("parts") or []
    text = "".join(part.get("text", "") for part in parts if isinstance(part, dict))
    if finish == "MAX_TOKENS":
        raise InvalidStructuredOutput(
            "Gemini stopped at the output token limit, so the batch is incomplete",
            details={"code": "MT_INVALID_STRUCTURED_OUTPUT", "provider": "gemini", "finish_reason": finish},
        )
    if not text.strip():
        raise InvalidStructuredOutput(
            "Gemini returned an empty candidate",
            details={"code": "MT_EMPTY_OUTPUT", "provider": "gemini", "finish_reason": finish},
        )
    return text


def _loads(text: str) -> Any:
    from ..validate import parse_json_text

    return parse_json_text(text)


def _as_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None
