"""Phase 15.16 audio repair: clicks, clipping, silence and the spectral picture.

The functions are judged on two things at once: that they remove the defect, and that they leave clean audio
alone. A repair that shortens the file or smears a clean passage is worse than the defect it fixes.
"""

from __future__ import annotations

import numpy as np
from dubverse_worker.audio.cleanup import (
    clean,
    detect_clicks,
    detect_clipping,
    repair_clipping,
    silence_intervals,
    spectral_report,
)

RATE = 16000


def _tone(seconds: float = 2.0, frequency: float = 220.0, amplitude: float = 0.2) -> np.ndarray:
    t = np.arange(int(seconds * RATE)) / RATE
    return (amplitude * np.sin(2 * np.pi * frequency * t)).astype(np.float32)


def test_a_single_click_is_found_and_repaired_without_changing_length() -> None:
    audio = _tone()
    damaged = audio.copy()
    damaged[8000] = 0.95

    report = detect_clicks(damaged, RATE)
    assert report.count == 1, report

    result = clean(damaged, RATE)

    assert result.samples.size == damaged.size
    assert result.clicks.repaired == 1
    # The repair is local: the sample is gone and the neighbourhood is untouched.
    assert abs(result.samples[8000]) < 0.4
    assert np.allclose(result.samples[7000:7900], damaged[7000:7900], atol=1e-6)


def test_clean_audio_is_left_exactly_alone() -> None:
    audio = _tone()
    result = clean(audio, RATE)
    assert result.changed is False
    assert np.allclose(result.samples, audio, atol=1e-9)


def test_a_short_clipped_run_is_bridged_and_a_long_one_is_reported() -> None:
    audio = _tone(amplitude=0.5)
    damaged = audio.copy()
    damaged[4000:4004] = 1.0  # limiter overshoot: repairable
    damaged[9000:9120] = 1.0  # a clipped syllable: not repairable

    report = detect_clipping(damaged)
    assert report.clipped_samples >= 124
    assert len(report.runs) == 2

    repaired, after = repair_clipping(damaged, report)

    assert after.repaired == 1
    assert after.unrepaired_samples == 120
    assert repaired.size == damaged.size
    assert np.max(np.abs(repaired[4000:4004])) < 1.0


def test_silence_is_measured_in_intervals_not_guessed() -> None:
    speech = _tone(1.0, amplitude=0.3)
    gap = np.zeros(int(0.8 * RATE), dtype=np.float32)
    audio = np.concatenate([speech, gap, speech])

    intervals = silence_intervals(audio, RATE, min_seconds=0.35)

    assert len(intervals) == 1
    start, end = intervals[0]
    assert 0.35 <= end - start <= 1.2


def test_the_spectral_report_says_where_the_energy_is() -> None:
    report = spectral_report(_tone(1.0, frequency=1000.0), RATE)

    assert report["status"] == "MEASURED"
    # A 1 kHz tone must land in the mid band, not in the air band.
    assert report["band_share"]["mid_300_2000"] > 0.9
    assert 900 < report["centroid_hz"] < 1100
