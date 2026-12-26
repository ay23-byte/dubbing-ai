"""Translation provider adapters.

Each adapter owns one vendor's wire format and nothing else: it receives a provider-agnostic
`BatchRequest`/`PromptPayload`, and returns a `ProviderResponse` already paired back to segment ids.
Retries, fallbacks, validation, QA and costing live above them in `pipeline.py`, so an adapter stays
small enough to audit and a new vendor is a registration rather than a refactor.
"""

from __future__ import annotations

from .base import (
    ChainResult,
    FallbackChain,
    HttpResponse,
    RetryPolicy,
    Transport,
    UrllibTransport,
    parse_retry_after,
    raise_for_status,
)
from .deepl import DeepLProvider
from .gemini import GeminiProvider
from .google_cloud import GoogleCloudProvider
from .local_madlad import LocalMadladProvider
from .openai_chat import OpenAiChatProvider
from .script_variant import ScriptVariantProvider

__all__ = [
    "ChainResult",
    "DeepLProvider",
    "FallbackChain",
    "GeminiProvider",
    "GoogleCloudProvider",
    "HttpResponse",
    "LocalMadladProvider",
    "OpenAiChatProvider",
    "RetryPolicy",
    "ScriptVariantProvider",
    "Transport",
    "UrllibTransport",
    "parse_retry_after",
    "raise_for_status",
]
