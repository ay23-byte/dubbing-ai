"""Phase 11 regressions: the three defects the acceptance matrix exposed.

Each test here exists because a real acceptance run failed, and each one fails again if the fix is
reverted:

  1. the product could not synthesise Hinglish at all — `hi-Latn` is one of the five advertised target
     languages, but no stock voice speaks it, so `assign_voices` raised `UnsupportedLanguage` and the
     whole dub failed at `synthesize` (a journey no unit test covered, because every unit test picked a
     language that has a voice);
  2. the subtitle writer emitted a zero-length cue when the previous caption already reached the end of
     the media, and the render verifier then refused the render — correctly, but the cause was ours;
  3. a render failure reported only the gate's name, so an operator could not see why.
"""

from __future__ import annotations

import numpy as np
import pytest
from dubverse_worker.render import subtitles
from dubverse_worker.tts.voices import (
    SUPPORTED_LANGUAGES,
    UnsupportedLanguage,
    assign_voices,
    voice_for_language,
    voice_language_for,
)

# --------------------------------------------------------------------------------------------------
# 1. Hinglish dubbing
# --------------------------------------------------------------------------------------------------


def test_hinglish_is_spoken_with_hindi_voices_and_says_so():
    assignment = assign_voices(["SPK_1"], "hi-Latn", seed="phase11")["SPK_1"]
    assert assignment.voice_id.startswith("kokoro:")
    # Hindi pronunciation uses the native Hindi phonemiser after script conversion.
    assert voice_language_for("hi-Latn") == "hi"
    assert assignment.language == "hi-Latn"
    assert "no stock voice speaks hi-Latn" in assignment.rule


def test_native_hinglish_adapter_preserves_script(tmp_path):
    from types import SimpleNamespace

    from dubverse_worker.tts.adapter import SynthesisAdapter

    class TestChain:
        def synthesize(self, text, spec, options):
            assert options.language == "hi"
            assert any("\u0900" <= char <= "\u097f" for char in text)
            return SimpleNamespace(name="test"), SimpleNamespace(samples=np.zeros(2400), sample_rate=24000)

    adapter = SynthesisAdapter(TestChain())
    adapter.synthesize("namaste", language="hi-Latn", destination=tmp_path / "latin.wav")
    assert adapter.last["normalisation"]["script_adapted"]
    adapter.synthesize("नमस्ते", language="hi-Latn", destination=tmp_path / "hindi.wav")
    assert not adapter.last["normalisation"]["script_adapted"]


def test_a_language_with_its_own_voice_is_not_redirected():
    for language in SUPPORTED_LANGUAGES:
        assert voice_language_for(language) == language
        assert assign_voices(["SPK_1"], language)["SPK_1"].language == language


def test_an_unknown_language_is_still_refused_rather_than_silently_spoken_as_english():
    assert voice_language_for("fr-CA") == "fr-CA"
    with pytest.raises(UnsupportedLanguage):
        assign_voices(["SPK_1"], "fr-CA")
    with pytest.raises(UnsupportedLanguage):
        voice_for_language("fr-CA")


def test_hinglish_assignment_is_deterministic_across_runs():
    first = assign_voices(["SPK_1", "SPK_2"], "hi-Latn", seed="phase11")
    second = assign_voices(["SPK_1", "SPK_2"], "hi-Latn", seed="phase11")
    assert {key: value.voice_id for key, value in first.items()} == {
        key: value.voice_id for key, value in second.items()
    }
    # Two speakers get two voices, which is the point of assigning rather than reusing one.
    assert first["SPK_1"].voice_id != first["SPK_2"].voice_id


# --------------------------------------------------------------------------------------------------
# 2. Subtitles at the end of the media
# --------------------------------------------------------------------------------------------------


def _segments(*spans):
    return [
        {
            "start_ms": start,
            "end_ms": end,
            "translated_text": f"line {index}",
            "source_text": f"line {index}",
        }
        for index, (start, end) in enumerate(spans, start=1)
    ]


def test_a_caption_that_starts_at_the_end_of_the_media_is_dropped_not_written_empty():
    # The exact shape the ja/es acceptance cases produced: a segment that spills past the final frame
    # while the previous caption already ends there.
    cues = subtitles.build_cues(
        _segments((0, 14_000), (14_000, 29_999), (29_999, 36_000)),
        language="ja",
        duration_ms=30_000.0,
    )
    assert cues
    for cue in cues:
        assert cue.end_ms > cue.start_ms, f"cue {cue.index} has no duration"
        assert cue.end_ms <= 30_000


def test_the_verified_gate_passes_on_those_cues():
    cues = subtitles.build_cues(
        _segments((0, 14_000), (14_000, 29_999), (29_999, 36_000)),
        language="ja",
        duration_ms=30_000.0,
    )
    gate = subtitles.validate_cues(cues, duration_ms=30_000.0)
    assert gate["passed"], gate["problems"]


def test_a_cue_is_still_grown_to_the_minimum_reading_time_when_there_is_room():
    cues = subtitles.build_cues(_segments((1_000, 1_010)), language="en-US", duration_ms=30_000.0)
    assert len(cues) == 1
    assert cues[0].end_ms - cues[0].start_ms >= subtitles.MIN_CUE_MS
