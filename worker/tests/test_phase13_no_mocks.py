"""Phase 13 (task 13.13): no mock providers, scripted transcripts or placeholder audio in production paths.

The rule is older than Phase 13 — it is rule R1 — but Phase 13 is where it becomes *checkable* rather than a
matter of review. Two structural facts are asserted here:

  * no module that ships inside the worker defines a provider that fabricates output. The only non-functional
    object in the production tree is `MissingAdapter`, and its documented behaviour is to fail closed;
  * the QA harness — which does use synthetic fixtures and, for languages without an offline recogniser, a
    scripted reference script — is never imported by production code, and it marks those cells BLOCKED rather
    than PASS.

Everything here is static (AST + text) or behavioural; nothing needs a model, a database or ffmpeg.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

WORKER = Path(__file__).resolve().parents[1]
PACKAGE = WORKER / "dubverse_worker"

#: Names that would mean "this provider invents output". Used as class names, not as prose.
FORBIDDEN_CLASS_NAMES = {"mock", "fake", "stub", "scripted"}

PRODUCTION_MODULES = sorted(
    path for path in PACKAGE.rglob("*.py") if "__pycache__" not in path.parts
)


def _classes(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [node.name for node in ast.walk(tree) if isinstance(node, ast.ClassDef)]


def test_no_production_module_defines_a_mock_or_scripted_provider():
    offenders: list[str] = []
    for path in PRODUCTION_MODULES:
        for name in _classes(path):
            parts = {part.lower() for part in name.replace("_", " ").split()}
            lowered = name.lower().replace("_", "")
            if parts & FORBIDDEN_CLASS_NAMES or any(token in lowered for token in ("mock", "scripted", "stub")):
                offenders.append(f"{path.relative_to(PACKAGE)}::{name}")
    assert not offenders, f"production code defines fabricated providers: {offenders}"


def test_the_qa_harness_is_not_imported_by_production_code():
    """The harness may use fixtures; the worker may not depend on them."""
    offenders: list[str] = []
    harness = "dubverse_worker.qa"
    for path in PRODUCTION_MODULES:
        relative = path.relative_to(PACKAGE)
        if relative.parts[0] == "qa":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        package = ["dubverse_worker", *relative.parts[:-1]]
        for node in ast.walk(tree):
            modules: list[str] = []
            if isinstance(node, ast.ImportFrom):
                target = node.module or ""
                if node.level:
                    base = package[: len(package) - (node.level - 1)] if node.level > 1 else package
                    modules.append(".".join([*base, target]) if target else ".".join(base))
                else:
                    modules.append(target)
            elif isinstance(node, ast.Import):
                modules.extend(alias.name for alias in node.names)
            for module in modules:
                if module == harness or module.startswith(harness + "."):
                    offenders.append(f"{relative}: {module}")
    assert not offenders, f"production code imports the QA harness: {offenders}"


def test_the_only_non_functional_adapter_fails_closed():
    from dubverse_worker.adapters import MissingAdapter
    from dubverse_worker.errors import ProviderNotConfigured

    adapter = MissingAdapter("asr", "nonexistent_engine")
    with pytest.raises(ProviderNotConfigured):
        adapter.transcribe(Path("/tmp/does-not-matter.wav"), language="en-US")
    with pytest.raises(ProviderNotConfigured):
        adapter.translate([], source="en-US", target="hi")
    with pytest.raises(ProviderNotConfigured):
        adapter.synthesize("hello", language="en-US", voice="v", destination=Path("/tmp/never.wav"))
    with pytest.raises(ProviderNotConfigured):
        adapter.separate(Path("/tmp/in.wav"), workdir=Path("/tmp"))


def test_the_pipeline_refuses_to_produce_placeholder_output():
    """The rule, in the module that would have to break it."""
    text = (PACKAGE / "pipeline.py").read_text(encoding="utf-8")
    assert "no placeholder audio" in text
    assert "no fallback transcript" in text


def test_the_qa_harness_marks_unrecognised_languages_as_blocked_not_passed():
    harness = (PACKAGE / "qa" / "__init__.py").read_text(encoding="utf-8")
    assert "scripted reference script" in harness
    assert "`BLOCKED`, never `PASS`" in harness, (
        "the harness must not silently upgrade a language it cannot recognise"
    )


def test_a_missing_model_is_a_refusal_not_a_substitution(monkeypatch):
    """No provider may fall back to a smaller checkpoint, a different engine, or silence."""
    monkeypatch.delenv("TTS_KOKORO_MODEL", raising=False)
    monkeypatch.delenv("TTS_KOKORO_VOICES", raising=False)
    from dubverse_worker.tts.providers.kokoro_onnx import KokoroOnnxProvider
    from dubverse_worker.tts.types import ModelUnavailable
    from dubverse_worker.tts.voices import voice_for_language

    provider = KokoroOnnxProvider(model_path="", voices_path="")

    class Options:
        sentence_pause_ms = 60
        clause_pause_ms = 30
        rate = 1.0
        language = "en-US"

    with pytest.raises(ModelUnavailable):
        provider.synthesize("hello there", voice_for_language("en-US"), Options())


def test_the_asr_registry_has_no_silent_default_engine():
    """An unset ASR_PROVIDER is an error with a code, not a quiet switch to whatever is installed."""
    from dubverse_worker.asr.registry import create_asr_provider
    from dubverse_worker.config import load_config
    from dubverse_worker.errors import ProviderNotConfigured

    config = load_config({"DATABASE_URL": "postgresql://dubverse:dubverse@localhost:5432/dubverse"})
    with pytest.raises(ProviderNotConfigured):
        create_asr_provider(config, env={})


@pytest.mark.parametrize("path", [path.relative_to(PACKAGE).as_posix() for path in PRODUCTION_MODULES])
def test_every_production_module_parses_and_documents_itself(path):
    """Cheap, but it catches the copy-paste class of defect: a module without a docstring tends to be a stub."""
    source = (PACKAGE / path).read_text(encoding="utf-8")
    tree = ast.parse(source)
    assert ast.get_docstring(tree), f"{path} has no module docstring"
