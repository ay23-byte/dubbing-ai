"""ElevenLabs multilingual speech — the hosted path that can also clone.

Two facts decide how this adapter is written. The request is `POST /v1/text-to-speech/{voice_id}` with an
`xi-api-key` header and a JSON body carrying the text, the model id and voice settings (stability, similarity,
style); the response is raw PCM when `output_format=pcm_24000`, so we ask for that and read integers.

Cloning exists on this vendor, and that is exactly why the adapter accepts a `require_consent` callback: a
cloned voice id from this provider is refused unless our own consent record covers it. The vendor's own
verification is not treated as a substitute — we cannot read it, so we do not rely on it.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from ..audio import decode_pcm16, decode_wav
from ..capabilities import ELEVENLABS
from ..types import ConsentRequired, ProviderFailed, VoiceSpec
from .base import HttpVoiceProvider, SynthesizedAudio


class ElevenLabsProvider(HttpVoiceProvider):
    def __init__(
        self,
        api_key: str,
        *,
        consent_check: Any = None,
        output_format: str = "pcm_24000",
        **kwargs: Any,
    ) -> None:
        super().__init__(api_key, capability=ELEVENLABS, **kwargs)
        self.output_format = output_format
        self.consent_check = consent_check

    def synthesize(self, text: str, voice: VoiceSpec, options: Any, *, phonemes: str | None = None) -> SynthesizedAudio:
        ready, reason = self.available()
        if not ready:
            raise ProviderFailed(reason, details={"code": "TTS_PROVIDER_NOT_CONFIGURED", "provider": self.name})
        if getattr(voice, "kind", "stock") == "cloned":
            if self.consent_check is None:
                raise ConsentRequired(
                    "a cloned voice needs a consent record, and no consent registry was wired into this provider",
                    details={"code": "TTS_CONSENT_REQUIRED", "voice_id": voice.id},
                )
            self.consent_check(voice)
        voice_key = voice.id.split(":", 1)[1] if ":" in voice.id else voice.id
        body = {
            "text": text,
            "model_id": self.model,
            "voice_settings": {
                "stability": 0.5,
                "similarity_boost": 0.75,
                "style": 0.0,
                "use_speaker_boost": True,
            },
        }
        url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice_key}?output_format={self.output_format}"
        _status, _headers, data = self._request(url, headers={"xi-api-key": self.api_key}, body=body)
        if self.output_format.startswith("pcm"):
            rate = int(self.output_format.split("_")[-1]) if self.output_format.split("_")[-1].isdigit() else 24000
            samples, sample_rate = decode_pcm16(data, rate)
        else:
            samples, sample_rate = decode_wav(data)
        return SynthesizedAudio(
            samples=np.asarray(samples, dtype=np.float32),
            sample_rate=sample_rate,
            provider=self.name,
            model=self.model,
            characters=len(text),
            detail={"format": self.output_format, "voice": voice_key},
        )
