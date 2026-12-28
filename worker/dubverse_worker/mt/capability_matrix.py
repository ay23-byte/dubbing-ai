"""The language capability matrix: which language can be recognised, translated and spoken, and by what.

Three different engines decide this, and they disagree, which is exactly why the matrix is generated from code
instead of being written by hand:

  * **recognition** — faster-whisper supports ~100 codes, but only the languages this repository evaluates and
    ships fixtures for are listed here, with the ones whose WER has actually been measured marked;
  * **translation** — OPUS-MT ships six directions. A language pair is available only if a checkpoint exists for
    that direction; `hi-Latn` is reached by translating into `hi` and converting the script;
  * **synthesis** — Kokoro speaks a fixed set, and `hi-Latn` is spoken by the Hindi voice after an internal
    Devanagari conversion (`tts.synth.SCRIPT_ADAPTED`).

A direction is only honest if all three columns are filled. `--markdown` prints the table that
`docs/phase14/capability-matrix.md` contains; `worker/tests/test_phase14_matrix.py` fails if the two drift.

    python -m dubverse_worker.mt.capability_matrix --markdown
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from typing import Any

from .capabilities import NMT, SCRIPT_VARIANT
from .language_id import EXPECTED_SCRIPT

#: Languages the worker can recognise today, with the measured WER where one exists. The number is the Phase 13
#: container evidence (`docs/PHASE_13_REPORT.md` §3.2) or the Phase 14 run; `None` means recognised but not scored.
RECOGNITION: dict[str, float | None] = {
    "en": 0.0588,
    "hi": 1.0000,
    "es": 0.0833,
    "ja": 0.0625,
}

#: Languages Kokoro speaks, and the voice family used for each. `hi-Latn` is spoken by the Hindi voice.
SYNTHESIS: dict[str, str] = {
    "en": "kokoro en (af_heart / am_eric)",
    "hi": "kokoro hi (hf_alpha / hm_psi)",
    "hi-Latn": "kokoro hi via Devanagari conversion (hf_alpha / hm_psi)",
    "es": "kokoro es (ef_dora / em_alex)",
    "ja": "kokoro ja (jf_alpha / jm_kumo)",
}

DISPLAY = {"en": "English", "hi": "Hindi", "hi-Latn": "Hinglish (Latin script)", "es": "Spanish", "ja": "Japanese"}


@dataclass(frozen=True)
class Direction:
    """One source → target direction and what each engine can do with it."""

    source: str
    target: str
    recognition: str
    translation: str
    synthesis: str
    reachable: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "target": self.target,
            "source_language": DISPLAY.get(self.source, self.source),
            "target_language": DISPLAY.get(self.target, self.target),
            "recognition": self.recognition,
            "translation": self.translation,
            "synthesis": self.synthesis,
            "reachable": self.reachable,
        }


def _recognition(source: str) -> tuple[str, bool]:
    if source in RECOGNITION:
        wer = RECOGNITION[source]
        detail = f"faster-whisper, WER {wer:.4f}" if wer is not None else "faster-whisper, not scored"
        return detail, True
    return "no recogniser", False


def _translation(source: str, target: str) -> tuple[str, bool]:
    if (source, target) in NMT.pairs:
        return "OPUS-MT (local, CC-BY-4.0)", True
    if target == "hi-Latn" and (source, "hi") in NMT.pairs:
        return "OPUS-MT into hi + in-repo transliteration", True
    if (source, target) in (SCRIPT_VARIANT.pairs or frozenset()):
        return "script_variant (transliteration only)", True
    return "no checkpoint", False


def _synthesis(target: str) -> tuple[str, bool]:
    if target in SYNTHESIS:
        return SYNTHESIS[target], True
    return "no voice", False


def directions() -> list[Direction]:
    """Every ordered pair of the languages this repository names, with its three verdicts.

    Sources are the languages that can be *recognised*; targets are those plus the ones that can only ever be a
    target (`hi-Latn` is recognised as Hindi or English, never as itself, so it appears on the right-hand side
    only). That asymmetry is the honest reading of the engines, and it is why `en→hi-Latn` is reachable while
    `hi-Latn→en` is not a direction this build claims.
    """
    sources = sorted(RECOGNITION)
    targets = sorted(set(RECOGNITION) | set(SYNTHESIS))
    found: list[Direction] = []
    for source in sources:
        for target in targets:
            if source == target:
                continue
            recognition, can_recognise = _recognition(source)
            translation, can_translate = _translation(source, target)
            synthesis, can_speak = _synthesis(target)
            found.append(
                Direction(
                    source=source,
                    target=target,
                    recognition=recognition,
                    translation=translation,
                    synthesis=synthesis,
                    reachable=can_recognise and can_translate and can_speak,
                )
            )
    return found


def payload() -> dict[str, Any]:
    found = directions()
    return {
        "version": 1,
        "languages": {
            code: {
                "name": DISPLAY.get(code, code),
                "script": EXPECTED_SCRIPT.get(code, "unknown"),
                "recognition": RECOGNITION.get(code),
                "synthesis": SYNTHESIS.get(code),
            }
            for code in sorted(set(RECOGNITION) | set(SYNTHESIS))
        },
        "directions": [direction.as_dict() for direction in found],
        "reachable": [f"{d.source}->{d.target}" for d in found if d.reachable],
        "unreachable": [f"{d.source}->{d.target}" for d in found if not d.reachable],
    }


def markdown() -> str:
    found = directions()
    lines = [
        "# Language capability matrix (Phase 14)",
        "",
        "Generated by `python -m dubverse_worker.mt.capability_matrix --markdown`. A direction is **reachable** only",
        "when a recogniser, a translation route and a voice all exist for it; the three columns say which engine",
        "provides each, so a gap is visible instead of being discovered in production.",
        "",
        "| Source | Target | Recognition | Translation | Synthesis | Reachable |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for direction in found:
        lines.append(
            "| {s} | {t} | {r} | {tr} | {sy} | {ok} |".format(
                s=DISPLAY.get(direction.source, direction.source),
                t=DISPLAY.get(direction.target, direction.target),
                r=direction.recognition,
                tr=direction.translation,
                sy=direction.synthesis,
                ok="yes" if direction.reachable else "no",
            )
        )
    reachable = [f"{d.source}→{d.target}" for d in found if d.reachable]
    lines += [
        "",
        f"**{len(reachable)} reachable directions:** " + ", ".join(f"`{item}`" for item in reachable) + ".",
        "",
        "Everything else in the table is refused with a code before a job is accepted: no recogniser, no",
        "checkpoint for that direction (OPUS-MT is bilingual — `hi→es` would need a pivot, and pivoting is not",
        "offered as translation), or no voice.",
        "",
        "Recognition numbers are the measured WER from `docs/PHASE_13_REPORT.md` §3.2 and the Phase 14 evidence;",
        "the Hindi figure of 1.0000 is the recogniser failing on the Phase 05 Hindi fixture and is carried forward",
        "unchanged rather than quietly dropped — see §4.2 of `docs/PHASE_14_REPORT.md` for what the Phase 14 run",
        "measured instead.",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Language capability matrix")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--markdown", action="store_true")
    parser.add_argument("--out", default=None)
    args = parser.parse_args(argv)
    if args.markdown:
        text = markdown()
        if args.out:
            from pathlib import Path

            Path(args.out).write_text(text, encoding="utf-8")
            print(f"wrote {args.out}")
        else:
            print(text)
        return 0
    print(json.dumps(payload(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
