"""Production timing regressions; test doubles are confined to the TTS boundary."""
from unittest.mock import patch

import numpy as np

from dubverse_worker.audio.align import AlignOptions, TimedSegment, available_slots_ms, plan
from dubverse_worker.media.extract import write_wav
from dubverse_worker.orchestrator import production
from dubverse_worker.orchestrator.stages import StageContext


def test_last_take_can_use_measured_trailing_silence():
    rows = [TimedSegment(7, 100, 700, "SPK_1", clip_ms=850)]
    options = AlignOptions()
    assert available_slots_ms(rows, options, 1100) == {7: 1000}
    result = plan(rows, 24000, options, source_duration_ms=1100)
    assert not result.regenerate
    placement = result.placements[0].as_dict(24000)
    assert placement["start_sample"] == 2400
    assert placement["length_samples"] == 20400
    assert result.stats["duration_preserved"]


def test_synthesis_refits_overflow_and_keeps_segment_identity(tmp_path):
    calls = []

    class TestTTS:
        def synthesize(self, text, *, language, voice, destination, rate):
            calls.append((text, voice, rate))
            # At natural speed the first take needs more than the permitted
            # synthesis acceleration; at the cap the residual can fit.
            seconds = 1.2 if rate == 1.0 else 1.02
            samples = np.arange(round(24000 * seconds))
            write_wav(destination, 0.15 * np.sin(samples * 0.1), 24000)

    rows = [
        {"index": 7, "start_ms": 0, "end_ms": 900, "speaker": "A", "translated_text": "first line"},
        {"index": 9, "start_ms": 1060, "end_ms": 1960, "speaker": "B", "translated_text": "second line"},
    ]
    context = StageContext(
        job_id="test", project_id=1, workspace_id="test", work_dir=tmp_path,
        payload={"target_language": "en", "speaker_voices": {"A": "voice-a", "B": "voice-b"}},
        outputs={"translate": {"segments": rows}, "validate": {"duration_seconds": 2.1},
                 "extract": {"duration_seconds": 2.06}},
    )
    with patch.object(production, "_adapter", return_value=TestTTS()):
        synthesis = production.synthesize(context)
    assert [row["index"] for row in synthesis["clips"]] == [7, 9]
    assert [row["slot_ms"] for row in synthesis["clips"]] == [1000, 1000]
    assert [row["rate"] for row in synthesis["clips"]] == [1.12, 1.12]
    assert all(row["refit"]["requested"] for row in synthesis["clips"])
    assert calls == [
        ("first line", "voice-a", 1.0), ("first line", "voice-a", 1.12),
        ("second line", "voice-b", 1.0), ("second line", "voice-b", 1.12),
    ]
    context.outputs["synthesize"] = synthesis
    alignment = production.align(context)
    assert not alignment["regenerate"]
    assert [row["segment_id"] for row in alignment["placements"]] == [7, 9]
    assert all(row["length_samples"] <= 24000 for row in alignment["placements"])
