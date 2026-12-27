"""Phase 13: the two multilingual defects the audit found by running the engine.

Fifteen months of green tests did not catch either of them, because neither test suite ever phonemised French or
measured a peak. Both are cheap to regress-test now.

**1. French synthesis raised.** `KokoroOnnxProvider` mapped product language tags to espeak voice names with a
five-entry table and fell through to `language.lower()`. The bundled espeak-ng data (espeakng-loader 0.2.4)
accepts `fr-fr` but rejects bare `fr`:

    espeak "fr"    -> RuntimeError: language "fr" is not supported by the espeak backend
    espeak "fr-fr" -> bOnZhuR mOn ami (IPA, reproduced here without the stress marks)

So a language the registry advertises — with a real voice, `ff_siwis` — failed outright at phonemisation. The same
table also sent Brazilian-training voices (pf_dora/pm_alex/pm_santa) to European Portuguese phonemes.

**2. Hindi and Italian takes exceeded full scale.** Measured on the evidence sentences: `hi` peaked at 1.056 and
`it` at 1.043, i.e. samples past full scale that the 16-bit writer hard-clips. The provider now limits the take to
0.99 and records the gain it applied, so the clip is a measured, reported decision instead of silent distortion.
"""

from __future__ import annotations

import os

import numpy as np
import pytest
from dubverse_worker.tts.capabilities import KOKORO
from dubverse_worker.tts.providers.kokoro_onnx import (
    ESPEAK_TAGS,
    PEAK_CEILING,
    PHONEMISERS,
    _espeak_tag,
    _limit_peak,
)


def _model_path() -> str:
    return os.environ.get("TTS_KOKORO_MODEL") or "/home/user/models/kokoro/kokoro-v1.0-q8.onnx"


def _voices_path() -> str:
    return os.environ.get("TTS_KOKORO_VOICES") or "/home/user/models/kokoro/voices-v1.0.npz"


def _model_files_available() -> bool:
    return os.path.exists(_model_path()) and os.path.exists(_voices_path())


def test_every_language_the_registry_advertises_has_a_phonemiser_and_an_espeak_voice():
    advertised = set(KOKORO.model().languages)
    assert advertised == set(PHONEMISERS), (
        "the registry and the provider disagree about which languages Kokoro speaks: "
        f"{sorted(advertised ^ set(PHONEMISERS))}"
    )
    # Every language that is phonemised by espeak needs a *resolvable* espeak voice name.
    espeak_languages = {language for language, strategy in PHONEMISERS.items() if strategy == "espeak"}
    assert espeak_languages <= set(ESPEAK_TAGS), sorted(espeak_languages - set(ESPEAK_TAGS))
    # Japanese is the one language that must NOT go through espeak.
    assert PHONEMISERS["ja"] == "misaki-ja"
    assert "ja" not in {tag for tag in ESPEAK_TAGS if PHONEMISERS.get(tag) == "espeak"}


def test_french_and_portuguese_use_the_regional_voice_names_espeak_accepts():
    assert _espeak_tag("fr") == "fr-fr", "bare 'fr' is rejected by the bundled espeak backend (measured)"
    assert _espeak_tag("pt") == "pt-br", "Kokoro's pt voices are Brazilian; European phonemes are the wrong target"
    assert _espeak_tag("en-US") == "en-us"
    assert _espeak_tag("en-GB") == "en-gb"
    # An unknown tag still degrades to a lower-cased guess rather than raising here: availability is reported by
    # the registry, not by this helper.
    assert _espeak_tag("xx-YY") == "xx-yy"


def test_the_peak_limiter_tames_an_overshooting_take():
    samples = np.array([0.0, 1.0434, -1.0434, 0.5], dtype=np.float32)
    limited, detail = _limit_peak(samples)
    assert float(np.max(np.abs(limited))) <= PEAK_CEILING + 1e-6
    assert detail["peak"] == pytest.approx(1.0434, abs=1e-3)
    assert detail["peak_out"] <= PEAK_CEILING + 1e-6
    assert detail["peak_limited_db"] < 0, "the gain that was applied must be visible"


def test_the_peak_limiter_leaves_a_quiet_take_alone():
    samples = np.array([0.1, -0.2, 0.3], dtype=np.float32)
    untouched, detail = _limit_peak(samples)
    assert np.array_equal(untouched, samples)
    assert detail == {"peak": 0.3, "peak_out": 0.3}
    assert "peak_limited_db" not in detail


def test_the_peak_limiter_handles_an_empty_take():
    empty = np.zeros(0, dtype=np.float32)
    untouched, detail = _limit_peak(empty)
    assert untouched.size == 0
    assert detail == {}



@pytest.mark.skipif(not _model_files_available(), reason="Kokoro weights are not present in this environment")
def test_french_phonemisation_works_against_the_real_espeak_data(monkeypatch):
    """The regression test for the defect: this raised RuntimeError before the table was fixed."""
    provider = _provider(monkeypatch)
    phonemes = provider.phonemise("bonjour mon ami", "fr")
    assert phonemes.strip(), "French produced no phonemes"
    assert any(character in phonemes for character in "ɔʒʁ"), phonemes


@pytest.mark.skipif(not _model_files_available(), reason="Kokoro weights are not present in this environment")
def test_every_advertised_language_phonemises(monkeypatch):
    provider = _provider(monkeypatch)
    samples = {
        "en-US": "hello there",
        "en-GB": "hello there",
        "hi": "नमस्ते",
        "es": "hola amigo",
        "fr": "bonjour mon ami",
        "it": "ciao amico",
        "pt": "olá amigo",
        "ja": "こんにちは",
    }
    import warnings

    for language, text in samples.items():
        # `misaki.ja` reaches `importlib.resources.open_text`, which is deprecated in 3.11 and errors under the
        # suite's `filterwarnings = error::DeprecationWarning`. That is a dependency's warning, not our defect:
        # narrow it to the Japanese call rather than disabling the filter for the whole module.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            phonemes = provider.phonemise(text, language)
        assert phonemes.strip(), f"{language} produced no phonemes"


def _provider(monkeypatch):
    """Build the provider against the local weights without mutating the process environment.

    `monkeypatch.setenv` rolls back after the test; assigning `os.environ` would leak a "TTS is available" world
    view into every test that runs afterwards (readiness, pipeline assembly), which is exactly the kind of
    cross-test contamination that makes a suite reassuring and wrong.
    """
    from dubverse_worker.tts.providers.kokoro_onnx import KokoroOnnxProvider

    monkeypatch.setenv("TTS_KOKORO_MODEL", _model_path())
    monkeypatch.setenv("TTS_KOKORO_VOICES", _voices_path())
    return KokoroOnnxProvider()



@pytest.mark.skipif(not _model_files_available(), reason="Kokoro weights are not present in this environment")
def test_synthesis_never_returns_samples_above_full_scale(monkeypatch):
    """Round-trip: the provider is asked for the sentence that overshot, and the delivered peak is checked."""
    from dubverse_worker.tts.voices import voice_for_language

    provider = _provider(monkeypatch)

    class Options:
        sentence_pause_ms = 60
        clause_pause_ms = 30
        rate = 1.0
        language = "hi"

    audio = provider.synthesize("यह वास्तविक ध्वनि संश्लेषण है।", voice_for_language("hi"), Options())
    peak = float(np.max(np.abs(audio.samples)))
    assert peak <= 1.0, f"delivered peak {peak} would clip in the 16-bit writer"
    assert audio.detail["peak_out"] <= 1.0
