"""Kokoro-82M on onnxruntime — the provider that actually speaks in this environment.

Why this model, in one line: it is **Apache-2.0 including the voice bank**, it covers English, Hindi,
Japanese, Spanish (plus French, Italian and Portuguese), it runs on 2 CPU cores without a GPU, and it is
small enough (92 MB quantised) to fetch rather than vendor into a repository.

The model itself has no idea how to read text. Phonemes come from two places, and they are not
interchangeable:

  * **Japanese** uses `misaki`'s G2P, which is what that checkpoint was trained on. It *requires* it:
    espeak-ng's Japanese phonemisation produces phonemes the model was never trained on and renders the
    same sentence 2.8x too long (measured — see docs/PHASE_05_TTS_EVALUATION.md).
  * **English** would prefer `misaki`'s G2P too, but it needs a spaCy pipeline that cannot be fetched in
    this environment (spaCy models are distributed from a host this deployment cannot reach). English
    therefore uses espeak-ng phonemes, which is the same phoneme family Kokoro was trained on, with our own
    normaliser supplying the number/abbreviation handling spaCy would have done. The intelligibility of the
    result is not assumed: it is measured by re-recognising the audio in the QA stage.
  * **Hindi, Spanish, French, Italian, Portuguese** are espeak-ng phonemes, which is how those voices were
    trained. espeak-ng is GPL-3.0 and is used as a phonemiser here; it is not a voice a customer hears.

Prosody: Kokoro exposes a speaking rate and a pause length, nothing else. Emotion is therefore expressed
through rate and pausing by the engine, and the run report says so instead of implying the model acts on it.
"""

from __future__ import annotations

import os
import threading
from typing import Any

import numpy as np

from ..capabilities import KOKORO, ProviderCapability
from ..types import ModelUnavailable, ProviderFailed, UnsupportedLanguage, UnsupportedVoice, VoiceSpec
from .base import SynthesizedAudio

#: Language tags Kokoro v1.0 speaks, mapped to the phonemiser that checkpoint expects.
PHONEMISERS: dict[str, str] = {
    "en-US": "espeak",
    "en-GB": "espeak",
    "ja": "misaki-ja",
    "hi": "espeak",
    "es": "espeak",
    "fr": "espeak",
    "it": "espeak",
    "pt": "espeak",
}

_LOAD_LOCK = threading.Lock()
_LOADED: dict[tuple[str, str], Any] = {}


def _load_kokoro(model_path: str, voices_path: str):
    """Load (and cache) the ONNX session. Loading 92 MB once is fine; once per segment is not."""
    key = (model_path, voices_path)
    with _LOAD_LOCK:
        if key in _LOADED:
            return _LOADED[key]
        try:
            from kokoro_onnx import Kokoro
        except ImportError as error:  # pragma: no cover - exercised only when the extra is missing
            raise ModelUnavailable(
                "kokoro-onnx is not installed: pip install 'kokoro-onnx' onnxruntime",
                details={"code": "TTS_MODEL_UNAVAILABLE", "missing": "kokoro_onnx"},
            ) from error
        instance = Kokoro(model_path, voices_path)
        _LOADED[key] = instance
        return instance


#: A take quieter than this is not limited: the peaks downstream are the mixer's problem, not the provider's.
PEAK_CEILING = 0.99


def _limit_peak(samples: np.ndarray) -> tuple[np.ndarray, dict[str, float]]:
    """Scale a take so it cannot exceed full scale, and say that you did.

    Measured, not assumed: the Hindi voice (`hf_alpha`) is the one that overshoots — the same sentence that
    peaks at 0.53 in English and Spanish peaks at **1.147** in Hindi, i.e. twelve samples past full scale.
    Writing that to 16-bit PCM hard-clips it (and the engine's own `audio.metrics` then reports a non-zero
    clipping ratio, correctly). A take a provider hands out should fit; so the provider fits it, and records
    the gain it applied in `detail["peak_limited_db"]` instead of hiding it.
    """
    if samples.size == 0:
        return samples, {}
    peak = float(np.max(np.abs(samples)))
    if peak <= 1.0 or peak == 0.0:
        return samples, {"peak": round(peak, 4), "peak_out": round(peak, 4)}
    gain = PEAK_CEILING / peak
    limited = (samples * gain).astype(np.float32)
    return limited, {
        "peak": round(peak, 4),
        "peak_out": round(float(np.max(np.abs(limited))), 4),
        "peak_limited_db": round(20.0 * float(np.log10(gain)), 2),
    }


class KokoroOnnxProvider:
    """Local, CPU-only, no network, no key."""

    name = "kokoro"

    def __init__(
        self,
        model_path: str | None = None,
        voices_path: str | None = None,
        *,
        model: str | None = None,
    ) -> None:
        self.model_path = (model_path or os.environ.get("TTS_KOKORO_MODEL", "")).strip()
        self.voices_path = (voices_path or os.environ.get("TTS_KOKORO_VOICES", "")).strip()
        entry = KOKORO.model(model)
        self.model = entry.name
        self.sample_rate = entry.sample_rate
        self._g2p: dict[str, Any] = {}

    # -- contract ---------------------------------------------------------

    def capability(self) -> ProviderCapability:
        return KOKORO

    def available(self) -> tuple[bool, str]:
        if not self.model_path or not self.voices_path:
            return False, (
                "TTS_KOKORO_MODEL and TTS_KOKORO_VOICES must point at the fetched ONNX model and voice "
                "bank (see worker/dubverse_worker/tts/fetch_models.py)"
            )
        for label, path in (("model", self.model_path), ("voices", self.voices_path)):
            if not os.path.exists(path):
                return False, f"the Kokoro {label} file does not exist: {path}"
        return True, "local ONNX model present"

    def _instance(self):
        ready, reason = self.available()
        if not ready:
            raise ModelUnavailable(reason, details={"code": "TTS_MODEL_UNAVAILABLE", "provider": self.name})
        return _load_kokoro(self.model_path, self.voices_path)

    # -- phonemisation ----------------------------------------------------

    def phonemise(self, text: str, language: str) -> str:
        """Text → phonemes with the G2P the checkpoint was trained on."""
        strategy = PHONEMISERS.get(language)
        if strategy is None:
            raise UnsupportedLanguage(
                f"kokoro does not speak {language!r}; it covers {', '.join(sorted(PHONEMISERS))}",
                details={"code": "TTS_UNSUPPORTED_LANGUAGE", "language": language},
            )
        if strategy == "espeak":
            return self._instance().tokenizer.phonemize(text, lang=_espeak_tag(language), norm=False)
        g2p = self._misaki(language, strategy)
        phonemes, _ = g2p(text)
        return phonemes

    def _misaki(self, language: str, strategy: str):
        if strategy in self._g2p:
            return self._g2p[strategy]
        try:
            if strategy == "misaki-ja":
                from misaki import ja

                g2p = ja.JAG2P()
            else:
                from misaki import en

                g2p = en.G2P(trf=False, british=language == "en-GB")
        except ImportError as error:  # pragma: no cover - dependency present in this environment
            raise ModelUnavailable(
                f"the {language} phonemiser is not installed: pip install 'misaki[{_misaki_extra(strategy)}]'",
                details={"code": "TTS_MODEL_UNAVAILABLE", "missing": f"misaki[{_misaki_extra(strategy)}]"},
            ) from error
        self._g2p[strategy] = g2p
        return g2p

    # -- synthesis --------------------------------------------------------

    def synthesize(
        self,
        text: str,
        voice: VoiceSpec,
        options: Any,
        *,
        phonemes: str | None = None,
    ) -> SynthesizedAudio:
        instance = self._instance()
        key = voice.id.split(":", 1)[1] if ":" in voice.id else voice.id
        if key not in getattr(instance.voices, "files", []):
            raise UnsupportedVoice(
                f"the loaded voice bank has no voice named {key!r}",
                details={"code": "TTS_VOICE_UNKNOWN", "voice": voice.id},
            )
        spoken = phonemes if phonemes else self.phonemise(text, options.language)
        if not spoken:
            raise ProviderFailed(
                f"{self.name} produced no phonemes for {options.language}",
                details={"code": "TTS_PROVIDER_ERROR", "stage": "phonemisation"},
            )
        try:
            audio, sample_rate = instance.create(
                spoken,
                voice=key,
                speed=float(max(0.5, min(2.0, options.rate))),
                lang=_espeak_tag(options.language),
                is_phonemes=True,
                sentence_pause=max(0.0, options.sentence_pause_ms / 1000.0),
                clause_pause=max(0.0, options.clause_pause_ms / 1000.0),
            )
        except ValueError as error:
            raise ProviderFailed(
                f"{self.name} could not synthesise this segment: {error}",
                details={"code": "TTS_PROVIDER_ERROR", "provider": self.name},
            ) from error
        samples = np.asarray(audio, dtype=np.float32).reshape(-1)
        samples, limiter = _limit_peak(samples)
        return SynthesizedAudio(
            samples=samples,
            sample_rate=int(sample_rate or self.sample_rate),
            provider=self.name,
            model=self.model,
            phonemes=spoken,
            characters=len(text),
            detail={"phonemes": len(spoken), "voice": voice.id, **limiter},
        )


#: Product language code → the espeak-ng *voice* name that must phonemise it.
#:
#: These are not cosmetic aliases. Phase 13 measured the bundled espeak-ng data (espeakng-loader 0.2.4) and
#: found that the bare two-letter codes are rejected for the two languages whose voices are regional:
#:
#:     espeak "fr"     -> RuntimeError: language "fr" is not supported by the espeak backend
#:     espeak "fr-fr"  -> French phonemes for the same sentence (see the test, which asserts the output)
#:     espeak "pt"     -> European Portuguese phonemes for a Brazilian-trained voice (pf_dora/pm_alex/pm_santa)
#:     espeak "pt-br"  -> the Brazilian phonemes those checkpoints were trained on
#:
#: So French synthesis — a language the registry advertises and ff_siwis is voiced for — failed outright until
#: this map existed, and Portuguese was phonemised for the wrong continent. `es`, `it`, `hi`, `ja` are accepted
#: bare. `worker/tests/test_phase13_languages.py` re-runs this table against the installed espeak data.
ESPEAK_TAGS: dict[str, str] = {
    "en-US": "en-us",
    "en-GB": "en-gb",
    "hi": "hi",
    "es": "es",
    "ja": "ja",
    "fr": "fr-fr",
    "it": "it",
    "pt": "pt-br",
}


def _espeak_tag(language: str) -> str:
    """Kokoro/espeak language tag for a product language code."""
    return ESPEAK_TAGS.get(language, language.lower())


def _misaki_extra(strategy: str) -> str:
    return "ja" if strategy == "misaki-ja" else "en"
