"""Phase 14.12: speaker identity across ASR → MT → TTS.

The attributor is not a diarisation service and does not pretend to be one. These tests pin exactly what it
does claim: two voices with clearly different pitch are separated; one voice is never split; a span it cannot
pitch inherits the majority label instead of inventing a speaker.
"""

from __future__ import annotations

import numpy as np
import pytest
from dubverse_worker.audio.speakers import MIN_HZ, attribute, estimate_pitch

RATE = 16_000


def tone(hz: float, seconds: float, *, amplitude: float = 0.4) -> np.ndarray:
    t = np.arange(int(seconds * RATE)) / RATE
    return amplitude * np.sin(2 * np.pi * hz * t)


def test_pitch_of_a_pure_tone_is_the_tone() -> None:
    assert estimate_pitch(tone(120.0, 1.0), RATE) == pytest.approx(120.0, rel=0.06)


def test_silence_has_no_pitch() -> None:
    assert estimate_pitch(np.zeros(RATE, dtype=np.float64), RATE) is None
    assert estimate_pitch(tone(150.0, 0.01), RATE) is None  # shorter than one frame


def test_two_voices_are_separated_by_pitch() -> None:
    # Three spans: low, high, low. Two clusters, ~2x apart.
    spans = [(0.0, 1.0), (1.0, 2.0), (2.0, 3.0)]
    audio = np.concatenate([tone(110.0, 1.0), tone(220.0, 1.0), tone(112.0, 1.0)])
    result = attribute(spans, audio, RATE)
    assert result.speakers == 2
    assert result.labels == ("SPK_1", "SPK_2", "SPK_1")
    assert result.separation_ratio == pytest.approx(2.0, rel=0.1)
    assert result.method == "pitch-autocorrelation-2means"


def test_one_voice_is_never_split() -> None:
    spans = [(0.0, 1.0), (1.0, 2.0), (2.0, 3.0), (3.0, 4.0)]
    audio = np.concatenate([tone(140.0, 1.0) for _ in range(4)])
    result = attribute(spans, audio, RATE)
    assert result.speakers == 1
    assert set(result.labels) == {"SPK_1"}
    assert "one speaker" in result.reason or "do not form two groups" in result.reason


def test_closer_pitches_are_refused_as_evidence() -> None:
    spans = [(0.0, 1.0), (1.0, 2.0), (2.0, 3.0), (3.0, 4.0)]
    audio = np.concatenate([tone(150.0, 1.0), tone(150.0, 1.0), tone(170.0, 1.0), tone(170.0, 1.0)])
    result = attribute(spans, audio, RATE)
    assert result.speakers == 1
    assert "1." in result.reason or "differ" in result.reason


def test_an_unpitched_span_inherits_the_majority_label() -> None:
    spans = [(0.0, 1.0), (1.0, 2.0), (2.0, 2.2), (2.2, 3.2), (3.2, 4.2)]
    audio = np.concatenate(
        [tone(110.0, 1.0), tone(220.0, 1.0), np.zeros(int(0.2 * RATE)), tone(112.0, 1.0), tone(108.0, 1.0)]
    )
    result = attribute(spans, audio, RATE)
    assert result.speakers == 2
    assert result.labels[2] == "SPK_1"  # silence joins the majority (low) cluster
    assert len(result.labels) == len(spans)


def test_attribution_serialises_for_evidence() -> None:
    result = attribute([(0.0, 1.0), (1.0, 2.0)], np.concatenate([tone(100.0, 1.0), tone(200.0, 1.0)]), RATE)
    payload = result.as_dict()
    assert payload["speakers"] == 2
    assert payload["pitches_hz"][0] == pytest.approx(100.0, rel=0.1)
    assert isinstance(payload["separation_ratio"], float)


def test_low_frequencies_below_the_search_range_are_not_reported() -> None:
    # A 40 Hz tone is below MIN_HZ: the autocorrelation finds the first in-range multiple, never the true 40 Hz.
    assert MIN_HZ == 70.0
    value = estimate_pitch(tone(40.0, 1.0), RATE)
    assert value is None or value >= MIN_HZ
