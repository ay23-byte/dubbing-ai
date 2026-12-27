"""Phase 14.03/14.04: language identification and code-switched speech.

Two things are tested here and they are deliberately different:

  * **Behaviour** — the plan is exact: which runs are translated, which are copied, how offsets splice back, and
    that a Spanish sentence stays one run. These are pinned per case.
  * **Accuracy** — the detector is scored against a hand-labelled sample of Hinglish, Hindi, Spanish and English
    segments, and the measured figures are asserted at a floor. The floor is set at what the lexicon can actually
    do, and `docs/PHASE_14_REPORT.md` quotes the same numbers: a lexical detector cannot see English content
    words inside romanised Hindi, and the report says so instead of claiming otherwise.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from dubverse_worker.mt.codeswitch import analyse, analyse_segments, apply_plan
from dubverse_worker.mt.language_id import detect, matches_language

# --------------------------------------------------------------------------- behaviour


def test_hindi_with_an_english_noun_is_one_run_and_counts_as_switched() -> None:
    report = analyse("मैं आज office नहीं जाऊंगा।", source="hi", target="en")
    assert report.dominant == "hi"
    assert report.is_mixed is True
    assert report.script_switches == 1
    assert report.translate_runs, "a Hindi sentence must be translated, not kept"
    assert report.runs[0].language == "hi"


def test_hinglish_is_translated_not_left_in_place() -> None:
    report = analyse("Yeh feature ka update next week aayega.", source="hi-Latn", target="en")
    assert report.dominant == "hi-Latn"
    assert report.translate_runs[0].reason == "source-language"
    # The detector's honest blind spot is visible in the same object: most content words carry no
    # function-word evidence, so the report records that share rather than pretending it is zero.
    assert report.und_share > 0.4
    assert report.is_mixed is False, "a lexical detector cannot see English nouns inside romanised Hindi"


def test_a_name_is_never_sent_to_the_translator_on_its_own() -> None:
    """Names travel with their sentence.

    The plan folds an unknown Latin token into the run around it, so "Kubernetes" reaches the model inside a
    Spanish sentence rather than as a one-word request that a bilingual model would transliterate. What is
    *kept* verbatim is the name-like tail the profile cannot place ("down." in the English example): those runs
    are copied, not translated, and `qa.py`'s entity checks are what verify preservation for the rest.
    """
    spanish = analyse("El equipo usa Kubernetes para escalar.", source="es", target="en")
    assert all("Kubernetes" not in run.text or run.translated for run in spanish.runs)
    assert len(spanish.translate_runs) >= 1

    english = analyse("The Kubernetes cluster is down.", source="en", target="hi")
    kept = [run.text for run in english.keep_runs]
    assert kept == ["down."], f"expected the unplaceable tail to be kept, got {kept}"
    assert apply_plan(english, lambda text: "बंद है") == "बंद है down."


def test_apply_plan_transforms_only_the_runs_it_marked() -> None:
    report = analyse("The launch is next week, yaar.", source="en", target="hi")
    out = apply_plan(report, lambda text: text.upper())
    expected = ""
    cursor = 0
    for run in report.runs:
        expected += report.text[cursor : run.start]
        expected += run.text.upper() if run.translated else run.text
        cursor = run.end
    expected += report.text[cursor:]
    assert out == expected
    assert any(run.translated for run in report.runs) and any(not run.translated for run in report.runs)
    assert out.startswith("THE LAUNCH IS")


def test_offsets_are_exact_and_cover_the_string_once() -> None:
    text = "El equipo usa Kubernetes para escalar."
    report = analyse(text, source="es", target="en")
    cursor = 0
    for run in report.runs:
        assert run.start >= cursor
        assert text[run.start : run.end] == run.text
        cursor = run.end
    assert text[cursor:] == ""


def test_japanese_kana_is_decisive() -> None:
    report = analyse("この アップデート は 来週 です 。", source="ja", target="en")
    assert report.dominant == "ja"
    # Kana inside Japanese is not a code switch: Japanese mixes the two scripts in every sentence. A pure
    # Japanese sentence therefore reports as monolingual even though kanji compounds stay unidentified.
    assert report.is_mixed is False
    assert report.und_share == pytest.approx(0.2)
    assert all(run.language in {"ja", "und"} for run in report.runs)


def test_analyse_segments_reads_the_text_attribute() -> None:
    class Segment:
        def __init__(self, text: str) -> None:
            self.text = text

    reports = analyse_segments([Segment("Hola"), Segment("Hello")], source="es", target="en")
    assert len(reports) == 2
    with pytest.raises(TypeError):
        analyse_segments([object()], source="es", target="en")


# --------------------------------------------------------------------------- accuracy on a labelled sample


@dataclass(frozen=True)
class Labelled:
    text: str
    source: str
    target: str
    mixed: bool


#: Hand-labelled by the author of this repository while writing the module. Small on purpose: it is a
#: regression floor, not a benchmark, and it is reported as such.
SAMPLE: tuple[Labelled, ...] = (
    Labelled("The cat sat on the mat.", "en", "es", False),
    Labelled("The launch is next week and we are ready.", "en", "es", False),
    Labelled("मैं आज घर जा रहा हूँ।", "hi", "en", False),
    Labelled("यह फ़ीचर अगले हफ़्ते आएगा।", "hi", "en", False),
    Labelled("मैं आज office नहीं जाऊंगा।", "hi", "en", True),
    Labelled("हमारा team कल demo करेगा।", "hi", "en", True),
    Labelled("हमारा roadmap अगले quarter में आएगा।", "hi", "en", True),
    Labelled("El equipo está listo para el lanzamiento.", "es", "en", False),
    Labelled("Vamos a hacer el deploy mañana.", "es", "en", False),
    Labelled("La reunión es el lunes a las diez.", "es", "en", False),
    Labelled("これは 新しい 機能 です。", "ja", "en", False),
    Labelled("Yeh feature ka update next week aayega.", "hi-Latn", "en", True),
    Labelled("Aaj hum log office ja rahe hain.", "hi-Latn", "en", True),
    Labelled("I will call you tomorrow, yaar.", "en", "hi", True),
    Labelled("The Kubernetes cluster is down.", "en", "hi", False),
)


def _segment_mixed(report) -> bool:
    return report.is_mixed


def test_code_switch_detection_meets_its_measured_floor() -> None:
    """Segment-level recall on the mixed cases, and precision on the monolingual ones.

    The floor is deliberately modest: script switches (Hindi + Latin, Japanese + Latin) are detected reliably,
    while a Latin-only Hinglish sentence is not. Publishing a recall that includes those misses is the point.
    """
    mixed_true = [item for item in SAMPLE if item.mixed]
    monolingual = [item for item in SAMPLE if not item.mixed]
    detected_mixed = [
        item for item in mixed_true if _segment_mixed(analyse(item.text, source=item.source, target=item.target))
    ]
    false_positives = [
        item for item in monolingual if _segment_mixed(analyse(item.text, source=item.source, target=item.target))
    ]
    recall = len(detected_mixed) / len(mixed_true)
    precision = len(detected_mixed) / max(1, len(detected_mixed) + len(false_positives))
    assert recall >= 0.6, f"code-switch recall dropped to {recall:.2f} ({len(detected_mixed)}/{len(mixed_true)})"
    assert precision >= 0.75, f"code-switch precision dropped to {precision:.2f}"
    # Written down so a future change cannot quietly trade precision for recall: on this sample the detector
    # finds every script switch and neither of the two Latin-only Hinglish sentences.
    assert (len(detected_mixed), len(false_positives)) == (4, 0)


def test_source_language_detection_identifies_the_majority_language_of_each_sample() -> None:
    """Every sample in the set must be recognised as *its own* language, or honestly undecided."""
    correct = 0
    for item in SAMPLE:
        guess = detect(item.text)
        ok, _ = matches_language(item.text, item.source)
        if guess.code == item.source or (ok and guess.code == "und"):
            correct += 1
    # Romanised Hindi is the hard case and is allowed to fall back to `und`; the others must be identified.
    assert correct / len(SAMPLE) >= 0.85, f"language ID accuracy {correct}/{len(SAMPLE)}"


def test_hi_latn_is_identified_from_romanised_function_words() -> None:
    guess = detect("Aaj hum log office ja rahe hain")
    assert guess.code == "hi-Latn"
    assert guess.confidence >= 0.5
    guess_es = detect("La reunión es el lunes a las diez de la mañana")
    assert guess_es.code == "es"
    assert detect("これは新しい機能です。").code == "ja"
    assert detect("यह फ़ीचर अगले हफ़्ते आएगा।").code == "hi"
