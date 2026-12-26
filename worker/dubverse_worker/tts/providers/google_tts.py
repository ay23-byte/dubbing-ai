"""Google Cloud Text-to-Speech (Chirp3-HD / Neural2 / WaveNet).

`POST https://texttospeech.googleapis.com/v1/text:synthesize` with `input.text`, `voice.languageCode`,
`voice.name` and `audioConfig` (LINEAR16, sample rate, speaking rate). The key goes in the `x-goog-api-key`
header — never in the query string, where it would end up in every access log.

The response wraps base64-encoded LINEAR16 audio in JSON, which is decoded into samples. SSML would be the
native way to express our pauses and emphasis; this adapter sends plain text on purpose, because our own
prosody layer already decided the pacing and two layers of pacing fight each other.
"""

from __future__ import annotations

import base64
import json
from typing import Any

import numpy as np

from ..audio import decode_pcm16
from ..capabilities import GOOGLE_CLOUD
from ..types import ProviderFailed, VoiceSpec
from .base import HttpVoiceProvider, SynthesizedAudio


class GoogleTtsProvider(HttpVoiceProvider):
    def __init__(self, api_key: str, **kwargs: Any) -> None:
        super().__init__(api_key, capability=GOOGLE_CLOUD, **kwargs)
        self.base_url = self.base_url or "https://texttospeech.googleapis.com/v1/text:synthesize"

    def synthesize(self, text: str, voice: VoiceSpec, options: Any, *, phonemes: str | None = None) -> SynthesizedAudio:
        ready, reason = self.available()
        if not ready:
            raise ProviderFailed(reason, details={"code": "TTS_PROVIDER_NOT_CONFIGURED", "provider": self.name})
        language = getattr(options, "language", "en-US")
        model = self.capability().model(self.model)
        body = {
            "input": {"text": text},
            "voice": {"languageCode": language, "name": voice.id.split(":", 1)[1] if ":" in voice.id else ""},
            "audioConfig": {
                "audioEncoding": "LINEAR16",
                "sampleRateHertz": model.sample_rate,
                "speakingRate": round(max(0.25, min(4.0, float(getattr(options, "rate", 1.0)))), 3),
            },
        }
        if not body["voice"]["name"]:
            body["voice"].pop("name")
        _status, _headers, data = self._request(
            self.base_url, headers={"x-goog-api-key": self.api_key}, body=body
        )
        try:
            payload = json.loads(data.decode("utf-8"))
            audio_b64 = payload["audioContent"]
        except (json.JSONDecodeError, KeyError, UnicodeDecodeError) as error:
            raise ProviderFailed(
                f"{self.name} returned no audioContent: {data[:200]!r}",
                details={"code": "TTS_PROVIDER_ERROR", "provider": self.name},
            ) from error
        samples, sample_rate = decode_pcm16(base64.b64decode(audio_b64), model.sample_rate)
        return SynthesizedAudio(
            samples=np.asarray(samples, dtype=np.float32),
            sample_rate=sample_rate,
            provider=self.name,
            model=self.model,
            characters=len(text),
            detail={"voice": voice.id},
        )
