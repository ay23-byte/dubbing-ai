"""Operator-only local model provisioning. No metered APIs or model downloads during jobs.

Run with the worker's locked ASR/MT/TTS dependencies and conversion tools installed.
The default is verification, not downloading. The optional download mode resolves
public model repositories to concrete revisions before obtaining any weights.
"""
from __future__ import annotations

import argparse
from pathlib import Path

from .models import fetch_asr, verify_whisper_pins
from .mt import fetch_nmt
from .tts import fetch_models


def provision(root: Path, *, download: bool, primary: str, secondary: str, pairs: list[str]) -> None:
    if primary == secondary:
        raise ValueError("primary and QA Whisper checkpoint names must differ")
    if primary not in {"tiny", "base", "small", "medium", "large-v3"}:
        raise ValueError("unregistered primary Whisper checkpoint")
    if secondary not in {"tiny", "base", "small", "medium", "large-v3"}:
        raise ValueError("unregistered secondary Whisper checkpoint")
    if not pairs or any(pair not in fetch_nmt.PAIRS for pair in pairs):
        raise ValueError("select only registered OPUS-MT pairs")
    if download:
        from huggingface_hub import HfApi

        hub = HfApi()
        for model, directory in ((primary, "whisper"), (secondary, "qa-whisper")):
            path = root / directory
            if (path / "asr-pins.json").exists():
                verify_whisper_pins(path, model)
            else:
                revision = hub.model_info(f"Systran/faster-whisper-{model}").sha
                if not revision or len(revision) != 40:
                    raise ValueError(f"cannot resolve immutable revision for {model}")
                fetch_asr(model, path, revision=revision)
        for pair in pairs:
            revision = hub.model_info(fetch_nmt.PAIRS[pair]).sha
            if not revision or len(revision) != 40:
                raise ValueError(f"cannot resolve immutable revision for {pair}")
            result = fetch_nmt.convert(pair, root / "mt", revision=revision)
            if result["status"] != "present":
                fetch_nmt.pin(pair, root / "mt", revision=result["revision"])
        fetch_models.download(root / "kokoro")
    verify_whisper_pins(root / "whisper", primary)
    verify_whisper_pins(root / "qa-whisper", secondary)
    if fetch_nmt.main(["--root", str(root / "mt"), "--check", "--require", ",".join(pairs)]):
        raise ValueError("one or more translation models are missing or corrupt")
    if fetch_models.main(["--root", str(root / "kokoro"), "--check"]):
        raise ValueError("Kokoro model verification failed")
    print("Local model files verified; real inference and end-to-end acceptance are still required.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--download", action="store_true")
    parser.add_argument("--primary", default="base")
    parser.add_argument("--secondary", default="small")
    parser.add_argument("--pairs", default=",".join(sorted(fetch_nmt.PAIRS)))
    args = parser.parse_args()
    provision(args.root, download=args.download, primary=args.primary, secondary=args.secondary,
              pairs=args.pairs.split(","))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
