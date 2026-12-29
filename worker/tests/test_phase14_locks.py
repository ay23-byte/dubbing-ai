"""Phase 14.05: the translation closure, split into serving and provisioning halves.

The claim Phase 14 makes is narrow and checkable: the *serving* image can translate with CTranslate2 and
SentencePiece and no torch, and the provisioning script is the only thing that needs torch. These tests read the
files, so they fail if someone "simplifies" by putting torch back into the runtime path.
"""

from __future__ import annotations

import re
from pathlib import Path

WORKER = Path(__file__).resolve().parents[1]
ROOT = WORKER.parent

PINS = re.compile(r"^([A-Za-z0-9_.\-]+)==([A-Za-z0-9_.\-+]+)$")


def pins(name: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for line in (WORKER / name).read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        match = PINS.match(line)
        assert match, f"{name}: {line!r} is not an exact pin (rule R9)"
        found[match.group(1).lower().replace("_", "-")] = match.group(2)
    return found


def test_the_serving_lock_has_what_translation_needs_and_nothing_heavier() -> None:
    lock = pins("requirements.mt.lock.txt")
    assert lock["ctranslate2"] == "4.9.5"
    assert lock["sentencepiece"] == "0.2.3"
    for heavy in ("torch", "transformers", "spacy", "nvidia-cublas-cu12", "nvidia-cudnn-cu12"):
        assert heavy not in lock, f"{heavy} must not ship in the serving image"


def test_the_provisioning_closure_is_separate_and_pinned() -> None:
    convert = pins("requirements-mt-convert.txt")
    assert convert["torch"] and convert["transformers"] and convert["ctranslate2"]
    assert convert["sentencepiece"] == pins("requirements.mt.lock.txt")["sentencepiece"]
    # transformers 5 renamed the loading entry points the CTranslate2 converter calls by name.
    assert convert["transformers"].startswith("4.")


def test_the_shared_pins_agree_with_the_asr_and_runtime_locks() -> None:
    mt = pins("requirements.mt.lock.txt")
    runtime = pins("requirements.runtime.lock.txt")
    asr = pins("requirements.asr.lock.txt")
    for package in ("ctranslate2", "numpy", "pyyaml"):
        assert mt[package] == asr.get(package) or mt[package] == runtime.get(package), package


def test_the_image_installs_the_translation_lock() -> None:
    dockerfile = (WORKER / "Dockerfile").read_text(encoding="utf-8")
    assert "requirements.mt.lock.txt" in dockerfile
    assert "INSTALL_MT" in dockerfile
    assert "requirements-mt-convert.txt" not in dockerfile, "the conversion closure must never enter the image"


def test_the_provider_does_not_import_torch_or_transformers_anywhere() -> None:
    module = (WORKER / "dubverse_worker" / "mt" / "providers" / "local_nmt.py").read_text(encoding="utf-8")
    code = module.split('"""', 2)[2]  # skip the module docstring, which explains the split
    assert "import torch" not in code
    assert "from transformers" not in code
    # The two engines are imported lazily, so an image without them still imports the module.
    assert "import ctranslate2" in code and "import sentencepiece" in code


def test_the_fetch_script_declares_the_same_directions_as_the_capability() -> None:
    from dubverse_worker.mt.capabilities import NMT
    from dubverse_worker.mt.fetch_nmt import M2M100, M2M100_REVISION, PAIRS

    declared = {tuple(pair.split("-")) for pair in PAIRS}
    assert declared == NMT.pairs
    assert all(PAIRS[pair] == M2M100 for pair in ("en-hi", "hi-en", "en-ja", "ja-en"))
    assert re.fullmatch(r"[0-9a-f]{40}", M2M100_REVISION)
    assert PAIRS["en-es"] == "Helsinki-NLP/opus-mt-en-es"


def test_nllb_stays_forbidden() -> None:
    import pytest
    from dubverse_worker.config import load_config
    from dubverse_worker.errors import ProviderNotConfigured
    from dubverse_worker.mt.registry import build_provider

    with pytest.raises(ProviderNotConfigured):
        build_provider(load_config(), name="nllb")


def test_the_phase14_workflow_runs_every_direction() -> None:
    workflow = (ROOT / ".github" / "workflows" / "phase14-crosslingual.yml").read_text(encoding="utf-8")
    for pair in ("en-hi", "hi-en", "en-hi-Latn", "en-es", "es-en", "en-ja", "ja-en"):
        assert pair in workflow, pair
    assert "--require" in workflow, "a BLOCKED direction must fail the job, not pass quietly"
    assert "MT_NMT_MODEL_DIR=/models/mt" in workflow
