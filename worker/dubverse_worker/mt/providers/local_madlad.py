"""MADLAD-400 adapter: translation on our own hardware, Apache-2.0 weights.

Why this model and not NLLB-200: MADLAD-400's weights are Apache-2.0, so they may ship in a commercial
product; NLLB-200 is CC-BY-NC and is forbidden in the production path by `docs/ARCHITECTURE.md` §2.3
(rule R8). `MT_PROVIDER=nllb` is refused by name in `registry.py` rather than silently remapped.

The adapter is deliberately strict about *availability*:

  * weights must be present on disk (`MT_MADLAD_MODEL_PATH`); nothing is downloaded at request time,
    because a translation request is not the place to discover that the host has no network;
  * construction and `validate()` never load weights: they check the checkpoint path and that
    `transformers` is importable, so `/ready` can answer cheaply. The weights are loaded once, on the
    first translation request, and a missing stack raises `MT_PROVIDER_NOT_CONFIGURED` — never a
    half-run batch;
  * decoding is one segment at a time (a seq2seq model has no document context), with the MADLAD target
    token prefix `<2xx>`, and glove-style batching is not attempted because ordering bugs there produce
    subtle mismatches between segments.

Its cost is compute, so `pricing="free"` in the registry: the run report records tokens and seconds
instead of dollars.
"""

from __future__ import annotations

import time
from typing import Any

from ..capabilities import MADLAD, ProviderAvailability, ProviderCapability
from ..prompts import PromptPayload
from ..types import (
    BatchRequest,
    InvalidStructuredOutput,
    MtError,
    ProviderResponse,
    UnsupportedLanguage,
    Usage,
)

#: MADLAD-400 language tokens for the languages we claim. Languages absent here are refused rather than
#: guessed: sending `<2en>` for Hindi would translate *into* English and look like a wrong translation.
MADLAD_CODES: dict[str, str] = {
    "en": "en",
    "hi": "hi",
    "ja": "ja",
    "es": "es",
    "fr": "fr",
    "de": "de",
    "ko": "ko",
    "ar": "ar",
    "pt": "pt",
    "bn": "bn",
    "ta": "ta",
    "te": "te",
}


class LocalMadladProvider:
    """Seq2seq translation with a locally present checkpoint."""

    name = "madlad"

    def __init__(
        self,
        *,
        model: str | None = None,
        model_path: str | None = None,
        device: str = "cpu",
        capability: ProviderCapability = MADLAD,
        pipeline_factory: Any | None = None,
    ) -> None:
        self.capability = capability
        self.model_spec = capability.model(model)
        self.model_name = self.model_spec.name
        self.model_path = model_path
        self.device = device
        self._pipeline = None
        #: Building the HF pipeline is deferred: an injected factory wins, otherwise the weights load
        #: once on the first request. Construction must stay cheap for `/ready`.
        self._factory = pipeline_factory

    def _configuration_problem(self) -> str | None:
        """What is missing, in the operator's terms, or None when the adapter could run."""
        from pathlib import Path

        if not self.model_path:
            return "MT_MADLAD_MODEL_PATH is not set: a local checkpoint is required"
        if not Path(self.model_path).exists():
            return f"the MADLAD-400 checkpoint at {self.model_path} does not exist"
        if self._factory is not None:
            return None
        try:
            import transformers  # type: ignore[import-not-found]  # noqa: F401
        except Exception as error:  # pragma: no cover - depends on the host
            return f"transformers is not installed, so local MADLAD-400 cannot run: {str(error)[:160]}"
        return None

    def _load_transformers_pipeline(self):
        problem = self._configuration_problem()
        if problem is not None:
            raise MtError(
                problem,
                details={"code": "MT_PROVIDER_NOT_CONFIGURED", "provider": self.name},
            )
        from transformers import pipeline  # type: ignore[import-not-found]

        device = -1 if self.device == "cpu" else 0
        return lambda: pipeline("translation", model=self.model_path, device_map=None, device=device)

    def _pipeline_instance(self):
        if self._pipeline is None:
            if self._factory is None:
                self._factory = self._load_transformers_pipeline()
            self._pipeline = self._factory()  # type: ignore[operator]
        return self._pipeline

    def validate(self) -> ProviderAvailability:
        """Cheap check: the checkpoint path and the import stack, not a weight load."""
        problem = self._configuration_problem()
        if problem is not None:
            return ProviderAvailability(
                name=self.name,
                configured=bool(self.model_path),
                available=False,
                detail=problem,
                model=self.model_name,
                missing=["checkpoint"],
            )
        return ProviderAvailability(
            name=self.name,
            configured=True,
            available=True,
            detail=f"{self.model_name} ready at {self.model_path} (weights load on first request)",
            model=self.model_name,
        )

    def translate(self, batch: BatchRequest, *, prompt: PromptPayload | None = None) -> ProviderResponse:
        try:
            target_code = MADLAD_CODES[batch.target_language]
        except KeyError as error:
            raise UnsupportedLanguage(
                f"MADLAD-400 has no target token for {batch.target_language!r} in this build",
                details={"code": "MT_UNSUPPORTED_LANGUAGE", "language": batch.target_language},
            ) from error

        engine = self._pipeline_instance()
        started = time.monotonic()
        mapped: dict[int, str] = {}
        for segment in batch.segments:
            # MADLAD-400 is trained on the `<2xx> sentence` form; the token selects the target language.
            output = engine(f"<2{target_code}> {segment.source_text}")
            text = _first_text(output)
            if not text:
                raise InvalidStructuredOutput(
                    f"the local model produced no text for segment {segment.segment_id}",
                    details={"code": "MT_EMPTY_OUTPUT", "provider": self.name, "id": segment.segment_id},
                )
            mapped[segment.segment_id] = text

        elapsed_ms = (time.monotonic() - started) * 1000.0
        return ProviderResponse(
            translations=mapped,
            usage=Usage(
                requests=1,
                input_chars=sum(len(segment.source_text) for segment in batch.segments),
                output_chars=sum(len(value) for value in mapped.values()),
                latency_ms=elapsed_ms,
            ),
            model=self.model_name,
            detected_source_language=batch.source_language,
        )


def _first_text(output: Any) -> str:
    """`transformers` returns `[{translation_text: ...}]`; some versions return `[{"generated_text": ...}]`."""
    if isinstance(output, list) and output:
        entry = output[0]
        if isinstance(entry, dict):
            for key in ("translation_text", "generated_text"):
                if isinstance(entry.get(key), str):
                    return entry[key].strip()
    if isinstance(output, dict):
        for key in ("translation_text", "generated_text"):
            if isinstance(output.get(key), str):
                return output[key].strip()
    return ""
