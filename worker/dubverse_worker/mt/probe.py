"""Ask the engine, inside the image, why a direction reads the way it does.

Phase 14's first real runs produced text that looked plausible in every automated check and was nonsense: forty
repetitions of the first word of each line, then — once the decoder was no longer prefixed — a wandering list of
synonyms of "morning". A score cannot say which part of the recipe is wrong, so this probe prints the whole
recipe for one sentence: the source pieces, the hypothesis tokens, and the text under several decoding settings
and compute types.

It is deliberately a *module* rather than a heredoc in the workflow: it can be read, reviewed and run by hand, and
the workflow only has to name it.

    python -m dubverse_worker.mt.probe --pair en-hi
    python -m dubverse_worker.mt.probe --pair en-hi --text "Your order 48213 was shipped on 12 March."

Output is printed as GitHub workflow notices when `GITHUB_ACTIONS` is set, so the result is readable from the
check-runs API; otherwise as plain lines.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

SAMPLE = "Good morning, this is Priya calling from Aurora Support."


#: Set by `main`: workflow commands only when asked for, because a plain run should not emit them.
NOTICES = bool(os.environ.get("GITHUB_ACTIONS"))


def _escape(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _notice(title: str, body: str) -> None:
    """One line, published as a workflow notice when the caller asked for it.

    A container started by `docker run` does not inherit `GITHUB_ACTIONS`, so the flag has to be passed
    explicitly (`--notices`): without it the probe's findings land in a runner log, and this repository cannot
    download those.
    """
    text = " ".join(str(body).split())[:900]
    print(f"[{title}] {text}", flush=True)
    if NOTICES:
        print(f"::notice title={title}::{_escape(text)}", flush=True)


def _fail(title: str, error: BaseException) -> None:
    import traceback

    tail = "".join(traceback.format_exception_only(type(error), error)).strip()
    if NOTICES:
        print(f"::error title={title}::{_escape(tail)}", flush=True)


def _decode(translator: Any, target_spm: Any, tokens: list[str], **options: Any) -> tuple[list[str], str]:
    results = translator.translate_batch([tokens], **options)
    hypotheses = getattr(results[0], "hypotheses", None) or [results[0]]
    output = list(hypotheses[0])
    if output and output[0] == "</s>":
        output = output[1:]
    text = target_spm.decode(output) if output else ""
    return output, " ".join(text.split())


def _prefix_probe(translator: Any, source_spm: Any, target_spm: Any, tokens: list[str], prefixes: list[str]) -> None:
    """Does the checkpoint want a target-language token in front of the source?

    Some OPUS-MT checkpoints cover a language *group* rather than one language ("en-jap") and only know which
    language to write when the source sentence starts with a token like `>>jpn<<`. A direction that reads as
    nonsense while every other direction reads fine is exactly that symptom, and this says whether the token
    fixes it instead of assuming.
    """
    for prefix in prefixes:
        prefixed = ([prefix] if prefix != "none" else []) + tokens
        try:
            output, rendered = _decode(
                translator, target_spm, prefixed, beam_size=1, max_decoding_length=96, end_token="</s>"
            )
        except Exception as error:  # pragma: no cover - depends on the wheel
            _notice(f"probe prefix {prefix}", f"failed: {error}")
            continue
        _notice(f"probe prefix {prefix}", f"{len(output)} tokens | {rendered[:300]}")


def probe(
    pair: str,
    text: str,
    *,
    root: str | None = None,
    device: str = "cpu",
    prefixes: list[str] | None = None,
) -> int:
    """Print what the checkpoint does with one sentence under several settings."""
    _notice("probe start", f"pair={pair} root={root} device={device} notices={NOTICES}")
    from .providers.local_nmt import LocalNmtProvider

    source, _, target = pair.partition("-")
    if not source or not target:
        print(f"pair must look like en-hi, got {pair!r}", file=sys.stderr)
        return 2
    provider = LocalNmtProvider(model_root=root, device=device, compute_type="int8")
    folder = provider.pair_directory(source, target)
    if folder is None:
        print(f"no {pair} checkpoint under {provider.model_root}", file=sys.stderr)
        return 3
    _notice("probe model", f"{pair} at {folder}")

    import ctranslate2
    import sentencepiece

    from .providers.local_nmt import SOURCE_SPM, TARGET_SPM, source_tokens

    # The conversion copies the SentencePiece models beside the CTranslate2 model, so they can be in the pair
    # folder or in its `model/` directory. Resolve them the way the provider does instead of assuming a layout:
    # the first probe run died on `/models/mt/en-hi/source.spm`, which is not where they are.
    model_dir = folder / "model" if (folder / "model").is_dir() else folder
    source_spm_path = provider._first(folder, SOURCE_SPM) or provider._first(model_dir, SOURCE_SPM)
    target_spm_path = provider._first(folder, TARGET_SPM) or provider._first(model_dir, TARGET_SPM)
    _notice("probe files", f"model={model_dir} source.spm={source_spm_path} target.spm={target_spm_path}")
    if source_spm_path is None or target_spm_path is None:
        print("the checkpoint has no SentencePiece models", file=sys.stderr)
        return 4
    source_spm = sentencepiece.SentencePieceProcessor(model_file=str(source_spm_path))
    target_spm = sentencepiece.SentencePieceProcessor(model_file=str(target_spm_path))
    config = json.loads((model_dir / "config.json").read_text(encoding="utf-8"))
    tokens = source_tokens(text, source_spm, auto_source_eos=config.get("add_source_eos") is True)
    multilingual = source_spm_path.name == "sentencepiece.bpe.model"
    if multilingual:
        tokens.insert(0, f"__{source}__")
    _notice("probe source", f"{len(tokens)} pieces: {' '.join(tokens)}")
    _notice("probe target pieces", str(target_spm.encode("Good morning", out_type=str)))

    # ---- the pipeline, not just the provider: this is what a job actually runs, and it is where the text was
    # being replaced by a second translation.
    try:
        from ..adapters import Segment, TranslationAdapter
        from ..config import load_config
        from ..mt.providers.base import FallbackChain, RetryPolicy
        from ..mt.registry import build_provider

        chain = FallbackChain(
            [build_provider(load_config())], policy=RetryPolicy(attempts=1), sleep=lambda _s: None
        )
        adapter = TranslationAdapter(chain)
        out = adapter.translate(
            [
                Segment(index=0, start_seconds=0.0, end_seconds=4.0, source_text=SAMPLE),
                Segment(
                    index=1,
                    start_seconds=4.0,
                    end_seconds=9.0,
                    source_text="Your order 48213 was shipped on 12 March.",
                ),
            ],
            source=source,
            target=target,
            glossary={"name": "probe", "terms": [{"source": "Aurora Support", "do_not_translate": True}]},
        )
        _notice("probe pipeline", " || ".join(f"{item.index}:{item.translated_text[:160]}" for item in out))
        outcome = adapter.last_outcome
        if outcome is not None:
            for check in outcome.report.checks:
                _notice(
                    f"probe check {check.name}",
                    f"executed={check.executed} flagged={check.flagged} {check.detail}",
                )
            for segment in outcome.segments:
                _notice(
                    f"probe segment {segment.segment_id}",
                    f"flags={segment.flags} qa={list(segment.qa)} text={segment.text[:160]}",
                )
    except Exception as error:
        _fail("probe pipeline", error)

    if prefixes:
        try:
            greedy = ctranslate2.Translator(str(model_dir), device=device, compute_type="int8")
            _prefix_probe(greedy, source_spm, target_spm, tokens, prefixes)
        except Exception as error:  # pragma: no cover - depends on the wheel
            _fail("probe prefixes", error)

    for compute_type in ("int8", "float32"):
        try:
            translator = ctranslate2.Translator(str(model_dir), device=device, compute_type=compute_type)
        except Exception as error:  # pragma: no cover - depends on the wheel
            _notice(f"probe {compute_type}", f"unavailable: {error}")
            continue
        settings = {
            "greedy+end": dict(beam_size=1, max_decoding_length=96, end_token="</s>"),
            "beam4+end": dict(beam_size=4, max_decoding_length=96, end_token="</s>"),
            "beam4+end+prefix": dict(
                beam_size=4, max_decoding_length=96, end_token="</s>", target_prefix=[["</s>"]]
            ),
            "beam4+norepeat": dict(
                beam_size=4, max_decoding_length=96, end_token="</s>", no_repeat_ngram_size=3
            ),
        }
        for label, options in settings.items():
            if multilingual:
                options["target_prefix"] = [[f"__{target}__"]]
            try:
                output, rendered = _decode(translator, target_spm, tokens, **options)
            except Exception as error:  # pragma: no cover - depends on the wheel
                _notice(f"probe {compute_type} {label}", f"failed: {error}")
                continue
            _notice(
                f"probe {compute_type} {label}",
                f"{len(output)} tokens | {rendered[:300]}",
            )
        del translator
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Probe one MT direction inside the image")
    parser.add_argument("--pair", default="en-hi")
    parser.add_argument("--text", default=SAMPLE)
    parser.add_argument("--root", default=None)
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--notices", action="store_true", help="emit GitHub workflow notices")
    parser.add_argument(
        "--prefixes",
        default="",
        help='comma separated target tokens to try in front of the source, or "none", e.g. >>jpn<<,>>jap<<',
    )
    args = parser.parse_args(argv)

    global NOTICES
    NOTICES = NOTICES or args.notices
    try:
        prefixes = [item.strip() for item in args.prefixes.split(",") if item.strip()]
        return probe(args.pair, args.text, root=args.root, device=args.device, prefixes=prefixes)
    except BaseException as error:
        _fail(f"probe {args.pair}", error)
        raise


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
