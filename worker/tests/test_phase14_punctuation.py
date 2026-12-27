"""Phase 14.11: sentence segmentation and punctuation restoration.

The rule that matters for dubbing: restoring punctuation may add a terminator and capitalise a Latin letter, and
nothing else. It must never change a word, drop a word, or move the segment's start or end. The tests below pin
all three, including the split path, where timings are distributed across the pieces.
"""

from __future__ import annotations

import itertools

import pytest
from dubverse_worker.asr.punctuate import restore, sentence_type, summarise, terminators
from dubverse_worker.asr.types import AsrSegment


def segment(text: str, start: float = 0.0, end: float = 4.0, index: int = 0) -> AsrSegment:
    return AsrSegment(index=index, start=start, end=end, text=text)


@pytest.mark.parametrize(
    ("language", "expected"),
    [
        ("hi", "।"),
        ("hi-Latn", "."),
        ("ja", "。"),
        ("en", "."),
        ("es", "."),
        ("ar", "."),
    ],
)
def test_statement_terminator_is_the_language_s_own(language: str, expected: str) -> None:
    restored, report = restore([segment("hello world")], language=language)
    assert restored[0].text.endswith(expected)
    assert report[0].added == "terminator"


@pytest.mark.parametrize(
    ("text", "language", "expected"),
    [
        ("Are you ready", "en", "question"),
        ("What time does it start", "en", "question"),
        ("¿Qué hora es", "es", "question"),
        ("क्या आप तैयार हैं", "hi", "question"),
        ("Kya aap ready hain", "hi-Latn", "question"),
        ("これは 何 です", "ja", "question"),
        ("The meeting starts at ten", "en", "statement"),
        ("वाह क्या शानदार नज़ारा है", "hi", "exclamation"),
    ],
)
def test_sentence_type_is_decided_from_closed_class_markers(text: str, language: str, expected: str) -> None:
    assert sentence_type(text, language) == expected


def test_a_question_gets_a_question_mark_not_a_full_stop() -> None:
    restored, _ = restore([segment("Kya aap kal aa rahe hain")], language="hi-Latn")
    assert restored[0].text.endswith("?")
    restored_hi, _ = restore([segment("क्या आप कल आ रहे हैं")], language="hi")
    assert restored_hi[0].text.endswith("?")


def test_text_that_is_already_punctuated_is_left_exactly_alone() -> None:
    for text in ("Hello there.", "तैयार हैं?", "東京です。", "Wow!", "क्या बात है।"):
        restored, report = restore([segment(text)], language="en")
        assert restored[0].text == text
        assert report[0].added in {"none", "capitalisation"}
        assert report[0].restored == text


def test_capitalisation_applies_to_latin_scripts_only() -> None:
    latin, _ = restore([segment("the launch is next week")], language="en")
    assert latin[0].text == "The launch is next week."
    hindi, _ = restore([segment("यह लॉन्च अगले हफ़्ते है")], language="hi")
    assert hindi[0].text == "यह लॉन्च अगले हफ़्ते है।"
    pronoun, _ = restore([segment("then i said hello")], language="en")
    assert pronoun[0].text == "Then I said hello."


def test_a_long_segment_is_split_and_keeps_its_envelope_and_words() -> None:
    text = (
        "the first thing we did was rebuild the pipeline, then we measured every stage, "
        "and finally we shipped the release candidate"
    )
    restored, report = restore([segment(text, start=10.0, end=18.0)], language="en", max_chars=60)
    assert len(restored) > 1
    assert restored[0].start == pytest.approx(10.0)
    assert restored[-1].end == pytest.approx(18.0)
    for earlier, later in itertools.pairwise(restored):
        assert earlier.end <= later.start + 0.001
        assert earlier.index < later.index
    # No word is invented or dropped: the concatenation matches the original modulo punctuation and case.
    def normalised(value: str) -> list[str]:
        words = value.replace(",", " ").replace(".", " ").replace("?", " ").lower().split()
        return [word for word in words if word]

    assert normalised(" ".join(piece.text for piece in restored)) == normalised(text)
    assert report[-1].pieces > 1


def test_indices_are_renumbered_so_index_equals_position() -> None:
    segments = [segment("hello there", index=7), segment("and again, and again", index=9, start=4.0, end=8.0)]
    restored, _ = restore(segments, language="en", max_chars=10)
    assert [piece.index for piece in restored] == list(range(len(restored)))


def test_summary_reports_what_was_touched() -> None:
    english = [segment("hello there", index=0), segment("Already done.", index=1, start=4.0, end=6.0)]
    _, report = restore(english, language="en")
    counts = summarise(report)
    assert counts["segments"] == 2
    assert counts["terminators_added"] == 1
    assert counts["unchanged"] >= 1

    hindi = [segment("क्या आप तैयार हैं", index=0)]
    restored, hindi_report = restore(hindi, language="hi")
    assert restored[0].text.endswith("?")
    assert summarise(hindi_report)["questions"] == 1


def test_terminators_are_exposed_for_the_subtitle_writer() -> None:
    assert terminators("hi") == ("।", "?", "!")
    assert terminators("ja") == ("。", "？", "！")
    assert terminators("xx") == (".", "?", "!")
