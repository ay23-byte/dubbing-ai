"""OpenAI speech synthesis (`gpt-4o-mini-tts`).

Request shape (documented interface, exercised here only through a fake transport): `POST
/v1/audio/speech` with the model, the input text, a built-in voice name, `response_format: "wav"`, a speed
multiplier and — on the newer model — free-text `instructions` that carry our style prompt. The response is
audio bytes, which we decode and then measure like any other provider's output.

No cloning endpoint is used, so this provider never needs a consent record. Its voice list is fixed by the
vendor and lives in `voices.py`-style configuration only if we ship it; today the registry lists the model
without voices, which means `resolve_voice` refuses an OpenAI voice id rather than inventing names.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from ..audio import decode_pcm16, decode_wav
from ..capabilities import OPENAI_TTS
from ..types import ProviderFailed, VoiceSpec
from .base import HttpVoiceProvider, SynthesizedAudio

#: Vendor voice names. They are not in our stock bank because each one needs a licence review before it can
#: be offered; the names are here so a deliberate enablement is one line rather than a guess.
OPENAI_VOICES = ("alloy", "ash", "ballad", "coral", "echo", "fable", "nova", "onyx", "sage", "shimmer")


class OpenAiTtsProvider(HttpVoiceProvider):
    """Hosted synthesis. Fails closed without a key and a spend cap."""

    def __init__(self, api_key: str, **kwargs: Any) -> None:
        super().__init__(api_key, capability=OPENAI_TTS, **kwargs)
        self.base_url = self.base_url or "https://api.openai.com/v1/audio/speech"

    def synthesize(self, text: str, voice: VoiceSpec, options: Any, *, phonemes: str | None = None) -> SynthesizedAudio:
        ready, reason = self.available()
        if not ready:
            raise ProviderFailed(reason, details={"code": "TTS_PROVIDER_NOT_CONFIGURED", "provider": self.name})
        name = voice.id.split(":", 1)[1] if ":" in voice.id else voice.id
        if name not in OPENAI_VOICES:
            raise ProviderFailed(
                f"{self.name} has no voice named {name!r}",
                details={"code": "TTS_VOICE_UNKNOWN", "known": list(OPENAI_VOICES)},
            )
        body: dict[str, Any] = {
            "model": self.model,
            "input": text,
            "voice": name,
            "response_format": "wav",
            "speed": round(max(0.25, min(4.0, float(getattr(options, "rate", 1.0)))), 3),
        }
        style = getattr(options, "style", "") or _style_for(getattr(options, "emotion", "neutral"))
        if style:
            body["instructions"] = style
        status, _headers, data = self._request(
            self.base_url,
            headers={"Authorization": f"Bearer {self.api_key}"},
            body=body,
        )
        try:
            samples, sample_rate = decode_wav(data)
        except Exception:
            samples, sample_rate = decode_pcm16(data, self.capability().model(self.model).sample_rate)
        return SynthesizedAudio(
            samples=np.asarray(samples, dtype=np.float32),
            sample_rate=sample_rate,
            provider=self.name,
            model=self.model,
            characters=len(text),
            detail={"status": status, "voice": name},
        )


def _style_for(emotion: str) -> str:
    """Turn an emotional register into the plain-language instruction the vendor model accepts."""
    return {
        "neutral": "",
        "warm": "Speak warmly, as a helpful colleague.",
        "friendly": "Speak in a friendly, conversational way.",
        "excited": "Speak with energy and enthusiasm.",
        "calm": "Speak calmly and slowly.",
        "serious": "Speak in a serious, measured tone.",
        "urgent": "Speak quickly and clearly, with urgency.",
        "sad": "Speak softly and slowly.",
    }.get(emotion, "")
