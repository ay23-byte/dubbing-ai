"""OpenAI Chat Completions adapter with strict structured outputs.

Wire facts (checked 2026-12-26): `response_format: {type: "json_schema", json_schema: {name, strict,
schema}}` is supported from `gpt-4o-mini` and `gpt-4o-2024-08-06` onward, and strict mode requires
`additionalProperties: false` plus a complete `required` list — which is why the schema in `prompts.py`
is built that way rather than as a loose example.

Two vendor behaviours are handled explicitly because both silently produce a *worse* translation:

  * `message.refusal` — the model declined. That is `MT_CONTENT_BLOCKED`, not an empty translation.
  * `finish_reason: "length"` — the batch was truncated, so some segments have no translation at all.
    Reported as an incomplete structured output so the pipeline retries with a smaller batch.

The same adapter speaks to any OpenAI-compatible endpoint (Azure, vLLM, LiteLLM) through `base_url`,
which is why the class is not called `OpenAIProvider`.
"""

from __future__ import annotations

import json
from typing import Any

from ..capabilities import OPENAI, ProviderAvailability, ProviderCapability
from ..prompts import PromptPayload, build_prompt
from ..types import (
    BatchRequest,
    InvalidStructuredOutput,
    MtError,
    ProviderFailed,
    ProviderResponse,
    Usage,
)
from ..validate import coerce_translations, parse_json_text
from .base import DEFAULT_TIMEOUT_SECONDS, Transport, UrllibTransport, raise_for_status

DEFAULT_BASE_URL = "https://api.openai.com/v1"


class OpenAiChatProvider:
    """`POST /chat/completions` with a strict JSON schema response format."""

    name = "openai"

    def __init__(
        self,
        *,
        api_key: str,
        model: str | None = None,
        base_url: str = DEFAULT_BASE_URL,
        transport: Transport | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        capability: ProviderCapability = OPENAI,
        organization: str | None = None,
    ) -> None:
        if not api_key:
            raise MtError(
                "no API key is configured for the OpenAI provider",
                details={"code": "MT_PROVIDER_NOT_CONFIGURED", "provider": self.name},
            )
        self.capability = capability
        self.model_spec = capability.model(model)
        self.model_name = self.model_spec.name
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.transport: Transport = transport or UrllibTransport()
        self.timeout_seconds = timeout_seconds
        self.organization = organization

    def validate(self) -> ProviderAvailability:
        detail = f"{self.model_name} configured"
        if self.model_spec.deprecated_on:
            detail = (
                f"{self.model_name} is usable but listed for deprecation on {self.model_spec.deprecated_on}; "
                "pin a replacement before then"
            )
        if self.capability.structured != "json_schema":
            detail += "; this provider is not schema-constrained"
        return ProviderAvailability(
            name=self.name,
            configured=True,
            available=True,
            detail=detail,
            model=self.model_name,
        )

    def translate(self, batch: BatchRequest, *, prompt: PromptPayload | None = None) -> ProviderResponse:
        payload = prompt or build_prompt(batch)
        body = {
            "model": self.model_name,
            "messages": [
                {"role": "system", "content": payload.system},
                {"role": "user", "content": payload.user},
            ],
            "temperature": _temperature(batch.tone),
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "translations",
                    "strict": True,
                    "schema": payload.response_schema,
                },
            },
        }
        headers = {"content-type": "application/json", "authorization": f"Bearer {self.api_key}"}
        if self.organization:
            headers["openai-organization"] = self.organization

        response = self.transport.post(
            f"{self.base_url}/chat/completions",
            headers=headers,
            body=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            timeout=self.timeout_seconds,
        )
        raise_for_status(response, provider=self.name)
        document = response.json()
        if not isinstance(document, dict):
            raise InvalidStructuredOutput(
                "the OpenAI response is not a JSON object",
                details={"code": "MT_INVALID_STRUCTURED_OUTPUT", "provider": self.name},
            )

        choice = (document.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        if message.get("refusal"):
            raise ProviderFailed(
                f"OpenAI refused the request: {str(message['refusal'])[:200]}",
                details={"code": "MT_CONTENT_BLOCKED", "provider": self.name},
            )
        content = message.get("content")
        if not isinstance(content, str) or not content.strip():
            raise InvalidStructuredOutput(
                "the OpenAI response contained no message content",
                details={
                    "code": "MT_EMPTY_OUTPUT",
                    "provider": self.name,
                    "finish_reason": choice.get("finish_reason"),
                },
            )
        if choice.get("finish_reason") == "length":
            raise InvalidStructuredOutput(
                "the OpenAI response was truncated at the token limit, so the batch is incomplete",
                details={"code": "MT_INVALID_STRUCTURED_OUTPUT", "provider": self.name, "finish_reason": "length"},
            )

        parsed = coerce_translations(
            parse_json_text(content),
            payload.segment_ids,
            max_chars_per_segment=self.capability.max_chars_per_segment,
        )
        usage = document.get("usage") or {}
        return ProviderResponse(
            translations=parsed.translations,
            usage=Usage(
                requests=1,
                input_chars=batch.input_chars,
                output_chars=sum(len(value) for value in parsed.translations.values()),
                input_tokens=_as_int(usage.get("prompt_tokens")),
                output_tokens=_as_int(usage.get("completion_tokens")),
                latency_ms=response.latency_ms,
            ),
            model=str(document.get("model") or self.model_name),
            raw=document if isinstance(document, dict) else None,
        )


def _temperature(tone: str) -> float:
    from ..languages import resolve_tone

    return resolve_tone(tone).temperature


def _as_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None
