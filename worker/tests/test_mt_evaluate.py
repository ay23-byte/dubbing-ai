"""The evaluation harness: it must measure what it can and say so about what it cannot.

The failure mode this file guards against is the one that would make every other number in the phase
meaningless: a report that carries a score for a run that never happened.
"""

from __future__ import annotations

import json

import pytest
from dubverse_worker.mt import evaluate as harness


@pytest.fixture(scope="module")
def report():
    return harness.evaluate()


def test_the_corpus_is_loadable_and_covers_every_promised_pair():
    manifest, items = harness.load_corpus()

    pairs = {(item.source_language, item.target_language) for item in items}
    assert {("en", "hi"), ("hi", "en"), ("en", "ja"), ("en", "es")} <= pairs
    assert ("hi-Latn", "hi") in pairs
    assert manifest["provenance"]["not"], "the corpus must state what its references are not"


def test_every_reference_is_hand_written_and_not_a_copy_of_the_source():
    _, items = harness.load_corpus()

    for item in items:
        assert item.segments, item.id
        for entry in item.segments:
            assert entry["reference"].strip(), (item.id, entry["id"])
            if item.source_language != item.target_language:
                assert entry["reference"].strip() != entry["source"].strip(), (item.id, entry["id"])
            assert entry["duration_ms"] >= 2000, (item.id, entry["id"])


def test_an_executed_item_carries_real_candidate_text_and_preserved_timings(report):
    executed = [entry for entry in report["items"] if entry["outcome"] == "executed"]
    assert executed, "the offline transliterator must be executable here"

    for entry in executed:
        assert entry["score"]["segments"] == len(entry["segments"])
        for segment in entry["segments"]:
            assert segment["candidate"].strip(), (entry["item"]["id"], segment["segment_id"])
            assert segment["reference"].strip()
        assert entry["timeline"]["ids_preserved"] is True
        assert entry["timeline"]["timestamps_preserved"] is True


def test_a_pair_that_could_not_run_has_no_score_at_all(report):
    skipped = [entry for entry in report["items"] if entry["outcome"] != "executed"]
    assert skipped, "no vendor key exists in this environment, so some pairs cannot run"

    for entry in skipped:
        assert "score" not in entry, entry["item"]["id"]
        assert "segments" not in entry
        assert entry["reason"]
        assert "rerun" in entry
        assert "--only" in entry["rerun"]


def test_the_scores_are_averaged_from_the_measured_segments(report):
    for entry in report["items"]:
        if entry["outcome"] != "executed":
            continue
        measured = [segment["score"]["chrf"] for segment in entry["segments"]]
        assert entry["score"]["chrf"] == pytest.approx(sum(measured) / len(measured), abs=1e-4)


def test_the_controls_show_the_metrics_can_tell_good_from_wrong(report):
    control = report["controls"][0]
    assert control["reference_vs_itself"]["chrf"] == pytest.approx(1.0)
    assert control["reference_vs_itself"]["ter"] == pytest.approx(0.0)
    damaged = control["reference_vs_altered_digits"]
    assert damaged["chrf"] < 0.99
    assert damaged["entity_recall"] < 1.0
    assert "not" in control["note"].lower()


def test_the_report_records_what_each_provider_reports_about_itself(report):
    providers = {entry["name"] for entry in report["providers"]["providers"]}
    assert providers == {"nmt", "gemini", "openai", "deepl", "google_cloud", "madlad", "script_variant"}
    assert report["providers"]["available"] is False  # nothing is configured here, and it says so


def test_the_markdown_quotes_the_same_numbers_as_the_json(report):
    markdown = harness.render_markdown(report)

    assert "| Pair | Item | Outcome |" in markdown
    for entry in report["items"]:
        assert entry["item"]["id"] in markdown
        if entry["outcome"] == "executed":
            assert f"{entry['score']['chrf']:.4f}" in markdown
        else:
            assert "not executable" in markdown


def test_the_artifact_is_json_serialisable(report):
    json.dumps(report)


def test_the_exported_capability_file_matches_the_live_registry():
    """`server/translation-capabilities.json` is what the API validates against; it must not drift."""
    from dubverse_worker.mt import export_capabilities

    on_disk = json.loads(export_capabilities.OUTPUT_PATH.read_text(encoding="utf-8"))
    assert on_disk == export_capabilities.payload()
