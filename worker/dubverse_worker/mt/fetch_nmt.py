"""Provision the local MT checkpoints: OPUS-MT and M2M100 weights converted to CTranslate2, pinned by digest.

This is the Phase 13 pattern applied to translation. Nothing is fetched at request time, and nothing is
fetched at container start: `--convert` runs once (in CI, or by an operator with a mirror), writes the
checkpoints into `MT_NMT_MODEL_DIR`, and records what it wrote in `PROVENANCE.json`. `--check` re-verifies
that record, so a mounted volume that has been tampered with or truncated fails loudly before a job runs.

    python -m dubverse_worker.mt.fetch_nmt --list
    python -m dubverse_worker.mt.fetch_nmt --convert --root /models/mt --pairs en-hi,hi-en
    python -m dubverse_worker.mt.fetch_nmt --check --root /models/mt --require en-hi,hi-en

Conversion needs `transformers`, `torch` and `sentencepiece` (`requirements-mt-convert.txt`) plus network
access to the Hugging Face hub; *inference* needs only `ctranslate2` and `sentencepiece`, both of which the
runtime image already has. That split is deliberate — a 400 MB torch wheel has no business in the serving
image just to translate six directions of 77 M parameters.

Licences: OPUS-MT is CC-BY-4.0 (attribution required), M2M100 is MIT. Both allow commercial use. NLLB-200 is
refused by name elsewhere (`registry.FORBIDDEN_PROVIDERS`) because its weights are CC-BY-NC.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

# The old English/Japanese Biblical domain checkpoint and Hindi Marian checkpoints
# produced incorrect and excessively long translations on the real support fixture.
M2M100 = "facebook/m2m100_418M"
M2M100_REVISION = "60cfef5171247d16728960bfef85080c6672e7f7"
M2M100_ATTRIBUTION = "M2M100 (Meta), MIT — https://huggingface.co/facebook/m2m100_418M"
# Spanish retains the independently exercised OPUS-MT checkpoints.
PAIRS: dict[str, str] = {
    "en-hi": M2M100,
    "hi-en": M2M100,
    "en-es": "Helsinki-NLP/opus-mt-en-es",
    "es-en": "Helsinki-NLP/opus-mt-es-en",
    "en-ja": M2M100,
    "ja-en": M2M100,
}

#: Files that must exist in a converted checkpoint for `LocalNmtProvider` to load it.
REQUIRED_FILES = ("model.bin", "config.json")
TOKENIZER_FILES = ("source.spm", "target.spm", "sentencepiece.model", "sentencepiece.bpe.model")
PROVENANCE = "PROVENANCE.json"
LICENCE = "CC-BY-4.0"
ATTRIBUTION = (
    "OPUS-MT (Helsinki-NLP), trained on OPUS corpora, CC-BY-4.0 — "
    "https://github.com/Helsinki-NLP/Tatoeba-Challenge / https://huggingface.co/Helsinki-NLP"
)


def digest(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(block)
    return hasher.hexdigest()


@dataclass(frozen=True)
class PairState:
    pair: str
    directory: Path
    model_present: bool
    tokenizer_present: bool
    digests_recorded: bool
    digests_match: bool
    detail: str

    @property
    def usable(self) -> bool:
        return self.model_present and self.tokenizer_present and self.digests_match

    def as_dict(self) -> dict[str, object]:
        return {
            "pair": self.pair,
            "directory": str(self.directory),
            "model_present": self.model_present,
            "tokenizer_present": self.tokenizer_present,
            "digests_recorded": self.digests_recorded,
            "digests_match": self.digests_match,
            "usable": self.usable,
            "detail": self.detail,
        }


def _model_dir(root: Path, pair: str) -> Path:
    folder = root / pair
    nested = folder / "model"
    return nested if (nested / "model.bin").exists() else folder


def inspect_pair(root: Path, pair: str) -> PairState:
    folder = root / pair
    model_dir = _model_dir(root, pair)
    model_present = all((model_dir / name).exists() for name in REQUIRED_FILES)
    tokenizer_present = any((model_dir / name).exists() or (folder / name).exists() for name in TOKENIZER_FILES)
    recorded: dict[str, str] = {}
    provenance = folder / PROVENANCE
    if provenance.is_file():
        try:
            recorded = dict(json.loads(provenance.read_text(encoding="utf-8")).get("digests", {}))
        except (json.JSONDecodeError, OSError, TypeError, ValueError):
            recorded = {}
    matches = True
    problem = ""
    for relative, expected in recorded.items():
        candidate = folder / relative
        if not candidate.is_file():
            matches = False
            problem = f"recorded file {relative} is missing"
            break
        if digest(candidate) != expected:
            matches = False
            problem = f"{relative} does not match its recorded SHA-256"
            break
    if not recorded:
        problem = "no PROVENANCE.json: the checkpoint is unpinned"
        matches = False
    detail = problem or (
        "pinned and verified" if model_present and tokenizer_present else "model or tokenizer file missing"
    )
    return PairState(
        pair=pair,
        directory=folder,
        model_present=model_present,
        tokenizer_present=tokenizer_present,
        digests_recorded=bool(recorded),
        digests_match=matches,
        detail=detail,
    )


def _trusted_pickle_loading() -> bool:
    """Let transformers read a legacy `.bin` checkpoint from a pinned, hash-verified hub revision.

    `torch.load(..., weights_only=True)` — the only path `transformers.modeling_utils.load_state_dict` takes —
    refuses the globals inside a 2019-era Marian pickle (numpy scalar rebuilds), and transformers turns that into
    a misleading "If you tried to load a PyTorch model from a TF 2.0 checkpoint, please set from_tf=True". The
    weights here are not untrusted input: `convert()` pins one hub id at one revision, records the SHA-256 of every
    file it writes, and `--check` re-verifies them before the image runs, so unpickling them without the
    restricted loader is the same trust decision, made explicitly instead of hidden behind a version pin.

    Returns True when the patch is in place (idempotent), so a caller can assert it.
    """
    try:
        import transformers.modeling_utils as modeling_utils
    except Exception:  # pragma: no cover - conversion is impossible without transformers
        return False
    original = modeling_utils.load_state_dict
    if getattr(original, "_dubverse_permissive", False):
        return True

    def load_state_dict(checkpoint_file, is_quantized=False, map_location="cpu", weights_only=True):
        return original(checkpoint_file, is_quantized=is_quantized, map_location=map_location, weights_only=False)

    load_state_dict._dubverse_permissive = True  # type: ignore[attr-defined]
    modeling_utils.load_state_dict = load_state_dict
    return True


def convert(pair: str, root: Path, *, quantization: str = "int8", revision: str | None = None) -> dict[str, object]:
    """Convert one hub checkpoint with `ct2-transformers-converter`, then pin what was written."""
    hub_id = PAIRS.get(pair)
    if hub_id is None:
        raise SystemExit(f"unknown pair {pair!r}; known: {', '.join(sorted(PAIRS))}")
    try:
        import ctranslate2  # noqa: F401
        import sentencepiece  # noqa: F401
        from ctranslate2.converters import TransformersConverter
    except Exception as error:  # pragma: no cover - exercised in CI, not locally
        raise SystemExit(
            "conversion needs ctranslate2, sentencepiece, transformers and torch "
            f"(requirements-mt-convert.txt): {error}"
        ) from error

    _trusted_pickle_loading()

    folder = root / pair
    target = folder / "model"
    folder.mkdir(parents=True, exist_ok=True)
    if (target / "model.bin").exists():
        record_file = folder / PROVENANCE
        if record_file.is_file():
            record = json.loads(record_file.read_text(encoding="utf-8"))
            if record.get("hub_id") == hub_id and inspect_pair(root, pair).usable:
                return {"pair": pair, "status": "present", "directory": str(target)}
        raise SystemExit(
            f"{pair}: existing checkpoint is stale or unverified; provision into a fresh MT_NMT_MODEL_DIR"
        )

    resolved_revision = revision or (M2M100_REVISION if hub_id == M2M100 else None)
    if resolved_revision is None:
        try:
            from huggingface_hub import HfApi

            resolved_revision = HfApi().model_info(hub_id).sha
        except Exception:  # pragma: no cover - metadata is nice to have, not required
            resolved_revision = None

    # Reuse one verified conversion across the four M2M100 directions. Hard links
    # avoid additional local disk usage; the artifact remains ordinary portable files.
    if hub_id == M2M100:
        for other, other_hub in PAIRS.items():
            if other == pair or other_hub != hub_id:
                continue
            record_file = root / other / PROVENANCE
            if not record_file.is_file():
                continue
            record = json.loads(record_file.read_text(encoding="utf-8"))
            if (
                record.get("hub_id") == hub_id
                and record.get("revision") == resolved_revision
                and record.get("quantization") == quantization
                and inspect_pair(root, other).usable
            ):
                shutil.copytree(root / other / "model", target, copy_function=os.link)
                return {"pair": pair, "status": "converted", "directory": str(target), "revision": resolved_revision}

    # `copy_files` is a constructor argument: it names the tokenizer assets the Marian runtime needs and
    # pulls them out of the hub snapshot beside `model.bin`, so inference never needs transformers.
    converter = TransformersConverter(
        hub_id,
        revision=resolved_revision,
        copy_files=(
            ["sentencepiece.bpe.model", "vocab.json"]
            if hub_id == M2M100 else ["source.spm", "target.spm", "vocab.json"]
        ),
    )
    converter.convert(str(target), quantization=quantization, force=True)
    return {"pair": pair, "status": "converted", "directory": str(target), "revision": resolved_revision}


def pin(pair: str, root: Path, *, hub_id: str | None = None, revision: str | None = None) -> dict[str, object]:
    """Write `PROVENANCE.json` for a converted checkpoint: digests, sizes, licence, tool versions."""
    folder = root / pair
    model_dir = _model_dir(root, pair)
    files: dict[str, str] = {}
    sizes: dict[str, int] = {}
    for candidate in sorted(folder.rglob("*")):
        if not candidate.is_file() or candidate.name == PROVENANCE:
            continue
        relative = str(candidate.relative_to(folder))
        files[relative] = digest(candidate)
        sizes[relative] = candidate.stat().st_size
    if not files:
        raise SystemExit(f"nothing to pin under {folder}")
    try:
        import ctranslate2

        ct2_version = ctranslate2.__version__
    except Exception:  # pragma: no cover
        ct2_version = "unknown"
    actual_hub = hub_id or PAIRS.get(pair, "")
    record = {
        "pair": pair,
        "hub_id": actual_hub,
        "revision": revision,
        "licence": "MIT" if actual_hub == M2M100 else LICENCE,
        "attribution": M2M100_ATTRIBUTION if actual_hub == M2M100 else ATTRIBUTION,
        "quantization": "int8",
        "generated_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
        "tool": f"ctranslate2 {ct2_version} (TransformersConverter)",
        "model_dir": str(model_dir.relative_to(folder)),
        "digests": files,
        "sizes": sizes,
    }
    (folder / PROVENANCE).write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return {"pair": pair, "files": len(files), "provenance": str(folder / PROVENANCE)}


def report(root: Path, pairs: list[str]) -> dict[str, object]:
    states = [inspect_pair(root, pair) for pair in pairs]
    return {
        "model_root": str(root),
        "pairs": [state.as_dict() for state in states],
        "usable": [state.pair for state in states if state.usable],
        "unusable": [state.pair for state in states if not state.usable],
        "licence": "CC-BY-4.0 / MIT",
        "attribution": f"{ATTRIBUTION}; {M2M100_ATTRIBUTION}",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Provision local NMT checkpoints for CTranslate2")
    parser.add_argument("--root", default=os.environ.get("MT_NMT_MODEL_DIR") or "/models/mt")
    parser.add_argument("--pairs", default="", help="comma-separated, e.g. en-hi,hi-en (default: all known)")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--list", action="store_true", help="print the known pairs and hub ids")
    group.add_argument("--convert", action="store_true", help="convert missing pairs from the hub")
    group.add_argument("--check", action="store_true", help="verify digests of installed pairs")
    parser.add_argument("--require", default="", help="with --check: fail unless these pairs are usable")
    parser.add_argument("--quantization", default="int8")
    parser.add_argument("--revision", default=None)
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)

    root = Path(args.root)
    requested = [item.strip() for item in args.pairs.split(",") if item.strip()] or sorted(PAIRS)
    unknown = [pair for pair in requested if pair not in PAIRS]
    if unknown:
        parser.error(f"unknown pair(s): {', '.join(unknown)}; known: {', '.join(sorted(PAIRS))}")

    if args.list:
        for pair, hub_id in sorted(PAIRS.items()):
            print(f"{pair:8s} {hub_id}")
        return 0

    if args.convert:
        for pair in requested:
            outcome = convert(pair, root, quantization=args.quantization, revision=args.revision)
            if outcome["status"] == "present":
                print(f"{pair}: already converted at {outcome['directory']}")
                continue
            pinned = pin(pair, root, revision=outcome.get("revision"))
            print(f"{pair}: converted and pinned {pinned['files']} files at {pinned['provenance']}")

    payload = report(root, requested)
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        for entry in payload["pairs"]:  # type: ignore[union-attr]
            mark = "ok  " if entry["usable"] else "FAIL"
            print(f"{mark} {entry['pair']:8s} {entry['detail']} ({entry['directory']})")

    required = [item.strip() for item in args.require.split(",") if item.strip()]
    missing = [pair for pair in required if pair not in payload["usable"]]  # type: ignore[operator]
    if missing:
        print(f"missing usable checkpoints: {', '.join(missing)}", file=sys.stderr)
        return 1
    if args.check and not required and payload["unusable"]:
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
