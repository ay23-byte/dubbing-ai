"""Offline neural translation using OPUS-MT and M2M100 checkpoints in CTranslate2.

Spanish uses bilingual Marian models (CC-BY-4.0); Hindi and Japanese use the
commercially permitted M2M100 checkpoint (MIT), with explicit language tags.
Both are provisioned offline, with no request-time downloads or hosted API.
Only the six declared directions and neutral tone are supported. The serving
image requires SentencePiece and CTranslate2, not torch or transformers.
"""

from __future__ import annotations

import json
import os
import re
import time
from itertools import pairwise
from pathlib import Path
from typing import Any

from ..capabilities import NMT, ProviderAvailability, ProviderCapability
from ..prompts import PromptPayload
from ..types import (
    BatchRequest,
    InvalidStructuredOutput,
    MtError,
    ProviderResponse,
    Usage,
)

#: The Marian decoder's end token, and the token a hypothesis may start with.
START_TOKEN = "</s>"


def source_tokens(text: str, tokenizer: Any, *, auto_source_eos: bool) -> list[str]:
    """Match MarianTokenizer: append EOS exactly once unless CTranslate2 does it itself."""
    tokens = list(tokenizer.encode(text, out_type=str))
    if tokens and not auto_source_eos and tokens[-1] != START_TOKEN:
        tokens.append(START_TOKEN)
    return tokens

#: Greedy by default, and the choice is measured rather than stylistic: inside the production image, beam 4 on
#: these checkpoints searched for ways to avoid repeating a trigram and settled on lists of synonyms ("सुप्रभात,
#: सुप्रभात, सुबह, सुप्रभात भोर, …", "Buenos Buenos Buenos buenos días, …"), while greedy decoding returned the
#: sentence. Beam search only pays when the model is good at the task; here it found worse ways to keep going.
DEFAULT_BEAM = 1

#: `src-tgt` or `src_tgt` are both accepted, because conversions differ. The pair name is the only thing that
#: identifies the language direction, so it is parsed strictly and a directory that does not parse is ignored
#: rather than guessed at.
PAIR_DIRECTORY = re.compile(r"^(?P<source>[a-z]{2,3}(?:-[A-Za-z]{2,4})?)[-_](?P<target>[a-z]{2,3}(?:-[A-Za-z]{2,4})?)$")

#: SentencePiece model file names in the layouts we accept: our own conversion writes `source.spm`/`target.spm`;
#: an Argos package carries one shared `sentencepiece.model`.
SOURCE_SPM = ("source.spm", "spm.source.model", "sentencepiece.model", "sentencepiece.bpe.model")
TARGET_SPM = ("target.spm", "spm.target.model", "sentencepiece.model", "sentencepiece.bpe.model")

#: Punctuation that must hug the preceding token in Latin and Devanagari output. Japanese and Chinese use
#: full-width forms that SentencePiece already places correctly, so they are left alone.
LATIN_ATTACH = re.compile(r"\s+([,.;:!?%)\]])")
LATIN_OPEN = re.compile(r"([(\[])\s+")
MULTISPACE = re.compile(r"\s+")


#: A dub line never repeats one token this many times in a row, nor the same trigram this often. A decoding loop
#: does both, and it does it while looking like valid text in the right language — which is why the check exists.
MAX_TOKEN_RUN = 6
MAX_TRIGRAM_REPEATS = 4


def degenerate(tokens: list[str], n: int = 3) -> bool:
    """True when a hypothesis repeats itself the way a stuck decoder does."""
    run = 1
    for previous, current in pairwise(tokens):
        run = run + 1 if current == previous else 1
        if run >= MAX_TOKEN_RUN:
            return True
    seen: dict[tuple[str, ...], int] = {}
    for index in range(len(tokens) - n + 1):
        gram = tuple(tokens[index : index + n])
        seen[gram] = seen.get(gram, 0) + 1
        if seen[gram] >= MAX_TRIGRAM_REPEATS:
            return True
    return False


def detokenise(text: str) -> str:
    """Undo the spacing SentencePiece decoding leaves before closing punctuation."""
    cleaned = LATIN_ATTACH.sub(r"\1", text)
    cleaned = LATIN_OPEN.sub(r"\1", cleaned)
    return MULTISPACE.sub(" ", cleaned).strip()


class LocalNmtProvider:
    """Bilingual and multilingual offline translation executed by CTranslate2."""

    name = "nmt"

    def __init__(
        self,
        *,
        capability: ProviderCapability = NMT,
        model: str | None = None,
        model_root: str | os.PathLike[str] | None = None,
        device: str = "cpu",
        compute_type: str = "int8",
        beam_size: int = 1,
        max_decoding_length: int = 512,
        no_repeat_ngram_size: int = 3,
        translator_factory: Any | None = None,
        tokenizer_factory: Any | None = None,
    ) -> None:
        self.capability = capability
        self.model_spec = capability.model(model)
        self.model_name = self.model_spec.name
        self.model_root = Path(model_root or os.environ.get("MT_NMT_MODEL_DIR") or "/models/mt")
        self.device = device
        self.compute_type = compute_type
        self.beam_size = beam_size
        self.max_decoding_length = max_decoding_length
        self.no_repeat_ngram_size = no_repeat_ngram_size
        #: Injected in tests, and usable by an operator who wants a different CTranslate2 entry point.
        self._translator_factory = translator_factory
        self._tokenizer_factory = tokenizer_factory
        self._models: dict[tuple[str, str], tuple[Any, Any, Any, bool, bool]] = {}

    # ------------------------------------------------------------------ discovery
    def pair_directory(self, source: str, target: str) -> Path | None:
        """The directory holding this direction's checkpoint, if it is installed."""
        for candidate in (f"{source}-{target}", f"{source}_{target}"):
            folder = self.model_root / candidate
            if folder.is_dir():
                return folder
        return None

    def installed_pairs(self) -> dict[str, Path]:
        """Every pair directory that carries a CTranslate2 model, keyed `src-tgt`."""
        found: dict[str, Path] = {}
        if not self.model_root.is_dir():
            return found
        for folder in sorted(self.model_root.iterdir()):
            match = PAIR_DIRECTORY.match(folder.name)
            if not match or not folder.is_dir():
                continue
            if not (folder / "model").is_dir() and not (folder / "model.bin").exists():
                continue
            found[f"{match.group('source')}-{match.group('target')}"] = folder
        return found

    def validate(self) -> ProviderAvailability:
        pairs = self.installed_pairs()
        missing: list[str] = []
        try:
            import ctranslate2  # noqa: F401
        except Exception:
            missing.append("the ctranslate2 package is not installed")
        try:
            import sentencepiece  # noqa: F401
        except Exception:
            missing.append("the sentencepiece package is not installed")
        if not self.model_root.is_dir():
            missing.append(f"no model directory at {self.model_root}")
        elif not pairs:
            missing.append(f"no language-pair checkpoints under {self.model_root}")
        covered = sorted(
            f"{source}->{target}" for source, target in sorted(self.capability.pairs or frozenset())
            if f"{source}-{target}" in pairs
        )
        lacking = sorted(
            f"{source}->{target}" for source, target in sorted(self.capability.pairs or frozenset())
            if f"{source}-{target}" not in pairs
        )
        detail = (
            f"{len(covered)}/{len(self.capability.pairs or ())} declared directions installed at {self.model_root}"
            + (f"; installed: {', '.join(covered)}" if covered else "")
            + (f"; missing: {', '.join(lacking)}" if lacking else "")
        )
        if missing:
            detail = "; ".join(missing) + f" ({detail})"
        return ProviderAvailability(
            name=self.name,
            configured=True,
            available=not missing and bool(pairs),
            detail=detail,
            model=self.model_name,
        )

    # ------------------------------------------------------------------ loading
    def _load(self, source: str, target: str) -> tuple[Any, Any, Any, bool, bool]:
        key = (source, target)
        if key in self._models:
            return self._models[key]
        folder = self.pair_directory(source, target)
        if folder is None:
            raise MtError(
                f"no {source} -> {target} checkpoint is installed under {self.model_root}",
                details={
                    "code": "MT_MODEL_MISSING",
                    "provider": self.name,
                    "source": source,
                    "target": target,
                    "looked_in": str(self.model_root / f"{source}-{target}"),
                    "installed": sorted(self.installed_pairs()),
                },
            )
        model_dir = folder / "model" if (folder / "model").is_dir() else folder
        try:
            if self._translator_factory is not None:
                translator = self._translator_factory(str(model_dir))
            else:
                import ctranslate2

                translator = ctranslate2.Translator(
                    str(model_dir), device=self.device, compute_type=self.compute_type
                )
            source_spm_path = self._first(folder, SOURCE_SPM) or self._first(model_dir, SOURCE_SPM)
            target_spm_path = self._first(folder, TARGET_SPM) or self._first(model_dir, TARGET_SPM)
            if source_spm_path is None or target_spm_path is None:
                raise MtError(
                    f"the {source} -> {target} checkpoint has no SentencePiece model",
                    details={"code": "MT_TOKENIZER_MISSING", "provider": self.name, "directory": str(folder)},
                )
            if self._tokenizer_factory is not None:
                source_spm = self._tokenizer_factory(str(source_spm_path))
                target_spm = self._tokenizer_factory(str(target_spm_path))
            else:
                import sentencepiece

                source_spm = sentencepiece.SentencePieceProcessor(model_file=str(source_spm_path))
                target_spm = sentencepiece.SentencePieceProcessor(model_file=str(target_spm_path))
        except MtError:
            raise
        except Exception as error:
            raise MtError(
                f"the {source} -> {target} checkpoint could not be loaded: {error}",
                details={"code": "MT_MODEL_UNLOADABLE", "provider": self.name, "directory": str(folder)},
            ) from error
        # TransformersConverter does not insert special source tokens at inference time.
        # A native Marian conversion can opt in to automatic EOS, so honor the actual
        # model config rather than sending either no EOS or two of them.
        config_file = model_dir / "config.json"
        config = json.loads(config_file.read_text(encoding="utf-8")) if config_file.is_file() else {}
        multilingual = source_spm_path.name == "sentencepiece.bpe.model"
        loaded = (translator, source_spm, target_spm, config.get("add_source_eos") is True, multilingual)
        self._models[key] = loaded
        return loaded

    @staticmethod
    def _first(folder: Path, names: tuple[str, ...]) -> Path | None:
        for name in names:
            candidate = folder / name
            if candidate.is_file():
                return candidate
        return None

    # ------------------------------------------------------------------ translation
    def _translate_one(
        self, text: str, loaded: tuple[Any, Any, Any, bool, bool], source: str, target: str
    ) -> str:
        translator, source_spm, target_spm, auto_source_eos, multilingual = loaded
        tokens = source_tokens(text, source_spm, auto_source_eos=auto_source_eos)
        if not tokens:
            return ""
        # No `target_prefix`. A CTranslate2 Marian model already starts the decoder with its own `</s>`, and
        # passing it again makes the decoder believe it is mid-sequence: the first real run proved it, producing
        # ~40 repetitions of the first word of every line ("सुप्रभात, सुप्रभात, …", "Buenos Buenos Buenos …")
        # until max_decoding_length stopped it, with every line scoring chrF ≈ 0.07 against its reference.
        # `end_token` is passed explicitly so a run cannot end only because it ran out of budget, and
        # `no_repeat_ngram_size` refuses the repetition that made the defect invisible to the pipeline's own
        # checks (the text was non-empty, in the right script, and wrong).
        # A decoder that never emits its end token will happily produce 512 tokens from the words "Good morning,".
        # The cap is proportional to the source: a translation of n tokens is very rarely longer than 3n + 8, and
        # the run that produced a list of eighteen greetings from a two-word segment proved the model needs to be
        # told when to stop *and* that the recogniser will hand it two-word segments.
        source_length = len(tokens) - int(tokens[-1] == START_TOKEN)
        limit = min(self.max_decoding_length, max(8, 3 * source_length + 8))
        kwargs: dict[str, Any] = {}
        target_tag = f"__{target}__"
        if multilingual:
            tokens.insert(0, f"__{source}__")
            kwargs["target_prefix"] = [[target_tag]]
        beam = max(4, self.beam_size) if multilingual else self.beam_size

        def decode_hypothesis(result: Any) -> list[str]:
            hypotheses = getattr(result, "hypotheses", None) or [result]
            output = list(hypotheses[0])
            if output and output[0] == START_TOKEN:
                output = output[1:]
            if multilingual and output and output[0] == target_tag:
                output = output[1:]
            return output

        results = translator.translate_batch(
            [tokens],
            beam_size=beam,
            max_decoding_length=limit,
            end_token=START_TOKEN,
            no_repeat_ngram_size=self.no_repeat_ngram_size,
            **kwargs,
        )
        output_tokens = decode_hypothesis(results[0])
        if not output_tokens:
            return ""
        if degenerate(output_tokens):
            # One retry with a repetition penalty: a stuck beam is usually escapable, and a second failure is a
            # refusal rather than a line of nonsense spoken in a customer's language.
            retried = translator.translate_batch(
                [tokens],
                beam_size=beam,
                max_decoding_length=limit,
                end_token=START_TOKEN,
                no_repeat_ngram_size=self.no_repeat_ngram_size,
                repetition_penalty=1.2,
                **kwargs,
            )
            output_tokens = decode_hypothesis(retried[0])
            if not output_tokens or degenerate(output_tokens):
                raise InvalidStructuredOutput(
                    "the model produced a repeating hypothesis for this segment",
                    details={"code": "MT_DEGENERATE_OUTPUT", "provider": self.name, "tokens": len(output_tokens)},
                )
        return detokenise(target_spm.decode(output_tokens))

    def duration_candidates(self, text: str, original: str, source: str, target: str) -> list[str]:
        """Generate complete alternate hypotheses with short-output search, never a hard word cutoff."""
        from ..duration import compact_target, concise_source

        translator, src_spm, tgt_spm, auto_eos, multilingual = self._load(source, target)
        if not multilingual:
            return []
        tag = f"__{target}__"
        alternatives = [compact_target(original, target, source_text=text)]
        for variant in dict.fromkeys((concise_source(text, source), text)):
            tokens = source_tokens(variant, src_spm, auto_source_eos=auto_eos)
            tokens.insert(0, f"__{source}__")
            # A full decoder limit, not a duration-derived cap: a short candidate must
            # reach EOS naturally, not lose the last clause because a cap was reached.
            for penalty in (0.0, 0.8):
                result = translator.translate_batch(
                    [tokens], target_prefix=[[tag]], beam_size=8, num_hypotheses=8,
                    length_penalty=penalty, max_decoding_length=self.max_decoding_length,
                    end_token=START_TOKEN, no_repeat_ngram_size=self.no_repeat_ngram_size,
                )[0]
                for hypothesis in result.hypotheses:
                    output = list(hypothesis)
                    if output and output[0] == START_TOKEN:
                        output.pop(0)
                    if output and output[0] == tag:
                        output.pop(0)
                    if output and len(output) < self.max_decoding_length - 1 and not degenerate(output):
                        candidate = detokenise(tgt_spm.decode(output))
                        alternatives.extend((candidate, compact_target(candidate, target, source_text=text)))
        return list(dict.fromkeys(candidate for candidate in alternatives if candidate and candidate != original))

    def reverse_for_duration(self, text: str, source: str, target: str) -> str:
        return self._translate_one(text, self._load(target, source), target, source)

    def translate(self, batch: BatchRequest, *, prompt: PromptPayload | None = None) -> ProviderResponse:
        source = batch.source_language
        target = batch.target_language
        if (source, target) not in (self.capability.pairs or frozenset()):
            raise MtError(
                f"{self.name} has no checkpoint for {source} -> {target}; declared directions: "
                + ", ".join(f"{a}->{b}" for a, b in sorted(self.capability.pairs or ())),
                details={
                    "code": "MT_UNSUPPORTED_PAIR",
                    "provider": self.name,
                    "source": source,
                    "target": target,
                },
            )
        loaded = self._load(source, target)
        started = time.perf_counter()
        mapped: dict[int, str] = {}
        for segment in batch.segments:
            text = self._translate_one(segment.source_text.strip(), loaded, source, target)
            if not text:
                raise InvalidStructuredOutput(
                    f"the {source} -> {target} model produced no text for segment {segment.segment_id}",
                    details={
                        "code": "MT_EMPTY_OUTPUT",
                        "provider": self.name,
                        "id": segment.segment_id,
                    },
                )
            mapped[segment.segment_id] = text
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return ProviderResponse(
            translations=mapped,
            usage=Usage(
                requests=1,
                input_chars=sum(len(segment.source_text) for segment in batch.segments),
                output_chars=sum(len(value) for value in mapped.values()),
                latency_ms=round(elapsed_ms, 1),
            ),
            model=f"{'m2m100-ct2' if loaded[4] else 'opus-mt-ct2'}:{source}-{target}",
            detected_source_language=source,
        )
