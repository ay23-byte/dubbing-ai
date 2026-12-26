"""Chatterbox Multilingual — the cloning-capable path, which refuses here for two independent reasons.

1. **No weights.** The checkpoint lives on a model host this deployment cannot reach. The adapter does not
   pretend otherwise: `available()` is `False` with that exact reason, and `synthesize()` raises
   `TTS_MODEL_UNAVAILABLE`. This is why `TTS_CLONING_DISABLED` is the honest status of personalised voices
   in this environment rather than a working feature with a hidden gap.

2. **No consent, no clone.** Even with weights present, a reference-audio render requires a verified consent
   record (`tts/consent.py`) whose scope covers this language and project, and whose owner is the person
   being cloned. The check happens *before* the model is loaded, so a misconfigured deployment cannot clone
   first and ask later.

When weights do exist the call is `ChatterboxTTS.from_pretrained(...)` then `generate(text, audio_prompt_path=…)`
— that code is written against the documented interface, and is untested here for the reason above. It is
marked as such in the registry (`notes`) instead of being described as verified.
"""

from __future__ import annotations

import os
from typing import Any

import numpy as np

from ..capabilities import CHATTERBOX, ProviderCapability
from ..consent import ConsentRegistry, assert_ownership
from ..types import ModelUnavailable, ProviderFailed, UnsupportedLanguage, VoiceSpec
from .base import SynthesizedAudio


class ChatterboxProvider:
    """Local, cloning-capable, consent-gated."""

    name = "chatterbox"

    def __init__(
        self,
        model_dir: str | None = None,
        *,
        consent: ConsentRegistry | None = None,
        model: str | None = None,
        workspace_id: str = "",
        project_id: int | None = None,
        purpose: str = "dubbing",
    ) -> None:
        self.model_dir = (model_dir or os.environ.get("TTS_CHATTERBOX_MODEL_DIR", "")).strip()
        self.consent = consent or ConsentRegistry()
        self.model = model or CHATTERBOX.default_model
        self.workspace_id = workspace_id
        self.project_id = project_id
        self.purpose = purpose
        self._model: Any = None

    def capability(self) -> ProviderCapability:
        return CHATTERBOX

    def available(self) -> tuple[bool, str]:
        if not self.model_dir:
            return False, (
                "TTS_CHATTERBOX_MODEL_DIR is not set; the Chatterbox weights are not reachable from this "
                "deployment, so cloning is disabled rather than approximated"
            )
        if not os.path.exists(self.model_dir):
            return False, f"the Chatterbox model directory does not exist: {self.model_dir}"
        return True, "Chatterbox weights are present"

    # -- consent ----------------------------------------------------------

    def require_consent(self, voice: VoiceSpec, *, language: str, requested_speaker: str | None = None):
        """Every cloning render passes through here. A missing record is a refusal, not a warning."""
        record = self.consent.require(
            workspace_id=self.workspace_id,
            voice_id=voice.id,
            language=language,
            project_id=self.project_id,
            requested_speaker=requested_speaker,
            purpose=self.purpose,
        )
        assert_ownership(requested_speaker or record.owner_name, record)
        return record

    # -- synthesis --------------------------------------------------------

    def synthesize(
        self,
        text: str,
        voice: VoiceSpec,
        options: Any,
        *,
        phonemes: str | None = None,
        requested_speaker: str | None = None,
        reference_audio_path: str | None = None,
    ) -> SynthesizedAudio:
        language = getattr(options, "language", "")
        if language not in CHATTERBOX.model().languages:
            raise UnsupportedLanguage(
                f"chatterbox does not speak {language!r}",
                details={"code": "TTS_UNSUPPORTED_LANGUAGE", "language": language},
            )
        # Consent is checked before the model is loaded: a deployment without weights still refuses an
        # unauthorised clone, and a deployment with weights refuses it just as fast.
        self.require_consent(voice, language=language, requested_speaker=requested_speaker)
        ready, reason = self.available()
        if not ready:
            raise ModelUnavailable(reason, details={"code": "TTS_MODEL_UNAVAILABLE", "provider": self.name})
        if not reference_audio_path:
            raise ProviderFailed(
                "a cloned voice needs its authorised reference audio; none was stored for this voice",
                details={"code": "TTS_PROVIDER_ERROR", "stage": "reference_audio"},
            )
        model = self._load()
        try:
            wav = model.generate(text, audio_prompt_path=reference_audio_path)  # pragma: no cover - no weights
        except Exception as error:  # pragma: no cover - no weights here
            raise ProviderFailed(
                f"chatterbox failed: {error}", details={"code": "TTS_PROVIDER_ERROR", "provider": self.name}
            ) from error
        samples = np.asarray(getattr(wav, "squeeze", lambda: wav)(), dtype=np.float32).reshape(-1)
        return SynthesizedAudio(
            samples=samples,
            sample_rate=CHATTERBOX.model().sample_rate,
            provider=self.name,
            model=self.model,
            characters=len(text),
            detail={"cloned": True, "reference_audio": os.path.basename(reference_audio_path)},
        )

    def _load(self):  # pragma: no cover - weights absent in this environment
        if self._model is not None:
            return self._model
        try:
            from chatterbox.mtl_tts import ChatterboxMultilingualTTS
        except ImportError as error:
            raise ModelUnavailable(
                "the chatterbox package is not installed",
                details={"code": "TTS_MODEL_UNAVAILABLE", "missing": "chatterbox-tts"},
            ) from error
        self._model = ChatterboxMultilingualTTS.from_pretrained(device="cpu")
        return self._model
