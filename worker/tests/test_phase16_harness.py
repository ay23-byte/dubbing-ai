"""Phase 16 harness invariants: the matrix is complete, and a missing capability is never a pass.

These tests protect the parts of the acceptance harness that a reader has to be able to trust: that all 25 cells
exist with their source and target language written down, that a cell without a translation provider is BLOCKED with
a reason instead of quietly reported as executed, that the run-level gates are not decided per case, and that the
continuous fixture never repeats a sentence — because a repeated recording posing as long-form speech is exactly the
shortcut this phase exists to prevent.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from dubverse_worker.qa import phase16
from dubverse_worker.qa.continuous import continuous_script

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_the_matrix_has_all_twenty_five_cells_with_both_languages():
    cells = phase16.matrix_cells()
    assert len(cells) == 25
    assert len({cell["cell_id"] for cell in cells}) == 25
    assert {cell["duration_seconds"] for cell in cells} == {30, 120, 300, 900, 1800}
    for cell in cells:
        assert cell["source_language"], cell
        assert cell["target_language"], cell
        assert cell["source_language"] == phase16.SOURCE_LANGUAGE
        assert cell["cross_language"] is (cell["target_language"] != cell["source_language"])


def _state(**overrides) -> dict:
    base = {
        "asr_languages": {"declared": ["en-US"]},
        "mt_pairs": {"pairs": [], "source": "no translation provider is configured"},
        "tts_voices": {
            "en-US": {"available": 20},
            "hi": {"available": 4},
            "hi-Latn": {"available": 28},
            "ja": {"available": 5},
            "es": {"available": 3},
        },
        "disk_free_mb": 100_000.0,
    }
    base.update(overrides)
    return base


def test_a_cross_language_cell_without_a_translation_provider_is_blocked_and_says_why():
    cells = {cell["cell_id"]: cell for cell in phase16.matrix_cells()}
    status, reason = phase16.feasibility(cells["hindi-30s"], _state())
    assert status == "BLOCKED"
    assert "translation" in reason
    assert "en-US→hi" in reason


def test_a_monolingual_cell_is_runnable_when_recognition_and_synthesis_are_installed():
    cells = {cell["cell_id"]: cell for cell in phase16.matrix_cells()}
    status, reason = phase16.feasibility(cells["english-30s"], _state())
    assert (status, reason) == ("RUNNABLE", "")


def test_a_missing_recogniser_blocks_even_a_configured_translator():
    cells = {cell["cell_id"]: cell for cell in phase16.matrix_cells()}
    state = _state(mt_pairs={"pairs": [["en-US", "hi"]], "source": "test"})
    status, reason = phase16.feasibility(cells["hindi-30s"], state)
    assert status == "RUNNABLE"
    state = _state(mt_pairs={"pairs": [["en-US", "hi"]], "source": "test"}, asr_languages={"declared": []})
    status, reason = phase16.feasibility(cells["hindi-30s"], state)
    assert status == "BLOCKED"
    assert "recognition" in reason or "recogniser" in reason


def test_a_long_cell_is_blocked_when_the_working_set_does_not_fit_on_the_disk():
    cells = {cell["cell_id"]: cell for cell in phase16.matrix_cells()}
    status, reason = phase16.feasibility(cells["english-1800s"], _state(disk_free_mb=400.0))
    assert status == "BLOCKED"
    assert "disk" in reason


def test_budget_blocking_uses_arithmetic_and_keeps_the_reason():
    cells = phase16.matrix_cells()
    for cell in cells:
        cell["status"] = "RUNNABLE"
    phase16.apply_budget(cells, 3, 25.0)
    long_cell = next(cell for cell in cells if cell["cell_id"] == "english-900s")
    assert long_cell["status"] == "BLOCKED"
    assert "compute" in long_cell["reason"]
    short_cell = next(cell for cell in cells if cell["cell_id"] == "english-30s")
    assert short_cell["status"] == "RUNNABLE"


def test_run_level_gates_are_not_decided_by_a_single_case():
    thresholds = json.loads((REPO_ROOT / "docs" / "phase16" / "thresholds.json").read_text(encoding="utf-8"))
    filtered = phase16.case_thresholds(thresholds)
    for name in phase16.RUN_LEVEL_GATES:
        assert name in thresholds["metrics"], name
        assert name not in filtered["metrics"], name
    # Everything else survives, so a case is still judged on every gate that belongs to it.
    assert "wer" in filtered["metrics"]
    assert len(filtered["metrics"]) == len(thresholds["metrics"]) - len(phase16.RUN_LEVEL_GATES)


def test_the_registered_thresholds_are_at_least_as_strict_as_phase_fifteen():
    current = json.loads((REPO_ROOT / "docs" / "phase16" / "thresholds.json").read_text(encoding="utf-8"))
    previous = json.loads((REPO_ROOT / "docs" / "phase15" / "thresholds.json").read_text(encoding="utf-8"))
    for name, spec in previous["metrics"].items():
        assert name in current["metrics"], f"Phase 16 dropped the Phase 15 gate {name}"
        inherited = current["metrics"][name]
        for bound, comparison in (("max", "le"), ("min", "ge")):
            if bound not in spec:
                continue
            assert bound in inherited, f"{name} lost its {bound} bound"
            if comparison == "le":
                assert inherited[bound] <= spec[bound], f"{name} was weakened: {inherited[bound]} > {spec[bound]}"
            else:
                assert inherited[bound] >= spec[bound], f"{name} was weakened: {inherited[bound]} < {spec[bound]}"


def test_a_gate_without_a_measurement_is_blocked_never_passed():
    row = phase16.gate_verdict("wer", None, {"max": 0.2, "source": "test"})
    assert row["verdict"] == "BLOCKED"


def test_gate_verdicts_compare_in_the_registered_direction():
    assert phase16.gate_verdict("rss", 1024.0, {"max": 3072})["verdict"] == "PASS"
    assert phase16.gate_verdict("rss", 4096.0, {"max": 3072})["verdict"] == "FAIL"
    assert phase16.gate_verdict("chrf", 0.61, {"min": 0.60})["verdict"] == "PASS"
    assert phase16.gate_verdict("chrf", 0.59, {"min": 0.60})["verdict"] == "FAIL"
    assert phase16.gate_verdict("stability", 1.0, {"target": 1.0, "tolerance": 0.0})["verdict"] == "PASS"
    assert phase16.gate_verdict("stability", 0.99, {"target": 1.0, "tolerance": 0.0})["verdict"] == "FAIL"


def test_the_continuous_fixture_script_never_repeats_a_sentence():
    for seconds in (30, 120, 300):
        sentences = continuous_script(float(seconds))
        assert len(sentences) == len(set(sentences)), seconds
        assert all(sentence.endswith(".") for sentence in sentences), seconds
        assert all(sentence.strip() == sentence and sentence for sentence in sentences), seconds


def test_the_continuous_script_is_deterministic_so_three_passes_share_one_fixture():
    assert continuous_script(120.0) == continuous_script(120.0)
    assert continuous_script(120.0) != continuous_script(121.0)


def test_every_scenario_has_an_id_a_probe_and_an_evidence_level():
    ids = [scenario["id"] for scenario in phase16.SCENARIOS]
    assert ids == [f"16.{index:02d}" for index in range(1, 26)]
    for scenario in phase16.SCENARIOS:
        assert scenario["probe"]["kind"] in {"pytest", "vitest", "acceptance", "rlimit", "blocked"}
        assert scenario["evidence_level"] in {"end-to-end", "integration", "unit", "blocked"}
        if scenario["probe"]["kind"] == "blocked":
            assert len(scenario["probe"]["reason"]) > 40, scenario["id"]
        if scenario["probe"]["kind"] == "acceptance":
            assert scenario["evidence_level"] == "end-to-end", scenario["id"]


def test_scenario_probe_paths_exist():
    for scenario in phase16.SCENARIOS:
        probe = scenario["probe"]
        nodes = probe.get("nodes") or []
        files = list(probe.get("files") or [])
        for node in nodes:
            path = node.split("::")[0]
            files.append(path)
            assert (phase16.WORKER / path).exists(), node
        for name in files:
            root = phase16.WORKER if name.startswith("tests/test_") else REPO_ROOT
            assert (root / name).exists(), name


def test_srt_cue_parsing_reads_starts_in_seconds():
    sample = "1\n00:00:01,250 --> 00:00:03,000\nhello\n\n2\n00:01:02,500 --> 00:01:04,000\nworld\n"
    assert phase16._parse_srt_cues(sample) == pytest.approx([1.25, 62.5])


def test_a_timeout_is_bounded_even_for_a_thirty_minute_cell():
    assert phase16.cell_timeout_seconds({"duration_seconds": 30}) >= 300.0
    assert phase16.cell_timeout_seconds({"duration_seconds": 1800}) < 1800 * 20


def test_the_fast_and_slow_scenarios_run_at_a_recorded_rate_rather_than_being_blocked():
    probes = {scenario["id"]: scenario["probe"] for scenario in phase16.SCENARIOS}
    fast = probes["16.05"]
    slow = probes["16.06"]
    assert fast["kind"] == "acceptance" and fast["fixture"]["rate"] > 1.05
    assert slow["kind"] == "acceptance" and slow["fixture"]["rate"] < 0.95
    # The synthesiser clamps outside this range, so asking for more would record a rate the audio does not have.
    for probe in (fast, slow):
        assert 0.85 <= probe["fixture"]["rate"] <= 1.35


def test_the_music_scenario_declares_a_generated_bed_and_a_level():
    probe = {scenario["id"]: scenario["probe"] for scenario in phase16.SCENARIOS}["16.08"]
    assert probe["kind"] == "acceptance"
    assert probe["fixture"]["music_db"] < 0


def test_the_exhaustion_scenario_imposes_a_real_limit_and_expects_recovery():
    probe = {scenario["id"]: scenario["probe"] for scenario in phase16.SCENARIOS}["16.25"]
    assert probe["kind"] == "rlimit"
    assert 200 <= probe["address_space_mb"] <= 2500
