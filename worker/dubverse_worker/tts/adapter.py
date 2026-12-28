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

    def synthesize(
        self,
        text: str,
        *,
        language: str,
        voice: str = "default",
        destination: Path,
        rate: float = 1.0,
    ) -> Path:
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

        # Synthesise in the *voice's* language, not the requested one. They differ only when the requested
        # language has no native voice (Hinglish is spoken with English voices): the phonemiser must match
        # the voice, or the engine pronounces the line with the wrong phoneme set and produces noise.
        spoken_as = spec.language or language
        requested_rate = float(max(0.85, min(1.35, rate or 1.0)))
        provider, audio = self.chain.synthesize(
            text, spec, SynthesisOptions(language=spoken_as, voice_id=spec.id, rate=requested_rate)
        )
        write_wav(destination, audio.samples, audio.sample_rate)
        self.last = {
            "provider": getattr(provider, "name", "unknown"),
            "requested_language": language,
            "spoken_as": spoken_as,
            "model": getattr(provider, "model", ""),
            "voice_id": spec.id,
            "sample_rate": audio.sample_rate,
            "duration_seconds": round(len(audio.samples) / audio.sample_rate, 3),
            "characters": len(text.strip()),
            # Recorded because a dub that hits its slot by making the voice talk fast is a real trade-off,
            # not a free win: the report has to be able to say which segments were sped up at generation.
            "requested_rate": round(requested_rate, 3),
        }
        return Path(destination)

    def provenance(self) -> dict:
        return dict(self.last)
