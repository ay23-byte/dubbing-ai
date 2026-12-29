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


def _speakable(text: str, language: str) -> tuple[str, dict]:
    """Apply the text normaliser, and record what it changed.

    Failure to normalise must never fail a synthesis: the normaliser refuses empty or oversized input, and a
    stage that already has text should speak it rather than raise. The fallback is recorded instead.
    """
    try:
        from .text import normalize

        normalized = normalize(text, language)
    except Exception as error:
        return text, {"applied": False, "reason": f"{type(error).__name__}: {error}"}
    return normalized.spoken, {
        "applied": True,
        "rules": list(normalized.rules),
        "warnings": list(normalized.warnings),
        "spoken_characters": len(normalized.spoken),
    }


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

        # The phonemiser must match the voice. Romanized Hindi is a writing system, not
        # an English pronunciation, so convert it before handing it to a Hindi voice.
        spoken_as = spec.language or language
        requested_rate = float(max(0.85, min(1.35, rate or 1.0)))
        # Phase 15.04-15.06: normalise before speaking. The engine (`tts.synth`) has always done this, but the
        # adapter the production stages use went straight to the provider, so "₹1,299", "3/4", "API" and
        # "priya@example.com" reached the model exactly as written and were read as glyphs or skipped.
        text_for_speech = text
        script_adapted = False
        if language == "hi-Latn" and spoken_as == "hi":
            from ..mt.transliterate import to_devanagari

            # The translation stage may already provide canonical Devanagari;
            # do not convert it back and forth through a lossy Latin spelling.
            if not any("\u0900" <= char <= "\u097f" for char in text):
                text_for_speech = to_devanagari(text).text
                script_adapted = True
        spoken_text, normalisation = _speakable(text_for_speech, spoken_as)
        normalisation["script_adapted"] = script_adapted
        provider, audio = self.chain.synthesize(
            spoken_text, spec, SynthesisOptions(language=spoken_as, voice_id=spec.id, rate=requested_rate)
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
            "normalisation": normalisation,
        }
        return Path(destination)

    def provenance(self) -> dict:
        return dict(self.last)
