"""The synthesis adapter the pipeline sees.

`pipeline.py` knows only `TtsAdapter.synthesize(text, language=…, voice=…, destination=…) -> Path`. This
module satisfies that protocol with the Phase 05 engine: the provider chain picks a runnable synthesiser,
`assign_voices` picks a licensed voice for the language when the caller does not name one, and the audio is
written as 16-bit PCM WAV.

Why it exists: until Phase 11 the orchestrator returned `MissingAdapter` for TTS even though a working
engine was installed, so `synthesize` could never run in a job and no acceptance run could produce a real
dub. The adapter closes that gap without weakening any guard — a voice the licence registry does not know
is refused, and an unsupported language raises rather than being spoken with the wrong phonemiser.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from ..media.extract import write_wav
from .registry import ProviderChain
from .types import SynthesisOptions
from .voices import assign_voices, resolve_voice


@dataclass
class SynthesisAdapter:
    """Adapter over the provider chain, keeping the last call's provenance for the report."""

    chain: ProviderChain
    name: str = "tts"
    last: dict = field(default_factory=dict)

    def synthesize(self, text: str, *, language: str, voice: str = "default", destination: Path) -> Path:
        if not (text or "").strip():
            raise ValueError("refusing to synthesise empty text")
        voice_id = (voice or "default").strip()
        if voice_id in {"", "default", "auto"}:
            # Deterministic assignment: same language and speaker seed give the same voice across runs,
            # which is what makes a repeated acceptance run comparable to the first.
            assignment = assign_voices(["SPK_1"], language, seed="phase11")
            spec = resolve_voice(assignment["SPK_1"].voice_id)
        else:
            spec = resolve_voice(voice_id)

        provider, audio = self.chain.synthesize(
            text, spec, SynthesisOptions(language=language, voice_id=spec.id)
        )
        write_wav(destination, audio.samples, audio.sample_rate)
        self.last = {
            "provider": getattr(provider, "name", "unknown"),
            "model": getattr(provider, "model", ""),
            "voice_id": spec.id,
            "sample_rate": audio.sample_rate,
            "duration_seconds": round(len(audio.samples) / audio.sample_rate, 3),
            "characters": len(text.strip()),
        }
        return Path(destination)

    def provenance(self) -> dict:
        return dict(self.last)
