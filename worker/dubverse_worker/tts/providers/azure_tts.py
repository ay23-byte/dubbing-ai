"""Azure AI Speech (neural voices) over its REST endpoint.

Azure wants SSML, not JSON, and its output format is chosen by header
(`X-Microsoft-OutputFormat: riff-24khz-16bit-mono-pcm`), so the body is built here and the response is a WAV
file. Speaking rate and pauses go into the SSML `<prosody>` element, which means our own pacing decisions are
expressed natively for once.

The subscription key travels in `Ocp-Apim-Subscription-Key`. A missing key or a zero spend cap refuses before
any request is made, exactly like the other hosted providers.
"""

from __future__ import annotations

from typing import Any
from xml.sax.saxutils import escape

import numpy as np

from ..audio import decode_wav
from ..capabilities import AZURE
from ..text import strip_markup
from ..types import ProviderFailed, VoiceSpec
from .base import HttpVoiceProvider, SynthesizedAudio


class AzureTtsProvider(HttpVoiceProvider):
    def __init__(self, api_key: str, *, region: str = "eastus", **kwargs: Any) -> None:
        super().__init__(api_key, capability=AZURE, **kwargs)
        self.region = region
        self.base_url = self.base_url or f"https://{region}.tts.speech.microsoft.com/cognitiveservices/v1"

    def _ssml(self, text: str, voice_name: str, language: str, rate: float, pause_ms: int) -> str:
        rate_percent = int(round((rate - 1.0) * 100))
        pauses = f'<break time="{max(0, pause_ms)}ms"/>'
        return (
            f'<speak version="1.0" xml:lang="{language}">'
            f'<voice name="{escape(voice_name)}">'
            f'<prosody rate="{rate_percent:+d}%">{escape(strip_markup(text))}</prosody>'
            f"{pauses}"
            "</voice></speak>"
        )

    def synthesize(self, text: str, voice: VoiceSpec, options: Any, *, phonemes: str | None = None) -> SynthesizedAudio:
        ready, reason = self.available()
        if not ready:
            raise ProviderFailed(reason, details={"code": "TTS_PROVIDER_NOT_CONFIGURED", "provider": self.name})
        language = getattr(options, "language", "en-US")
        voice_name = voice.id.split(":", 1)[1] if ":" in voice.id else voice.id
        body = self._ssml(
            text,
            voice_name,
            language,
            float(getattr(options, "rate", 1.0)),
            int(getattr(options, "sentence_pause_ms", 250)),
        ).encode("utf-8")
        headers = {
            "Ocp-Apim-Subscription-Key": self.api_key,
            "Content-Type": "application/ssml+xml",
            "X-Microsoft-OutputFormat": "riff-24khz-16bit-mono-pcm",
            "User-Agent": "dubverse-tts",
        }
        status, _response_headers, data = self.transport.post(
            self.base_url, headers=headers, body=body, timeout=self.timeout
        )
        if status != 200 or not data:
            raise ProviderFailed(
                f"{self.name} returned {status}", details={"code": "TTS_PROVIDER_ERROR", "status": status}
            )
        samples, sample_rate = decode_wav(data)
        return SynthesizedAudio(
            samples=np.asarray(samples, dtype=np.float32),
            sample_rate=sample_rate,
            provider=self.name,
            model=self.model,
            characters=len(text),
            detail={"voice": voice_name, "region": self.region},
        )
