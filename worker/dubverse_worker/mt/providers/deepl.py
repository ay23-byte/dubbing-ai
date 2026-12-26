"""DeepL API adapter.

The only adapter with a *native* register control (`formality`), which is why the capability registry
routes formal/casual jobs here when a deployment has a DeepL key. Facts the implementation depends on
(checked 2026-12-26):

  * `POST /v2/translate` with `Authorization: DeepL-Auth-Key <key>` and a form-encoded body; `text` is
    repeated once per segment and results come back **in the same order**;
  * `formality=more|less` is valid only for a subset of target languages (`capabilities.DEEPL
    .native_formality`); sending it for Hindi is rejected by the API, so the adapter omits it and says
    so in the run report instead of pretending register control happened;
  * `glossary_id` enforces terminology server-side — used when configured, because enforcement beats
    post-hoc verification;
  * language support is *discoverable* (`GET /v3/languages?resource=translate_text`) and includes
    per-language feature flags, so `refresh_languages()` can replace this build's static list with the
    vendor's live one. That is how a new DeepL language becomes usable without a code change.

There is no per-character list price for DeepL (it is subscription-based), so the cost report shows
`unknown` unless the deployment configures an effective rate — see `usage.py`.
"""

from __future__ import annotations

import urllib.parse

from ..capabilities import DEEPL, ProviderAvailability, ProviderCapability
from ..languages import resolve
from ..prompts import PromptPayload
from ..types import (
    BatchRequest,
    InvalidStructuredOutput,
    MtError,
    ProviderResponse,
    UnsupportedLanguage,
    Usage,
)
from .base import DEFAULT_TIMEOUT_SECONDS, Transport, UrllibTransport, raise_for_status

DEFAULT_BASE_URL = "https://api.deepl.com"

#: Tone → DeepL `formality` value. `neutral` sends nothing, which lets DeepL decide.
FORMALITY = {"formal": "more", "casual": "less"}


class DeepLProvider:
    """`POST /v2/translate`, results matched by position, with native formality and glossaries."""

    name = "deepl"

    def __init__(
        self,
        *,
        api_key: str,
        model: str | None = None,
        base_url: str = DEFAULT_BASE_URL,
        transport: Transport | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        capability: ProviderCapability = DEEPL,
        glossary_id: str | None = None,
    ) -> None:
        if not api_key:
            raise MtError(
                "no API key is configured for the DeepL provider",
                details={"code": "MT_PROVIDER_NOT_CONFIGURED", "provider": self.name},
            )
        self.capability = capability
        self.model_spec = capability.model(model)
        self.model_name = self.model_spec.name
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.transport: Transport = transport or UrllibTransport()
        self.timeout_seconds = timeout_seconds
        self.glossary_id = glossary_id
        self.languages: frozenset[str] = capability.languages
        self.formality_languages: frozenset[str] = capability.native_formality
        self._language_source = "static registry (2026-12-26)"

    def validate(self) -> ProviderAvailability:
        return ProviderAvailability(
            name=self.name,
            configured=True,
            available=True,
            detail=(
                f"{self.model_name}; {len(self.languages)} target languages from {self._language_source}; "
                f"native formality for {', '.join(sorted(self.formality_languages)) or 'none'}"
            ),
            model=self.model_name,
        )

    # ------------------------------------------------------------------ language discovery
    def refresh_languages(self, *, timeout: float | None = None) -> frozenset[str]:
        """Replace the static language list with DeepL's live one.

        Failure is not fatal: the static list stays in place and the run report records that discovery
        did not happen. A translation service being briefly unable to answer a discovery call is not a
        reason to refuse to translate.
        """
        response = self.transport.get(
            f"{self.base_url}/v3/languages?resource=translate_text",
            headers={"authorization": f"DeepL-Auth-Key {self.api_key}"},
            timeout=timeout or self.timeout_seconds,
        )
        raise_for_status(response, provider=self.name)
        document = response.json()
        discovered: set[str] = set()
        formality: set[str] = set()
        for entry in document if isinstance(document, list) else []:
            if not isinstance(entry, dict) or not entry.get("usable_as_target"):
                continue
            code = str(entry.get("lang") or "").lower()
            try:
                canonical = resolve(code).code
            except UnsupportedLanguage:
                continue  # DeepL supports languages we do not claim; that is fine and not an error
            discovered.add(canonical)
            if "formality" in (entry.get("features") or {}):
                formality.add(canonical)
        if discovered:
            self.languages = frozenset(discovered)
            self.formality_languages = frozenset(formality)
            self._language_source = f"live /v3/languages discovery ({len(discovered)} targets)"
        return self.languages

    # ------------------------------------------------------------------ translate
    def translate(self, batch: BatchRequest, *, prompt: PromptPayload | None = None) -> ProviderResponse:
        target = resolve(batch.target_language).code
        source = resolve(batch.source_language).code
        if target not in self.languages:
            raise MtError(
                f"DeepL does not translate into {target} according to {self._language_source}",
                details={"code": "MT_UNSUPPORTED_PAIR", "provider": self.name, "target": target},
            )
        fields: list[tuple[str, str]] = [
            ("target_lang", _deepl_code(target)),
            ("source_lang", _deepl_code(source)),
            ("tag_handling", "off"),
            ("preserve_formatting", "1"),
        ]
        formality = FORMALITY.get(batch.tone)
        if formality and target in self.formality_languages:
            fields.append(("formality", formality))
        if self.glossary_id:
            fields.append(("glossary_id", self.glossary_id))
        for segment in batch.segments:
            fields.append(("text", segment.source_text))

        body = urllib.parse.urlencode(fields).encode("utf-8")
        response = self.transport.post(
            f"{self.base_url}/v2/translate",
            headers={
                "authorization": f"DeepL-Auth-Key {self.api_key}",
                "content-type": "application/x-www-form-urlencoded",
            },
            body=body,
            timeout=self.timeout_seconds,
        )
        raise_for_status(response, provider=self.name)
        document = response.json()
        translations = (document or {}).get("translations") if isinstance(document, dict) else None
        if not isinstance(translations, list):
            raise InvalidStructuredOutput(
                "the DeepL response has no translations array",
                details={"code": "MT_INVALID_STRUCTURED_OUTPUT", "provider": self.name},
            )
        if len(translations) != len(batch.segments):
            # Positional matching means a count mismatch cannot be recovered safely.
            raise InvalidStructuredOutput(
                f"DeepL returned {len(translations)} translations for {len(batch.segments)} segments",
                details={
                    "code": "MT_INVALID_STRUCTURED_OUTPUT",
                    "provider": self.name,
                    "expected": len(batch.segments),
                    "got": len(translations),
                },
            )

        mapped: dict[int, str] = {}
        for segment, entry in zip(batch.segments, translations, strict=False):
            if not isinstance(entry, dict) or not isinstance(entry.get("text"), str):
                raise InvalidStructuredOutput(
                    f"the DeepL translation for segment {segment.segment_id} is malformed",
                    details={"code": "MT_INVALID_STRUCTURED_OUTPUT", "provider": self.name, "id": segment.segment_id},
                )
            mapped[segment.segment_id] = entry["text"].strip()

        detected = next(
            (
                str(entry.get("detected_source_language", "")).lower()
                for entry in translations
                if isinstance(entry, dict)
            ),
            "",
        )
        return ProviderResponse(
            translations=mapped,
            usage=Usage(
                requests=1,
                input_chars=sum(len(segment.source_text) for segment in batch.segments),
                output_chars=sum(len(value) for value in mapped.values()),
                latency_ms=response.latency_ms,
            ),
            model=self.model_name,
            raw=document if isinstance(document, dict) else None,
            detected_source_language=detected or None,
        )


def _deepl_code(code: str) -> str:
    """DeepL expects upper-case codes and has no romanised-Hindi target."""
    if code == "hi-Latn":
        raise MtError(
            "DeepL has no romanised-Hindi target",
            details={"code": "MT_UNSUPPORTED_PAIR", "provider": "deepl", "target": code},
        )
    return code.split("-")[0].upper()
