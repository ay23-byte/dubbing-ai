"""Phase 14 capability matrix: the document is generated, and it matches the code.

A capability matrix that is maintained by hand drifts from the registry within a release. This test regenerates
the table and compares it with the file in the repository, so adding a checkpoint or a voice without updating the
matrix fails the build instead of shipping a document that overstates what the product can do.
"""

from __future__ import annotations

from pathlib import Path

from dubverse_worker.mt.capability_matrix import directions, markdown, payload

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCUMENT = REPO_ROOT / "docs" / "phase14" / "capability-matrix.md"

#: The directions the Phase 14 evidence workflow runs. Every one of them must be reachable.
EVIDENCE_PAIRS = {
    ("en", "hi"),
    ("hi", "en"),
    ("en", "hi-Latn"),
    ("en", "es"),
    ("es", "en"),
    ("en", "ja"),
    ("ja", "en"),
}


def test_the_committed_matrix_is_what_the_code_generates() -> None:
    assert DOCUMENT.exists(), "docs/phase14/capability-matrix.md is missing"
    assert DOCUMENT.read_text(encoding="utf-8") == markdown(), (
        "the capability matrix drifted from the registry: regenerate it with "
        "`python -m dubverse_worker.mt.capability_matrix --markdown --out docs/phase14/capability-matrix.md`"
    )


def test_every_direction_the_evidence_runs_is_reachable() -> None:
    reachable = {(direction.source, direction.target) for direction in directions() if direction.reachable}
    missing = EVIDENCE_PAIRS - reachable
    assert not missing, f"unreachable: {sorted(missing)}"


def test_a_direction_without_a_checkpoint_is_not_reachable() -> None:
    """NMT is bilingual: no checkpoint for hi→es, so the matrix must not claim it."""
    by_pair = {(direction.source, direction.target): direction for direction in directions()}
    spanish_from_hindi = by_pair[("hi", "es")]
    assert spanish_from_hindi.translation == "no checkpoint"
    assert spanish_from_hindi.reachable is False


def test_every_row_names_an_engine_for_each_column() -> None:
    for direction in directions():
        assert direction.recognition and direction.translation and direction.synthesis


def test_the_payload_lists_reachable_and_unreachable_directions() -> None:
    data = payload()
    assert set(map(tuple, (item.split("->") for item in data["reachable"]))) == {
        (direction.source, direction.target) for direction in directions() if direction.reachable
    }
    assert data["unreachable"], "a bilingual model must have unreachable pairs, or the matrix is not honest"
    assert data["languages"]["hi-Latn"]["script"] == "latin"
