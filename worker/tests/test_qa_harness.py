"""Phase 11 — tests for the QA harness itself, and for the production stages it exercised.

The acceptance matrix is only evidence if the thing measuring it is correct. These tests hold the harness
to the rules the brief sets: a metric without a measurement is `BLOCKED` (never a pass), thresholds are
registered before a run and carry a justification, fixtures are reproducible, and the production bridges
that the pipeline needs (`asr` row shapes, `align`, `mix`) behave on real audio instead of only in a mock.

They are real where they can be: `align`/`mix`/`master` run the actual ffmpeg builds and the actual
algorithms against audio this file generates. Nothing here calls a paid provider.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import numpy as np
import pytest
from dubverse_worker.audio import loudness
from dubverse_worker.qa import fixtures, metrics, runner
from dubverse_worker.qa.runner import CaseResult

REPO = Path(__file__).resolve().parents[2]
THRESHOLDS = REPO / "docs" / "phase11" / "thresholds.json"


# --------------------------------------------------------------------------------------------------
# Thresholds: registered, justified, and not silently edited
# --------------------------------------------------------------------------------------------------


def test_every_threshold_has_a_bound_and_a_justification():
    document = json.loads(THRESHOLDS.read_text())
    limits = document["metrics"]
    assert len(limits) >= 13
    for name, limit in limits.items():
        assert limit.get("source"), f"{name} has no justification"
        assert len(str(limit["source"])) > 40, f"{name}'s justification is too thin to review"
        assert ("max" in limit) or ("min" in limit) or ("target" in limit), f"{name} has no bound"


def test_thresholds_are_stricter_than_or_equal_to_the_published_industry_defaults():
    """The audio bounds are tied to the mastering profiles, so a looser number would need a new profile."""
    limits = json.loads(THRESHOLDS.read_text())["metrics"]
    target = limits["integrated_lufs"]["target"]
    tolerance = limits["integrated_lufs"]["tolerance"]
    # The delivery profile is -14 LUFS (audio/master.py PROFILES["youtube"]); falling outside ±1 LU is a
    # mastering failure, not a measurement preference.
    assert (target, tolerance) == (-14.0, 1.0)
    assert limits["true_peak_dbtp"]["max"] <= -1.0


def test_the_threshold_file_is_the_one_the_manifest_digests():
    digest = hashlib.sha256(THRESHOLDS.read_bytes()).hexdigest()
    assert len(digest) == 64
    # run_case stamps this digest into every case record; the report quotes it. If the file changes, the
    # digest changes too — that is the point, and it is why the number is recorded rather than remembered.
    assert runner.threshold_digest() == digest


# --------------------------------------------------------------------------------------------------
# Fixtures: reproducible, and honest about what they contain
# --------------------------------------------------------------------------------------------------


def test_a_fixture_is_bit_identical_when_built_twice(tmp_path):
    first = fixtures.build_source_audio("en-US", 3.0, tmp_path / "a.wav")
    second = fixtures.build_source_audio("en-US", 3.0, tmp_path / "b.wav")
    assert first["sha256"] == second["sha256"]
    assert hashlib.sha256(Path(first["path"]).read_bytes()).hexdigest() == first["sha256"]
    assert first["reference_transcript"] == second["reference_transcript"]


def test_a_fixture_states_where_its_recording_came_from(tmp_path):
    fixture = fixtures.build_source_audio("ja", 3.0, tmp_path / "ja.wav")
    assert fixture["licence"], "a fixture must name its licence"
    assert fixture["construction"], "a fixture must say how it was made"
    assert fixture["sample_rate"] == fixtures.SOURCE_RATE_HZ
    assert fixture["reference_transcript"].strip()


def test_noisy_fixture_reports_the_snr_it_actually_achieved(tmp_path):
    fixture = fixtures.build_condition_audio("noisy", tmp_path / "noisy.wav", 12.0)
    # The SNR is measured from the rendered file, not assumed from the noise generator's setting.
    assert 3.0 <= fixture["measured_snr_db"] <= 20.0
    assert fixture["speech_rms_dbfs"] < 0.0


def test_educational_fixture_loops_its_reference_with_the_audio(tmp_path):
    import re

    from dubverse_worker.errors import ProviderNotConfigured

    try:
        fixture = fixtures.build_condition_audio("educational", tmp_path / "edu.wav", 30.0)
    except ProviderNotConfigured as unavailable:
        # Building this condition needs the local Kokoro weights; without them the condition is BLOCKED in
        # the acceptance run too, and the report says so rather than pretending the fixture exists.
        pytest.skip(f"no voice provider configured: {unavailable}")
    # Scoring one copy of the script against several repetitions produced WER > 1 in a smoke run; the
    # reference must repeat exactly as often as the audio does, and the record must say how often.
    looped = int(re.search(r"looped (\d+)x", fixture["construction"]).group(1))
    assert looped >= 2
    assert fixture["reference_transcript"].count(fixtures.EDUCATIONAL_SCRIPT) == looped


# --------------------------------------------------------------------------------------------------
# Metrics: numbers are compared by value, names by presence
# --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("reference", "hypothesis", "expected"),
    [
        (
            "Your order 48213 was shipped on 12 March.",
            "your order forty eight thousand two hundred thirteen was shipped on twelve march",
            1.0,
        ),
        ("Order 48213.", "order 48213.", 1.0),
        ("Order 48213.", "order 48218.", 0.0),
        ("मार्च १२ को भेजा गया।", "मार्च १२ को भेजा गया।", 1.0),
        ("Every 687 days.", "every six hundred and eighty seven days", 1.0),
    ],
)
def test_numbers_are_preserved_by_value_not_by_spelling(reference, hypothesis, expected):
    result = metrics.name_and_number_preservation(reference, hypothesis)
    assert result["number_recall"] == expected


def test_number_recall_is_not_applicable_when_the_reference_has_no_numbers():
    result = metrics.name_and_number_preservation("Hello there.", "hello there")
    assert result["number_recall"] is None
    assert result["numbers_in_reference"] == 0


def test_wer_is_computed_against_the_reference_and_not_the_other_way_round():
    # A dub that drops half the words must score worse than one that adds filler, because losing content
    # is the failure that matters to a viewer.
    dropped = metrics.lexical_scores("one two three four five six", "one two three", language="en-US")["wer"]
    padded = metrics.lexical_scores("one two", "one two three four five six", language="en-US")["wer"]
    assert dropped > 0.0
    assert padded > dropped


# --------------------------------------------------------------------------------------------------
# Judging: a blocked metric is never a pass
# --------------------------------------------------------------------------------------------------


def _result(**meters) -> CaseResult:
    result = CaseResult(case_id="unit", language="en-US", duration_seconds=30.0)
    result.metrics.update(meters)
    return result


def test_a_missing_measurement_is_blocked_with_the_product_reason(  ):
    result = _result(
        asr={"status": "BLOCKED", "reason": "no recogniser for this language"},
        translation={"status": "BLOCKED", "reason": "no translation provider configured"},
    )
    verdicts = runner.evaluate(result, json.loads(THRESHOLDS.read_text()))
    assert verdicts["wer"]["verdict"] == "BLOCKED"
    assert "recogniser" in verdicts["wer"]["reason"]
    assert result.metrics["overall"] in {"PARTIAL", "BLOCKED"}


def test_one_failed_metric_fails_the_case_even_if_everything_else_passes():
    thresholds = json.loads(THRESHOLDS.read_text())
    result = _result(
        asr={"wer": 0.9, "cer": 0.1, "preservation": {"number_recall": 1.0, "name_recall": 1.0}},
        synthesis={"lexical_cer": 0.02},
        alignment={"mean_abs_error_ms": 5.0},
    )
    verdicts = runner.evaluate(result, thresholds)
    assert verdicts["wer"]["verdict"] == "FAIL"
    assert result.metrics["overall"] == "FAIL"


def test_threshold_boundaries_are_inclusive_so_a_number_on_the_line_passes():
    thresholds = json.loads(THRESHOLDS.read_text())
    limit = thresholds["metrics"]["wer"]["max"]
    result = _result(asr={"wer": limit, "cer": 0.0, "preservation": {"number_recall": 1.0, "name_recall": 1.0}})
    assert runner.evaluate(result, thresholds)["wer"]["verdict"] == "PASS"


# --------------------------------------------------------------------------------------------------
# Audio: mastering, loudness and the bridges the pipeline needs
# --------------------------------------------------------------------------------------------------


def _tone(seconds: float, sample_rate: int = 24000, amplitude: float = 0.08) -> np.ndarray:
    time = np.arange(int(seconds * sample_rate)) / sample_rate
    return (amplitude * np.sin(2 * math.pi * 220.0 * time)).astype(np.float32)


def test_mastering_reaches_the_profile_it_claims_on_sparse_material(tmp_path):
    """Two alternating takes with silence between them: high crest factor, the case that missed target.

    Two normalisation passes left such a master ~1.2 LU below -14 LUFS while the profile says -14; the
    four-pass fix is verified here against the real limiter and the real measurement.
    """
    from dubverse_worker.audio.master import PROFILES, master

    speech = _tone(1.2, amplitude=0.05)
    silence = np.zeros(int(0.8 * 24000), dtype=np.float32)
    mixed = np.concatenate([speech, silence, speech * 0.36, silence, speech] * 2)
    sample_rate = 24000

    out, report = master(mixed, sample_rate, PROFILES["youtube"])
    target = PROFILES["youtube"].target_lufs
    assert out.size == mixed.size
    assert abs(report["measured"]["integrated_lufs"] - target) <= 1.0, report["measured"]
    assert report["measured"]["true_peak_dbtp"] <= PROFILES["youtube"].true_peak_dbtp + 0.05
    assert report["within_profile"] is True


def test_normalisation_reports_the_passes_it_needed_instead_of_pretending_once_is_enough():
    sample_rate = 16000
    quiet = _tone(2.0, sample_rate, amplitude=0.01)
    out, report = loudness.normalise_to(quiet, sample_rate, target_lufs=-14.0, ceiling_dbtp=-1.0, passes=4)
    assert out.size == quiet.size
    assert abs(report["integrated_lufs"] - (-14.0)) <= 1.0, report
    assert abs(report["loudness_error_lu"]) <= 1.0
    assert report["true_peak_dbtp"] <= -1.0 + 0.05


def test_asr_stage_reads_the_adapter_shape_and_the_persistence_shape():
    """The adapter exposes `source_text`/`start_seconds`; persistence wants `text`/`start_ms`.

    Reading only one shape made every transcript empty in production while the adapter was fine — the
    exact defect this test prevents from returning.
    """
    from dubverse_worker.orchestrator import production
    from dubverse_worker.orchestrator.stages import StageContext

    class Segment:
        source_text = "order forty two"
        start_seconds = 1.5
        end_seconds = 3.0

    class Adapter:
        def transcribe(self, path, language=None):
            return [Segment()]

    class Context(StageContext):
        def output(self, stage):
            return {"audio_path": "/dev/null"}

    context = Context(
        job_id="j",
        project_id=1,
        workspace_id="w",
        payload={"source_language": "en-US"},
        work_dir=Path("/tmp"),
    )
    monkeypatched = production._adapter
    production._adapter = lambda ctx, provider: Adapter()
    try:
        rows = production.asr(context)["segments"]
    finally:
        production._adapter = monkeypatched
    assert rows == [
        {"index": 0, "start_ms": 1500, "end_ms": 3000, "text": "order forty two", "speaker": None}
    ]


def test_asr_stage_refuses_a_transcript_with_no_text_at_all():
    from dubverse_worker.orchestrator import production
    from dubverse_worker.orchestrator.stages import StageContext, StageFailed

    class Blank:
        source_text = "   "
        start_seconds = 0.0
        end_seconds = 1.0

    class Adapter:
        def transcribe(self, path, language=None):
            return [Blank()]

    class Context(StageContext):
        def output(self, stage):
            return {"audio_path": "/dev/null"}

    context = Context(job_id="j", project_id=1, workspace_id="w", payload={}, work_dir=Path("/tmp"))
    monkeypatched = production._adapter
    production._adapter = lambda ctx, provider: Adapter()
    try:
        with pytest.raises(StageFailed) as raised:
            production.asr(context)
    finally:
        production._adapter = monkeypatched
    assert raised.value.code == "EMPTY_TRANSCRIPT"
