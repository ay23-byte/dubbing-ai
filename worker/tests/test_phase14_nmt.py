"""Phase 14.05-14.10: the local OPUS-MT adapter, its refusals, and its provenance pinning.

These tests run with an injected translator and tokenizer, so they exercise the real assembly logic —
pair directory discovery, tokenizer lookup, target prefix, detokenisation, empty-output detection, pair
refusal — without a 100 MB checkpoint. The weights themselves are exercised in
`.github/workflows/phase14-crosslingual.yml`, which converts them and translates with them.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from dubverse_worker.mt import fetch_nmt
from dubverse_worker.mt.capabilities import DEFAULT_REGISTRY, NMT
from dubverse_worker.mt.providers.local_nmt import LocalNmtProvider, detokenise
from dubverse_worker.mt.types import (
    BatchRequest,
    InvalidStructuredOutput,
    MtError,
    TranslationSegment,
)


class FakeResult:
    def __init__(self, tokens: list[str]) -> None:
        self.hypotheses = [tokens]


class FakeTranslator:
    """Returns the source tokens upper-cased, so the pipeline shape is visible in the assertion."""

    def __init__(self, tokens: list[str] | None = None) -> None:
        self.calls: list[dict[str, object]] = []
        self._tokens = tokens or ["</s>", "नमस्ते", "दुनिया"]

    def translate_batch(self, source, **kwargs):
        self.calls.append({"source": source, **kwargs})
        return [FakeResult(list(self._tokens))]


class FakeSpm:
    """Split on spaces both ways; records what it was asked to do."""

    def __init__(self, model_file: str) -> None:
        self.model_file = model_file

    def encode(self, text: str, out_type=str):
        assert out_type is str
        return text.split()

    def decode(self, tokens):
        return " ".join(tokens)


def build_tree(root: Path, pair: str, *, spm: bool = True, model: bool = True) -> Path:
    folder = root / pair / "model"
    folder.mkdir(parents=True, exist_ok=True)
    if model:
        (folder / "model.bin").write_bytes(b"fake-model")
        (folder / "config.json").write_text("{}", encoding="utf-8")
    if spm:
        (folder / "source.spm").write_bytes(b"fake")
        (folder / "target.spm").write_bytes(b"fake")
    return folder


def make_provider(root: Path, translator: FakeTranslator | None = None) -> LocalNmtProvider:
    return LocalNmtProvider(
        model_root=root,
        translator_factory=lambda _path: translator or FakeTranslator(),
        tokenizer_factory=FakeSpm,
    )


def batch(source: str, target: str, texts: list[str]) -> BatchRequest:
    segments = tuple(
        TranslationSegment(
            segment_id=index,
            sequence=index,
            start_ms=index * 2000,
            end_ms=index * 2000 + 1500,
            source_text=text,
            source_language=source,
            speaker_label="SPEAKER_00",
        )
        for index, text in enumerate(texts)
    )
    return BatchRequest(
        segments=segments,
        context_before=(),
        context_after=(),
        source_language=source,
        target_language=target,
        tone="neutral",
        glossary_block="",
        length_notes="",
        max_chars_per_segment=400,
    )


def test_pair_discovery_accepts_both_separators_and_ignores_junk(tmp_path: Path) -> None:
    build_tree(tmp_path, "en-hi")
    build_tree(tmp_path, "hi_en")
    (tmp_path / "notes.txt").write_text("x", encoding="utf-8")
    (tmp_path / "en-hi-broken").mkdir()
    provider = make_provider(tmp_path)
    assert sorted(provider.installed_pairs()) == ["en-hi", "hi-en"]


def test_validate_reports_missing_directions_without_guessing(tmp_path: Path) -> None:
    build_tree(tmp_path, "en-hi")
    availability = make_provider(tmp_path).validate()
    assert availability.available is True
    assert "1/6" in availability.detail
    assert "en->hi" in availability.detail
    assert "hi->en" in availability.detail


def test_validate_is_unavailable_when_no_models_are_installed(tmp_path: Path) -> None:
    tmp_path.mkdir(exist_ok=True)
    availability = make_provider(tmp_path).validate()
    assert availability.available is False
    assert "no language-pair checkpoints" in availability.detail


def test_translation_asks_for_the_end_token_and_never_prefixes(tmp_path: Path) -> None:
    """The decoder start token belongs to the model, not to us.

    The first real run passed `</s>` as a target prefix and every direction came back as forty repetitions of the
    first word, because the decoder believed it was mid-sequence. The recipe is pinned here: ask for the end
    token, refuse repeated trigrams, and take the leading `</s>` off if a hypothesis still carries it.
    """
    build_tree(tmp_path, "en-hi")
    translator = FakeTranslator(["</s>", "नमस्ते", "दुनिया", "!"])
    response = make_provider(tmp_path, translator).translate(batch("en", "hi", ["Hello, world!"]))
    assert response.translations == {0: "नमस्ते दुनिया!"}
    call = translator.calls[0]
    assert call["source"] == [["Hello,", "world!", "</s>"]]
    assert "target_prefix" not in call
    assert call["end_token"] == "</s>"
    assert call["no_repeat_ngram_size"] == 3
    assert call["beam_size"] == 1
    # A bounded decoder: a two-word source must not buy 512 tokens of decoding ("Hello," "world!" is two tokens).
    assert call["max_decoding_length"] == 3 * 2 + 8
    assert response.model == "opus-mt-ct2:en-hi"
    assert response.detected_source_language == "en"
    assert response.usage.input_chars == 13


def test_native_conversion_does_not_receive_duplicate_eos(tmp_path: Path) -> None:
    folder = build_tree(tmp_path, "en-hi")
    (folder / "config.json").write_text('{"add_source_eos": true}', encoding="utf-8")
    translator = FakeTranslator()
    make_provider(tmp_path, translator).translate(batch("en", "hi", ["Hello world"]))
    assert translator.calls[0]["source"] == [["Hello", "world"]]


def test_translation_refuses_an_undeclared_pair_before_touching_the_model(tmp_path: Path) -> None:
    build_tree(tmp_path, "en-hi")
    provider = make_provider(tmp_path)
    with pytest.raises(MtError) as caught:
        # hi -> es has no checkpoint and is never pivoted through English.
        provider.translate(batch("hi", "es", ["नमस्ते"]))
    assert caught.value.details["code"] == "MT_UNSUPPORTED_PAIR"


def test_translation_names_the_missing_directory(tmp_path: Path) -> None:
    tmp_path.mkdir(exist_ok=True)
    provider = make_provider(tmp_path)
    with pytest.raises(MtError) as caught:
        provider.translate(batch("en", "ja", ["Hello"]))
    assert caught.value.details["code"] == "MT_MODEL_MISSING"
    assert caught.value.details["looked_in"].endswith("en-ja")


def test_empty_model_output_is_an_error_not_an_empty_subtitle(tmp_path: Path) -> None:
    build_tree(tmp_path, "en-hi")
    provider = make_provider(tmp_path, FakeTranslator(["</s>"]))
    with pytest.raises(InvalidStructuredOutput) as caught:
        provider.translate(batch("en", "hi", ["Hello"]))
    assert caught.value.details["code"] == "MT_EMPTY_OUTPUT"


def test_missing_tokenizer_is_reported_by_name(tmp_path: Path) -> None:
    build_tree(tmp_path, "en-hi", spm=False)
    provider = make_provider(tmp_path)
    with pytest.raises(MtError) as caught:
        provider.translate(batch("en", "hi", ["Hello"]))
    assert caught.value.details["code"] == "MT_TOKENIZER_MISSING"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Hello , world !", "Hello, world!"),
        ("( 3 ) items", "(3) items"),
        ("पढ़ाई  करें  ।", "पढ़ाई करें ।"),
        ("東京は 日本の 首都です。", "東京は 日本の 首都です。"),
    ],
)
def test_detokenise_only_moves_latin_punctuation(raw: str, expected: str) -> None:
    assert detokenise(raw) == expected


def test_capability_declares_only_the_shipped_directions() -> None:
    assert NMT.pairs == frozenset(
        {("en", "hi"), ("hi", "en"), ("en", "es"), ("es", "en"), ("en", "ja"), ("ja", "en")}
    )
    assert NMT.supports_pair("en", "hi") is True
    assert NMT.supports_pair("hi", "es") is False
    assert NMT.supports_tone("formal") is False
    assert NMT.metered is False
    assert "nmt" in DEFAULT_REGISTRY.names()


def test_provenance_pin_and_check_round_trip(tmp_path: Path) -> None:
    build_tree(tmp_path, "en-hi")
    pinned = fetch_nmt.pin("en-hi", tmp_path, hub_id="Helsinki-NLP/opus-mt-en-hi")
    assert pinned["files"] == 4
    record = json.loads((tmp_path / "en-hi" / "PROVENANCE.json").read_text(encoding="utf-8"))
    assert record["licence"] == "CC-BY-4.0"
    assert "model.bin" in record["digests"] or "model/model.bin" in record["digests"]

    state = fetch_nmt.inspect_pair(tmp_path, "en-hi")
    assert state.usable is True
    assert state.detail == "pinned and verified"

    # A truncated weight file must not pass: this is the failure the pin exists for.
    (tmp_path / "en-hi" / "model" / "model.bin").write_bytes(b"tampered")
    broken = fetch_nmt.inspect_pair(tmp_path, "en-hi")
    assert broken.usable is False
    assert "SHA-256" in broken.detail


def test_unpinned_checkpoint_is_reported_as_unpinned(tmp_path: Path) -> None:
    build_tree(tmp_path, "hi-en")
    state = fetch_nmt.inspect_pair(tmp_path, "hi-en")
    assert state.usable is False
    assert "unpinned" in state.detail


def test_cli_check_fails_until_required_pairs_are_usable(tmp_path: Path) -> None:
    build_tree(tmp_path, "en-hi")
    fetch_nmt.pin("en-hi", tmp_path)
    assert fetch_nmt.main(["--check", "--root", str(tmp_path), "--require", "en-hi"]) == 0
    assert fetch_nmt.main(["--check", "--root", str(tmp_path), "--require", "en-hi,hi-en"]) == 1
    assert fetch_nmt.main(["--list"]) == 0


def test_registry_env_configures_the_local_provider(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from dubverse_worker.config import load_config
    from dubverse_worker.errors import ProviderNotConfigured
    from dubverse_worker.mt.registry import build_provider

    env = {"MT_NMT_MODEL_DIR": str(tmp_path)}
    config = load_config({"MT_PROVIDER": "nmt", "MONTHLY_SPEND_CAP_USD": "0"})
    with pytest.raises(ProviderNotConfigured) as caught:
        build_provider(config, env=env)
    assert "no language-pair checkpoints" in str(caught.value)

    build_tree(tmp_path, "en-hi")
    provider = build_provider(config, env=env)
    assert provider.name == "nmt"
    assert list(provider.installed_pairs()) == ["en-hi"]
    # Local inference costs compute, not money: a zero spend cap must not block it (rule R7).
    assert provider.model_spec.priced is False


def test_legacy_pickle_patch_is_applied_and_idempotent() -> None:
    """Conversion must be able to read a Marian `.bin`; the patch has to be in place and safe to repeat.

    transformers only ever calls `torch.load(..., weights_only=True)`, which refuses the numpy rebuilds inside a
    2019-era Marian pickle and reports it as "set from_tf=True". The checkpoint is pinned and hash-verified, so
    `_trusted_pickle_loading` drops the restricted loader for that call. Without transformers installed there is
    nothing to patch and conversion is impossible anyway, which is what the False return says.
    """
    modeling_utils = pytest.importorskip("transformers.modeling_utils")
    assert fetch_nmt._trusted_pickle_loading() is True
    patched = modeling_utils.load_state_dict
    assert getattr(patched, "_dubverse_permissive", False) is True
    assert fetch_nmt._trusted_pickle_loading() is True
    assert modeling_utils.load_state_dict is patched, "a second call must not wrap the wrapper again"


def test_a_stuck_decoder_is_retried_once_then_refused() -> None:
    """The first real run shipped nonsense that every existing check called clean.

    Forty repetitions of the first word is non-empty, in the right script and the right language, so nothing in the
    pipeline objected. The provider now recognises the shape, retries once with a repetition penalty, and refuses a
    second failure with a code instead of speaking it.
    """
    from dubverse_worker.mt.providers.local_nmt import degenerate

    assert degenerate(["सुप्रभात,"] * 40) is True
    assert degenerate(["नमस्ते", "दुनिया", "!"]) is False

    class StuckTranslator:
        def __init__(self) -> None:
            self.calls: list[dict] = []

        def translate_batch(self, *args, **kwargs):
            self.calls.append(kwargs)
            return [_Hypothesis(["सुप्रभात,"] * 40)]

    class _Hypothesis:
        def __init__(self, tokens: list[str]) -> None:
            self.hypotheses = [tokens]

    import tempfile
    from pathlib import Path as _Path

    with tempfile.TemporaryDirectory() as directory:
        root = _Path(directory)
        build_tree(root, "en-hi")
        translator = StuckTranslator()
        provider = make_provider(root, translator)
        with pytest.raises(InvalidStructuredOutput) as caught:
            provider.translate(batch("en", "hi", ["Good morning."]))
    assert caught.value.details["code"] == "MT_DEGENERATE_OUTPUT"
    assert len(translator.calls) == 2
    assert translator.calls[1]["repetition_penalty"] == 1.2


def test_the_probe_resolves_the_spm_files_where_the_conversion_puts_them(tmp_path: Path) -> None:
    """The first probe run looked for `en-hi/source.spm` and the conversion had written it elsewhere.

    The probe now resolves the pair the way the provider does; this pins the resolution so a conversion layout
    change cannot quietly make the diagnostic useless again.
    """
    from dubverse_worker.mt.providers.local_nmt import SOURCE_SPM, TARGET_SPM

    build_tree(tmp_path, "en-hi")
    provider = make_provider(tmp_path)
    folder = provider.pair_directory("en", "hi")
    assert folder is not None
    model_dir = folder / "model" if (folder / "model").is_dir() else folder
    assert provider._first(folder, SOURCE_SPM) or provider._first(model_dir, SOURCE_SPM) is not None
    assert provider._first(folder, TARGET_SPM) or provider._first(model_dir, TARGET_SPM) is not None

def test_m2m100_language_tags_and_provenance(tmp_path: Path) -> None:
    folder = build_tree(tmp_path, "en-ja", spm=False)
    (folder / "sentencepiece.bpe.model").write_bytes(b"fake-spm")
    translator = FakeTranslator(["__ja__", "こんにちは"])
    response = make_provider(tmp_path, translator).translate(batch("en", "ja", ["Hello"]))
    assert response.translations == {0: "こんにちは"}
    assert response.model == "m2m100-ct2:en-ja"
    assert translator.calls[0]["source"] == [["__en__", "Hello", "</s>"]]
    assert translator.calls[0]["target_prefix"] == [["__ja__"]]
    assert translator.calls[0]["beam_size"] == 4
    fetch_nmt.pin("en-ja", tmp_path, revision=fetch_nmt.M2M100_REVISION)
    record = json.loads((folder.parent / "PROVENANCE.json").read_text())
    assert record["hub_id"] == fetch_nmt.M2M100
    assert record["licence"] == "MIT"
    assert fetch_nmt.inspect_pair(tmp_path, "en-ja").usable
