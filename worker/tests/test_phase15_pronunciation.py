"""Phase 15 pronunciation: what a technical or Hindi script says versus what it writes.

Every assertion here is about the *spoken* form, because that is what reaches the voice model. The Phase 11
educational case failed on material exactly like this: exponents, acronyms, addresses and Indian digit
grouping all reached the model as glyphs.
"""

from __future__ import annotations

import pytest
from dubverse_worker.tts.text import normalize


def spoken(text: str, language: str = "en") -> str:
    return normalize(text, language).spoken


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("Use the API.", "Use the A P I."),
        ("Set JSON output.", "Set J S O N output."),
        ("NASA launched it.", "NASA launched it."),
        ("It takes 4 GB.", "It takes four gigabytes."),
    ],
)
def test_acronyms_are_spelled_but_words_are_not(written: str, expected: str) -> None:
    assert spoken(written) == expected


@pytest.mark.parametrize(
    ("written", "fragments"),
    [
        ("A = πr²", ["to the power of two"]),
        ("10⁻³ seconds", ["to the power of minus three"]),
        ("√16 = 4", ["square root of sixteen", "equals"]),
        ("3/4 of the disk", ["three quarters"]),
        ("x ≤ 5", ["is less than or equal to"]),
        ("5 ± 1", ["plus or minus"]),
    ],
)
def test_mathematics_is_said_not_spelled(written: str, fragments: list[str]) -> None:
    result = spoken(written)
    for fragment in fragments:
        assert fragment in result, result


def test_addresses_are_said_aloud() -> None:
    result = spoken("Write to priya@example.com or open https://nasa.gov/mars")
    assert "priya at example dot com" in result
    assert "nasa dot gov slash mars" in result
    assert "@" not in result and "https" not in result


def test_a_slash_that_is_a_unit_survives() -> None:
    assert "ninety kilometres per hour" in spoken("Speed is 90 km/h")


def test_hindi_numbers_digits_and_grouping() -> None:
    result = spoken("कीमत ₹1,20,000 है और ऑर्डर ४८२१३ है।", "hi")
    assert "एक लाख बीस हज़ार" in result
    assert "चालीस आठ हज़ार दो सौ तेरह" in result
    # Devanagari digits must not survive into the spoken form: a Hindi voice reads them inconsistently.
    assert "४" not in result


def test_an_english_technical_sentence_keeps_its_numbers_intact() -> None:
    """The educational fixture's own sentences, which is where this work started."""
    lesson = "Mars completes one orbit every 687 Earth days."
    assert "six hundred and eighty-seven" in spoken(lesson)


def test_normalisation_is_recorded_not_silent() -> None:
    result = normalize("The API costs ₹1,299 for 2 kg.", "en")
    assert result.spoken != result.raw
    assert any(rule.startswith("abbreviation") or rule.startswith("acronym") for rule in result.rules)
    assert any("currency" in rule for rule in result.rules)
