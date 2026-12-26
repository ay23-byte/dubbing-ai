"""The Phase 04 evaluation harness: golden references, measured scores, honest gaps.

Two things this file refuses to do, both deliberately:

* **It never estimates a score it could not measure.** A pair that needs a vendor key is reported as
  `not_executable`, with the reason and the exact command that would run it once a key exists.
* **It never scores a translation it did not run.** The executable rows come from a real provider (the
  in-repo transliterator, or a configured vendor adapter) called through `translate_segments` — the same
  code path a job uses — and the candidate text is compared against a hand-authored reference.

The output is `docs/phase04/mt-evaluation.json` plus a generated markdown table; the prose around it lives
in `docs/PHASE_04_MT_EVALUATION.md`, which quotes these numbers rather than restating them from memory.

Run it with::

    cd worker && python -m dubverse_worker.mt.evaluate            # everything that can run here
    cd worker && python -m dubverse_worker.mt.evaluate --only hi-latn-hi-request
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..errors import WorkerError
from .capabilities import DEFAULT_REGISTRY
from .metrics import PairScore, corpus_chrf, corpus_ter, entity_recall, score_pairs
from .pipeline import TranslationOptions, TranslationOutcome, translate_segments
from .providers.base import FallbackChain, RetryPolicy
from .types import MtError, TranslationSegment

CORPUS_PATH = (
    Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "mt" / "golden-corpus.json"
)
DEFAULT_OUTPUT = Path(__file__).resolve().parents[3] / "docs" / "phase04" / "mt-evaluation.json"

#: Pairs that need a vendor. Kept explicit so the artifact cannot silently omit a promised pair.
VENDOR_PAIRS = {
    ("en", "hi"): "gemini",
    ("hi", "en"): "gemini",
    ("en", "ja"): "gemini",
    ("en", "es"): "gemini",
}


# ---------------------------------------------------------------------------- corpus


@dataclass
class Item:
    id: str
    source_language: str
    target_language: str
    tone: str
    tags: list[str]
    segments: list[dict[str, Any]]

    def as_record(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "source_language": self.source_language,
            "target_language": self.target_language,
            "tone": self.tone,
            "tags": list(self.tags),
            "segments": len(self.segments),
        }


def load_corpus(path: Path | None = None) -> tuple[dict[str, Any], list[Item]]:
    document = json.loads((path or CORPUS_PATH).read_text(encoding="utf-8"))
    items = [
        Item(
            id=entry["id"],
            source_language=entry["source_language"],
            target_language=entry["target_language"],
            tone=entry.get("tone") or "neutral",
            tags=list(entry.get("tags") or []),
            segments=list(entry["segments"]),
        )
        for entry in document["items"]
    ]
    return {"description": document.get("description", ""), "provenance": document.get("provenance", {})}, items


def as_segments(item: Item) -> list[TranslationSegment]:
    """The corpus in pipeline shape: ids, authored durations and speaker labels preserved."""
    cursor = 0
    segments = []
    for entry in item.segments:
        duration = int(entry.get("duration_ms") or 2500)
        segments.append(
            TranslationSegment(
                segment_id=int(entry["id"]),
                sequence=int(entry["id"]),
                start_ms=cursor,
                end_ms=cursor + duration,
                source_text=entry["source"],
                source_language=item.source_language,
                speaker_label="SPEAKER_00",
            )
        )
        cursor += duration
    return segments


# ---------------------------------------------------------------------------- providers


def _chain_for(provider: str) -> FallbackChain:
    """Build a real provider chain from the same registry a job uses, or explain why we cannot."""
    from ..config import load_config
    from .registry import build_provider

    config = load_config({})
    provider_object = build_provider(config, name=provider, env=dict(os.environ))
    return FallbackChain([provider_object], policy=RetryPolicy(attempts=1), sleep=lambda _seconds: None)


def _evaluate_item(item: Item, provider: str) -> dict[str, Any]:
    """Translate one item with a real provider and score it against the references."""
    references = {int(entry["id"]): entry["reference"] for entry in item.segments}
    chain = _chain_for(provider)
    options = TranslationOptions(
        source_language=item.source_language,
        target_language=item.target_language,
        tone=item.tone,
    )
    outcome: TranslationOutcome = translate_segments(as_segments(item), options, chain=chain)

    pairs = [(segment.segment_id, segment.text, references[segment.segment_id]) for segment in outcome.segments]
    scores: list[PairScore] = score_pairs(pairs)
    return {
        "item": item.as_record(),
        "outcome": "executed",
        "provider": outcome.provider,
        "model": outcome.model,
        "score": scores_summary(scores),
        "segments": [
            {
                "segment_id": segment.segment_id,
                "candidate": segment.text,
                "reference": references[segment.segment_id],
                "score": next(score.as_dict() for score in scores if score.segment_id == segment.segment_id),
                "flags": list(segment.flags),
                "status": segment.status,
            }
            for segment in outcome.segments
        ],
        "quality": outcome.report.as_dict(),
        "timeline": {
            "ids_preserved": [segment.segment_id for segment in outcome.segments]
            == [int(entry["id"]) for entry in item.segments],
            "timestamps_preserved": [(segment.start_ms, segment.end_ms) for segment in outcome.segments]
            == [(segment.start_ms, segment.end_ms) for segment in as_segments(item)],
        },
        "cost": outcome.cost.as_dict(),
    }


def scores_summary(scores: Sequence[PairScore]) -> dict[str, Any]:
    return {
        "segments": len(scores),
        "chrf": round(corpus_chrf(list(scores)), 4),
        "ter": round(corpus_ter(list(scores)), 4),
        "entity_recall": round(entity_recall(list(scores)), 4),
    }


# ---------------------------------------------------------------------------- controls


def controls(item: Item) -> dict[str, Any]:
    """Prove the metrics discriminate: a reference against itself, and against a corrupted copy.

    These are *not* translations and are labelled as controls. Without them a score table would not show
    whether the score can tell a good candidate from a wrong one.
    """
    references = [(int(entry["id"]), entry["reference"], entry["reference"]) for entry in item.segments]
    perfect = score_pairs(references)
    corrupted = [
        (
            int(entry["id"]),
            entry["reference"].replace("9", "7").replace("5", "3").replace("2", "1"),
            entry["reference"],
        )
        for entry in item.segments
    ]
    damaged = score_pairs(corrupted)
    return {
        "note": (
            "controls: the reference scored against itself, and against itself with its digits altered. "
            "Not translations."
        ),
        "reference_vs_itself": scores_summary(perfect),
        "reference_vs_altered_digits": scores_summary(damaged),
    }


# ---------------------------------------------------------------------------- the run


def evaluate(*, only: str | None = None, corpus_path: Path | None = None) -> dict[str, Any]:
    manifest, items = load_corpus(corpus_path)
    payload: dict[str, Any] = {
        "generated_by": "worker/dubverse_worker/mt/evaluate.py",
        "corpus": {
            "path": "worker/tests/fixtures/mt/golden-corpus.json",
            "description": manifest["description"],
            "provenance": manifest["provenance"],
        },
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "machine": platform.machine(),
            "network_available": bool(os.environ.get("MT_EVAL_ASSUME_NETWORK")),
        },
        "registry": DEFAULT_REGISTRY.as_dict(),
        "items": [],
        "controls": [],
        "providers": _provider_availability(),
    }

    # Controls are pure metric work with no provider involved: run them over the digit-bearing item, so
    # the entity comparison is exercised even when no vendor key exists.
    control_item = next(
        (
            item
            for item in items
            if any(
                any(character.isdigit() for character in entry["reference"])
                for entry in item.segments
            )
        ),
        items[0],
    )

    for item in items:
        if only and item.id != only:
            continue
        pair = (item.source_language, item.target_language)
        provider_name = "script_variant" if "script-variant" in item.tags else VENDOR_PAIRS.get(pair, "")
        if not provider_name:
            payload["items"].append(
                {
                    "item": item.as_record(),
                    "outcome": "not_executable",
                    "reason": "no provider in this build serves this pair",
                }
            )
            continue
        try:
            record = _evaluate_item(item, provider_name)
        except (MtError, WorkerError) as error:
            payload["items"].append(
                {
                    "item": item.as_record(),
                    "outcome": "not_executable",
                    "provider_requested": provider_name,
                    "reason": f"{error.code}: {getattr(error, 'message', str(error))}"[:300],
                    "rerun": _rerun_command(item, provider_name),
                }
            )
            print(f"  {item.id:<28} not_executable  {error.code}", flush=True)
            continue
        payload["items"].append(record)
        print(
            f"  {item.id:<28} executed        "
            f"chrF={record['score']['chrf']:.4f} TER={record['score']['ter']:.4f} "
            f"entities={record['score']['entity_recall']:.4f}",
            flush=True,
        )
        if item.id == control_item.id:
            payload["controls"].append({"item": item.as_record(), **controls(item)})

    if not payload["controls"]:
        # Even if that item could not run, its metric sensitivity is worth recording.
        payload["controls"].append({"item": control_item.as_record(), **controls(control_item)})

    return payload


def _rerun_command(item: Item, provider: str) -> str:
    return (
        f"MT_PROVIDER={provider} PROVIDER_API_KEY_MT=... MONTHLY_SPEND_CAP_USD=... "
        f"python -m dubverse_worker.mt.evaluate --only {item.id}"
    )


def _provider_availability() -> dict[str, Any]:
    """What each provider reports *here*, by attempting to construct it — evidence, not documentation."""
    from ..config import load_config
    from .registry import availability_report

    return availability_report(load_config({}), env=dict(os.environ))


# ---------------------------------------------------------------------------- rendering


def render_markdown(payload: dict[str, Any]) -> str:
    lines = [
        "# Phase 04 translation evaluation",
        "",
        "Generated by `worker/dubverse_worker/mt/evaluate.py`. Every executed row below was produced by",
        "running the translation pipeline on the corpus in `worker/tests/fixtures/mt/golden-corpus.json`",
        "and scoring its output against a hand-authored reference. Rows marked not-executable were not run",
        "and carry no score.",
        "",
        "| Pair | Item | Outcome | Provider | chrF | TER | Entity recall | Segments |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for entry in payload["items"]:
        item = entry["item"]
        pair = f"{item['source_language']} → {item['target_language']}"
        if entry["outcome"] == "executed":
            score = entry["score"]
            lines.append(
                f"| {pair} | `{item['id']}` | executed | {entry['provider']} ({entry['model']}) | "
                f"{score['chrf']:.4f} | {score['ter']:.4f} | {score['entity_recall']:.4f} | {score['segments']} |"
            )
        else:
            lines.append(
                f"| {pair} | `{item['id']}` | not executable | {entry.get('provider_requested', '—')} | — | — | — | — |"
            )
    lines += ["", "## Controls", ""]
    for entry in payload["controls"]:
        perfect = entry["reference_vs_itself"]
        damaged = entry["reference_vs_altered_digits"]
        lines.append(
            f"* `{entry['item']['id']}`: reference vs itself chrF {perfect['chrf']:.4f} / "
            f"TER {perfect['ter']:.4f}; with digits altered chrF {damaged['chrf']:.4f} / "
            f"TER {damaged['ter']:.4f} / entity recall {damaged['entity_recall']:.4f}"
        )
    lines += ["", "## Why the vendor pairs are not executed here", ""]
    for entry in payload["items"]:
        if entry["outcome"] == "not_executable":
            lines.append(f"* `{entry['item']['id']}`: {entry['reason']}")
            if entry.get("rerun"):
                lines.append(f"  * rerun: `{entry['rerun']}`")
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the Phase 04 translation evaluation")
    parser.add_argument("--only", help="evaluate a single corpus item by id")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT), help="where to write the JSON artifact")
    parser.add_argument("--markdown", default="", help="optional path for the generated markdown table")
    args = parser.parse_args(argv)

    payload = evaluate(only=args.only)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {output}")
    if args.markdown:
        Path(args.markdown).write_text(render_markdown(payload), encoding="utf-8")
        print(f"wrote {args.markdown}")

    executed = [entry for entry in payload["items"] if entry["outcome"] == "executed"]
    skipped = [entry for entry in payload["items"] if entry["outcome"] != "executed"]
    print(f"{len(executed)} item(s) executed, {len(skipped)} not executable in this environment")
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    sys.exit(main())
