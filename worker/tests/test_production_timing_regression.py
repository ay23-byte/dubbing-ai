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


def test_measured_overrun_retranslates_and_checkpoints_actual_spoken_cues(tmp_path):
    from dubverse_worker.mt.duration import acceptable, concise_source
    from dubverse_worker.mt.types import TranslationSegment

    original = "आपका टिकट 1234 भेज दिया गया था।"
    revised = "आपका टिकट 1234 भेजा गया।"
    source = "Your ticket 1234 was sent."
    row = TranslationSegment(5, 0, 0, 1000, source, "en")
    assert not acceptable(row, original, "टिकट भेजा गया।", target="hi", glossary=None,
                          original_back=source, candidate_back=source)
    assert concise_source("This is Alex calling from customer service.", "en") == "Alex from customer service."
    calls = []

    class TestTTS:
        def synthesize(self, text, *, language, voice, destination, rate):
            calls.append((text, rate))
            seconds = 0.95 if text == revised else 1.35
            samples = np.arange(round(24000 * seconds))
            write_wav(destination, 0.15 * np.sin(samples * 0.1), 24000)

    class TestMT:
        def duration_candidates(self, **kwargs):
            assert kwargs["source_text"] == source
            assert kwargs["slot_ms"] == 1000
            return [revised]

    context = StageContext(
        job_id="fit", project_id=1, workspace_id="test", work_dir=tmp_path,
        payload={"source_language": "en", "target_language": "hi"},
        outputs={
            "translate": {"segments": [{"index": 5, "start_ms": 0, "end_ms": 850, "speaker": "A",
                                       "source_text": source, "translated_text": original}]},
            "validate": {"duration_seconds": 1.0}, "extract": {"duration_seconds": 1.0},
        },
    )
    with patch.object(
        production, "_adapter", side_effect=lambda _context, kind: TestTTS() if kind == "tts" else TestMT()
    ):
        synthesis = production.synthesize(context)
    assert synthesis["clips"][0]["duration_repair"]["selected_ms"] == 950.0
    assert synthesis["segments"][0]["translated_text"] == revised
    assert context.output("translate")["segments"][0]["translated_text"] == original
    context.outputs["synthesize"] = synthesis
    assert production.effective_translation(context)[0]["translated_text"] == revised
    assert not production.align(context)["regenerate"]
    assert calls[-1] == (revised, 1.12)


def test_unresolved_overrun_still_fails_alignment(tmp_path):
    class TestTTS:
        def synthesize(self, text, *, language, voice, destination, rate):
            samples = np.arange(32000)
            write_wav(destination, 0.15 * np.sin(samples * 0.1), 24000)

    class TestMT:
        def duration_candidates(self, **kwargs):
            return ["दूसरा वाक्य।"]

    context = StageContext(
        job_id="fit", project_id=1, workspace_id="test", work_dir=tmp_path,
        payload={"source_language": "en", "target_language": "hi"},
        outputs={
            "translate": {"segments": [{"index": 5, "start_ms": 0, "end_ms": 850,
                                       "source_text": "A sentence.", "translated_text": "एक वाक्य।"}]},
            "validate": {"duration_seconds": 1.0}, "extract": {"duration_seconds": 1.0},
        },
    )
    with patch.object(
        production, "_adapter", side_effect=lambda _context, kind: TestTTS() if kind == "tts" else TestMT()
    ):
        synthesis = production.synthesize(context)
    assert synthesis["clips"][0]["duration_repair"]["selected_ms"] is None
    assert synthesis["segments"][0]["translated_text"] == "एक वाक्य।"
    context.outputs["synthesize"] = synthesis
    assert production.align(context)["regenerate"]


def test_japanese_calendar_numbers_preserve_date_and_id():
    from dubverse_worker.mt.duration import acceptable, calendar_facts, compact_target
    from dubverse_worker.mt.types import TranslationSegment

    source = "Your order 56789 was shipped on 9 May and arrives on Friday."
    original = "あなたの注文56789は5月9日に送られており、金曜日に到着します。"
    candidate = compact_target(original, "ja", source_text=source)
    assert candidate == "ご注文56789は5月9日発送、金曜到着です。"
    assert calendar_facts(source, "en") == calendar_facts(candidate, "ja")
    row = TranslationSegment(2, 0, 0, 3000, source, "en")
    assert acceptable(row, original, candidate, target="ja", glossary=None,
                      original_back=source, candidate_back=source)
    for changed in (candidate.replace("5月", "6月"), candidate.replace("9日", "8日"),
                    candidate.replace("56789", "56788")):
        assert not acceptable(row, original, changed, target="ja", glossary=None,
                              original_back=source, candidate_back=source)


def test_pause_compaction_only_removes_quiet_interior_and_preserves_voice():
    from dubverse_worker.audio.cleanup import compact_internal_pauses

    sr = 24000
    voice = np.sin(np.arange(sr) * 0.1) * 0.2
    # 350ms silence in the middle, 200ms at the edges: only 230ms interior removable.
    edge = np.zeros(sr // 5)
    middle = np.zeros(int(sr * 0.35))
    signal = np.concatenate((edge, voice, middle, voice, edge))
    compacted, report = compact_internal_pauses(signal, sr, remove_ms=1000)
    assert report["removed_ms"] == 230
    assert np.array_equal(compacted, np.concatenate((edge, voice, np.zeros(int(sr * 0.12)), voice, edge)))
    # A voiced or breathy interval above the peak floor must stay intact.
    voiced_pause = np.full(int(sr * 0.35), 0.015)
    signal = np.concatenate((voice, voiced_pause, voice))
    compacted, report = compact_internal_pauses(signal, sr, remove_ms=1000)
    assert report["removed_ms"] == 0
    assert np.array_equal(compacted, signal)


def test_hindi_time_variants_keep_facts_and_object_markers():
    from dubverse_worker.mt.duration import calendar_facts, hindi_time_variants

    line = "पार्सल 56789 9 मई को भेजा गया और शुक्रवार को पहुंचता है।"
    forms = hindi_time_variants(line)
    assert len(forms) == 3
    assert forms[0] == "पार्सल 56789 9 मई भेजा गया और शुक्रवार पहुंचता है।"
    assert all(calendar_facts(form, "hi") == calendar_facts(line, "hi") for form in forms)
    assert hindi_time_variants("सीमा को भेजा गया।") == []
    assert hindi_time_variants("सोमवार को छुट्टी है।") == []
