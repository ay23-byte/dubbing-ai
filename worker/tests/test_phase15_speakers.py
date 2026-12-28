"""Phase 15 speaker work: pitch-first diarization, attribution scoring, and timing semantics.

The old clustering asked "does this feature matrix separate into two clouds?" and, on the repository's own
multi-speaker fixture, answered no. These tests pin the behaviour that replaced it, using synthetic voices so
they run anywhere: two clearly different fundamentals with different spectral envelopes must become two
speakers, and one voice — including one whose second harmonic is louder than its fundamental — must stay one.
"""

from __future__ import annotations

import math

import numpy as np
from dubverse_worker.asr.diarization import diarize_segments, fundamental_contour
from dubverse_worker.asr.types import AsrSegment
from dubverse_worker.qa.metrics import segment_timing, speaker_attribution

RATE = 16000


def _voice(seconds: float, f0: float, tilt: float, *, amplitude: float = 0.25) -> np.ndarray:
    """A crude but sufficient voice: a harmonic stack with a decaying spectral envelope."""
    t = np.arange(int(seconds * RATE)) / RATE
    signal = np.zeros_like(t)
    for harmonic in range(1, 12):
        frequency = f0 * harmonic
        if frequency > RATE / 2:
            break
        signal += (harmonic ** (-tilt)) * np.sin(2 * math.pi * frequency * t)
    # Syllabic amplitude modulation, so the signal looks like speech to a windowed analysis.
    envelope = 0.55 + 0.45 * np.sin(2 * math.pi * 3.1 * t) ** 2
    return (amplitude * signal / (np.max(np.abs(signal)) + 1e-9) * envelope).astype(np.float32)


def _segments(spans: list[tuple[float, float]]) -> list[AsrSegment]:
    return [
        AsrSegment(index=index, start=start, end=end, text=f"line {index}")
        for index, (start, end) in enumerate(spans)
    ]


def test_two_voices_with_different_pitch_become_two_speakers() -> None:
    low = _voice(3.0, 95.0, 1.1)
    high = _voice(3.0, 210.0, 0.6)
    gap = np.zeros(int(0.5 * RATE), dtype=np.float32)
    samples = np.concatenate([low, gap, high, gap, low, gap, high])
    spans, cursor = [], 0.0
    for block in (low, gap, high, gap, low, gap, high):
        spans.append((cursor, cursor + block.size / RATE))
        cursor += block.size / RATE

    result = diarize_segments(_segments(spans), samples, RATE)

    assert result.speakers == 2, result.as_record()
    labels = [segment.speaker for segment in result.segments]
    # Spans alternate voice / gap, so the two blocks of each voice are at even indices and must agree.
    assert labels[0] == labels[4]
    assert labels[2] == labels[6]
    assert labels[0] != labels[2]


def test_one_voice_stays_one_speaker() -> None:
    voice = _voice(8.0, 120.0, 1.0)
    gap = np.zeros(int(0.5 * RATE), dtype=np.float32)
    samples = np.concatenate([voice, gap, voice])
    spans = [(0.0, 8.0), (8.5, 16.5)]

    result = diarize_segments(_segments(spans), samples, RATE)

    assert result.speakers == 1, result.as_record()


def test_a_strong_second_harmonic_is_not_a_second_speaker() -> None:
    """The octave error this pipeline had to survive: an estimate that doubles looks like a new person."""
    t = np.arange(int(6 * RATE)) / RATE
    signal = 0.2 * np.sin(2 * math.pi * 110 * t) + 0.6 * np.sin(2 * math.pi * 220 * t)
    voice = signal.astype(np.float32)
    contour = fundamental_contour(voice, RATE)

    assert contour.size > 0
    # The first strong autocorrelation peak, not the loudest one: the estimate stays near the fundamental.
    assert float(np.median(contour)) < 160.0, float(np.median(contour))


def test_attribution_scores_a_single_label_against_a_two_speaker_fixture() -> None:
    spans = [
        {"start": 0.0, "end": 3.0, "speaker": "SPK_1", "text": "a"},
        {"start": 3.0, "end": 12.0, "speaker": "SPK_2", "text": "b"},
    ]
    correct = [
        {"start": 0.2, "end": 2.8, "speaker": "SPK_1"},
        {"start": 3.4, "end": 11.8, "speaker": "SPK_2"},
    ]
    collapsed = [dict(row, speaker="SPK_1") for row in correct]

    assert speaker_attribution(correct, spans)["accuracy"] == 1.0
    # One label for two voices scores the share of the fixture it happens to match — not 1.0, which is what
    # the Phase 11 check ("did the dub invent a label?") reported.
    accuracy = speaker_attribution(collapsed, spans)["accuracy"]
    assert 0.4 < accuracy < 0.8, accuracy


def test_timing_counts_overflow_but_not_a_line_that_ends_early() -> None:
    placements = [
        # Ends 500 ms early: correct dubbing, the pause belongs after the line.
        {"segment_id": 1, "start_ms": 0.0, "end_ms": 1500.0, "clip_ms": 2000.0, "rate": 1.0, "action": "padded"},
        # Runs 300 ms past its slot even after the bounded stretch.
        {"segment_id": 2, "start_ms": 2500.0, "end_ms": 4800.0, "clip_ms": 2000.0, "rate": 1.08, "action": "stretched"},
        # Perfect fit inside the bound.
        {"segment_id": 3, "start_ms": 5000.0, "end_ms": 7000.0, "clip_ms": 2000.0, "rate": 1.08, "action": "stretched"},
    ]
    record = segment_timing(placements, stretch_bound=0.08)

    assert record["status"] == "MEASURED"
    assert record["shorter_than_slot"] == 1
    assert record["overflow_segments"] == 1
    # The median is zero because ending early is correct behaviour: a pause belongs after the line.
    assert record["duration_error_ms_median"] == 0.0
