"""Code-switched speech: find the language boundaries inside one sentence.

Real dubbing input is not monolingual. An English marketing video contains product names and Hindi words; a
Hindi creator says "yeh feature ka update next week aayega"; a Spanish speaker drops English technical terms
mid-clause. Two things go wrong if this is ignored:

  * the transcript is tagged with one language, so every word is sent to that direction's model. For a Hindi
    sentence that is two-thirds English, `hi → en` fed English text can come back mangled or doubled;
  * proper nouns and product terms get translated. "Kubernetes" must not become "कुबेरनेट्स" in a subtitle
    that the customer's brand team will read.

This module answers exactly one question per token — *which language is this run written in?* — and produces a
plan the translation stage can act on: translate these runs, keep those. It is a heuristic and says so:

  * script is decisive where it is unambiguous (Devanagari, kana, hangul, Arabic), because those scripts encode
    the language;
  * inside Latin script it uses the function-word profiles in `language_id` and nothing else. A short run of
    Latin script with no function words ("Kubernetes", "iPhone 15", "AWS") is reported as `und`, not guessed,
    and the plan keeps it verbatim. That is the same bias `language_id` already applies to output validation:
    never guess when guessing would change what the viewer hears;
  * the accuracy this buys is measured, not asserted — `worker/tests/test_phase14_codeswitch.py` scores the
    detector against a labelled Hinglish/Hindi/Spanish sample and `docs/PHASE_14_REPORT.md` records the numbers.

The plan never rewrites text by itself. `apply_plan` is the only function that touches the string, and it only
splices translated runs into their original positions, so the character offsets of every kept run survive and a
translation can never silently reorder a speaker's sentence.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from .language_id import EXPECTED_SCRIPT, SCRIPT_TO_LANGUAGE, script_profile, strip_punctuation

#: Tokens are words plus their trailing punctuation, so punctuation travels with the run it ends.
_WORD = None  # set below to avoid importing `re` at module import time twice

import re  # noqa: E402  (kept next to the pattern it documents)

_WORD = re.compile(r"[\w\u0900-\u097F\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uAC00-\uD7AF']+|[^\w\s]+", re.UNICODE)

#: A run this short, in Latin script, with no function-word evidence, is treated as a name or term.
NAME_LIKE_TOKENS = 3

#: Tokens that could be Latin-script words (as opposed to punctuation or digits).
LATIN_TOKEN = re.compile(r"^[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ'\-]*$")

#: Above this share of characters in a non-source script the segment is called mixed rather than accented.
MIXED_SHARE = 0.15

#: Scripts that are ordinary for one language. Japanese mixes kana and kanji in every sentence, so a kana
#: character inside a Japanese segment is not a code switch; the same character inside a Hindi segment is.
SCRIPT_FAMILY: dict[str, frozenset[str]] = {
    "ja": frozenset({"han", "kana"}),
    "zh": frozenset({"han"}),
    "ko": frozenset({"hangul"}),
    "hi": frozenset({"devanagari"}),
    "hi-Latn": frozenset({"latin"}),
    "en": frozenset({"latin"}),
    "es": frozenset({"latin"}),
    "fr": frozenset({"latin"}),
    "de": frozenset({"latin"}),
    "pt": frozenset({"latin"}),
    "ar": frozenset({"arabic"}),
}

#: A single romanised-Hindi word is strong evidence on its own ("yaar", "bhai"); other languages need at least
#: two tokens before a lone shared function word counts as a switch.
LOANWORD_LANGUAGES = frozenset({"hi-Latn"})


@dataclass(frozen=True)
class LanguageRun:
    """One contiguous stretch of text and the language it is written in."""

    text: str
    start: int
    end: int
    language: str
    script: str
    confidence: float
    method: str
    decision: str  # "translate" | "keep"
    reason: str

    @property
    def translated(self) -> bool:
        return self.decision == "translate"

    def as_dict(self) -> dict[str, object]:
        return {
            "text": self.text,
            "start": self.start,
            "end": self.end,
            "language": self.language,
            "script": self.script,
            "confidence": round(self.confidence, 3),
            "method": self.method,
            "decision": self.decision,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class CodeSwitchReport:
    """What the detector found in one segment, and what it plans to do about it."""

    text: str
    source_language: str
    target_language: str
    runs: tuple[LanguageRun, ...]
    is_mixed: bool
    dominant: str
    non_source_chars: int
    #: Tokens whose script is not the source language's script (the "office" inside a Hindi sentence).
    script_switches: int = 0
    #: Latin-script tokens tagged as a language other than the source (the "update next week" inside Hinglish).
    language_switches: int = 0
    #: Share of content tokens with no function-word evidence. Reported, never used to claim mixedness: English
    #: content words inside romanised Hindi look exactly like the same words inside English, so this number is
    #: an honest statement of the detector's blind spot rather than a signal.
    und_share: float = 0.0
    method: str = "script+function-words"

    @property
    def translate_runs(self) -> tuple[LanguageRun, ...]:
        return tuple(run for run in self.runs if run.translated)

    @property
    def keep_runs(self) -> tuple[LanguageRun, ...]:
        return tuple(run for run in self.runs if not run.translated)

    @property
    def translate_indices(self) -> tuple[tuple[int, int], ...]:
        return tuple((run.start, run.end) for run in self.translate_runs)

    @property
    def keep_indices(self) -> tuple[tuple[int, int], ...]:
        return tuple((run.start, run.end) for run in self.keep_runs)

    def as_dict(self) -> dict[str, object]:
        return {
            "text": self.text,
            "source_language": self.source_language,
            "target_language": self.target_language,
            "is_mixed": self.is_mixed,
            "dominant": self.dominant,
            "non_source_chars": self.non_source_chars,
            "script_switches": self.script_switches,
            "language_switches": self.language_switches,
            "und_share": round(self.und_share, 3),
            "method": self.method,
            "translate_spans": self.translate_indices,
            "keep_spans": self.keep_indices,
            "runs": [run.as_dict() for run in self.runs],
        }


def _token_tags(text: str) -> list[tuple[str, int, int, str]]:
    """Tag every token with a language: `(token, start, end, language)`.

    Non-Latin scripts are tagged by script (decisive). Latin tokens are tagged by function-word membership,
    because that is the only evidence available without a model: `und` means "not a function word in any
    language we know", which is where names and technical terms land.
    """
    from .language_id import FUNCTION_WORDS

    tagged: list[tuple[str, int, int, str]] = []
    for match in _WORD.finditer(text):
        piece = match.group(0)
        profile = script_profile(piece)
        if profile.total == 0:
            tagged.append((piece, match.start(), match.end(), "punct"))
            continue
        script = profile.dominant
        if script == "latin":
            word = piece.lower().strip("'")
            language = "und"
            for candidate in ("hi-Latn", "en", "es", "fr", "de", "pt"):
                if word in FUNCTION_WORDS.get(candidate, frozenset()):
                    language = candidate
                    break
            tagged.append((piece, match.start(), match.end(), language))
            continue
        if script == "kana":
            tagged.append((piece, match.start(), match.end(), "ja"))
            continue
        if script == "han":
            tagged.append((piece, match.start(), match.end(), "und"))
            continue
        mapped = SCRIPT_TO_LANGUAGE.get(script)
        tagged.append((piece, match.start(), match.end(), mapped or "und"))
    return tagged


def _absorb_unknown(tagged: list[tuple[str, int, int, str]]) -> list[tuple[str, int, int, str]]:
    """A Latin token with no function-word evidence inside a run of one language belongs to that run.

    Without this, "the Kubernetes cluster is down" would be three runs and the name "Kubernetes" would be
    offered to the translator on its own, which is exactly how product names get mangled.
    """
    result = list(tagged)
    for index in range(1, len(result) - 1):
        token, start, end, language = result[index]
        if language != "und" or not LATIN_TOKEN.match(token):
            continue
        previous = next(
            (result[cursor][3] for cursor in range(index - 1, -1, -1) if result[cursor][3] not in {"punct", "und"}),
            None,
        )
        following = next(
            (
                result[cursor][3]
                for cursor in range(index + 1, len(result))
                if result[cursor][3] not in {"punct", "und"}
            ),
            None,
        )
        if previous is not None and previous == following:
            result[index] = (token, start, end, previous)
    return result


def _classify_run(text: str, tags: list[str]) -> tuple[str, str, float, str]:
    """(language, script, confidence, method) for a run built from `tags`."""
    profile = script_profile(text)
    script = profile.dominant if profile.total else "punct"
    counted = [tag for tag in tags if tag not in {"punct"}]
    if not counted:
        return "und", script, 0.0, "punctuation-only"
    weight: dict[str, int] = {}
    for tag in counted:
        weight[tag] = weight.get(tag, 0) + 1
    best = max(weight, key=lambda tag: weight[tag])
    share = weight[best] / len(counted)
    if script == "latin":
        method = "function-words" if best != "und" else "function-words-no-evidence"
        confidence = 0.35 + 0.5 * share if best != "und" else 0.25
        return best, script, min(1.0, confidence), method
    if script == "kana":
        return "ja", script, 0.9, "script"
    if script == "han":
        return "und", script, 0.4, "script-ambiguous-han"
    mapped = SCRIPT_TO_LANGUAGE.get(script)
    if mapped:
        return mapped, script, min(1.0, 0.7 + 0.3 * profile.dominant_ratio), "script"
    return "und", script, 0.2, "unsupported-script"


def _decide(
    language: str,
    script: str,
    token_count: int,
    *,
    source: str,
    target: str,
) -> tuple[str, str]:
    """(decision, reason) for one run. Deterministic, and refuses to translate what it cannot identify."""
    if language == target:
        return "keep", "already-in-target-language"
    if language == "und":
        if token_count <= NAME_LIKE_TOKENS:
            # A name, a product term, a course title: three Latin tokens or fewer with no function-word
            # evidence inside them. Kept verbatim — this is the rule that stops "Kubernetes" being translated.
            return "keep", "unidentified-name-like"
        # Longer than that it is prose in a language the profile cannot name, so it is content: translate it.
        return "translate", "unidentified-prose"
    if language == source:
        return "translate", "source-language"
    if EXPECTED_SCRIPT.get(target) == script:
        # A third language in the target's script (say English words inside a Hindi sentence that is being
        # translated into English) needs no translation: it is already in the target's writing system and the
        # bilingual model would have to guess at it.
        return "keep", "third-language-in-target-script"
    return "translate", "third-language"


def analyse(text: str, *, source: str, target: str) -> CodeSwitchReport:
    """Split `text` into language runs and plan which of them to translate.

    Character offsets are exact: `text[start:end]` is the run, so a caller can splice without re-tokenising.
    """
    tagged = _absorb_unknown(_token_tags(text))
    runs: list[LanguageRun] = []
    group: list[tuple[str, int, int, str]] = []

    def flush() -> None:
        nonlocal group
        if not group:
            return
        pieces = [piece for piece, _s, _e, tag in group if tag != "punct"]
        joined = text[group[0][1] : group[-1][2]]
        language, script, confidence, method = _classify_run(joined, [tag for _p, _s, _e, tag in group])
        decision, reason = _decide(language, script, len(pieces), source=source, target=target)
        runs.append(
            LanguageRun(
                text=joined,
                start=group[0][1],
                end=group[-1][2],
                language=language,
                script=script,
                confidence=confidence,
                method=method,
                decision=decision,
                reason=reason,
            )
        )
        group = []

    for token in tagged:
        _piece, _start, _end, tag = token
        if tag == "punct":
            if group:
                group.append(token)
            continue
        if group:
            previous = [entry[3] for entry in group if entry[3] != "punct"]
            if previous and previous[-1] != tag:
                flush()
        group.append(token)
    flush()

    source_script = EXPECTED_SCRIPT.get(source)
    script_family = SCRIPT_FAMILY.get(source, frozenset({source_script} if source_script else set()))
    non_source = sum(
        len(run.text)
        for run in runs
        if run.script not in {"und", "punct"} and run.script not in script_family
    )
    letters = sum(len(run.text) for run in runs if run.script not in {"und", "punct"})
    share = (non_source / letters) if letters else 0.0

    # Mixedness is measured on the tokens, not on the runs: `_absorb_unknown` deliberately folds a Latin token
    # into a surrounding Devanagari run, so counting runs would hide exactly the code-switching we are looking
    # for. A script switch is a *script* change; a language switch is a Latin token whose profile says another
    # Latin-script language.
    family = script_family
    script_switches = 0
    tag_counts: dict[str, int] = {}
    for piece, _start, _end, tag in _token_tags(text):
        if tag == "punct":
            continue
        dominant_script = script_profile(piece).dominant
        if family and dominant_script not in {"und"} and dominant_script not in family:
            script_switches += 1
        if source_script == "latin" and tag not in {"und", "punct", source}:
            tag_counts[tag] = tag_counts.get(tag, 0) + 1
    # One shared function word ("a" is Portuguese *and* Spanish-ish, "no" is three languages) is an artefact of
    # closed-class overlap, not a language switch. Two tokens of the same other language, or any romanised Hindi
    # marker, is a switch.
    language_switches = sum(
        count for tag, count in tag_counts.items() if count >= 2 or tag in LOANWORD_LANGUAGES
    )
    content_tokens = [tag for _p, _s, _e, tag in _token_tags(text) if tag != "punct"]
    und_share = (
        sum(1 for tag in content_tokens if tag == "und") / len(content_tokens) if content_tokens else 0.0
    )
    dominant = _dominant(runs)
    return CodeSwitchReport(
        text=text,
        source_language=source,
        target_language=target,
        runs=tuple(runs),
        is_mixed=share >= MIXED_SHARE or script_switches > 0 or language_switches > 0,
        dominant=dominant,
        non_source_chars=non_source,
        script_switches=script_switches,
        language_switches=language_switches,
        und_share=und_share,
    )


def _dominant(runs: Iterable[LanguageRun]) -> str:
    weight: dict[str, int] = {}
    for run in runs:
        if run.language == "und":
            continue
        weight[run.language] = weight.get(run.language, 0) + len(strip_punctuation(run.text))
    if not weight:
        return "und"
    return max(weight, key=lambda language: weight[language])


def analyse_segments(segments: Iterable[object], *, source: str, target: str) -> list[CodeSwitchReport]:
    """Run `analyse` over anything with a `.text` attribute (transcript segments)."""
    reports: list[CodeSwitchReport] = []
    for segment in segments:
        text = getattr(segment, "text", None)
        if text is None:
            raise TypeError("code-switch analysis needs segments with a .text attribute")
        reports.append(analyse(text, source=source, target=target))
    return reports


def apply_plan(report: CodeSwitchReport, translate: Callable[[str], str]) -> str:
    """Splice translated runs back into their original positions.

    `translate` is called once per run marked `translate`, with the run's text only. Runs marked `keep` are
    copied verbatim, so names, numbers and already-target-language speech cannot be altered by a model that was
    not asked about them.
    """
    pieces: list[str] = []
    cursor = 0
    for run in report.runs:
        pieces.append(report.text[cursor : run.start])
        pieces.append(translate(run.text) if run.translated else run.text)
        cursor = run.end
    pieces.append(report.text[cursor:])
    return "".join(pieces)
