"""PocketSphinx: an offline, permissively licensed recogniser that runs without a model download.

Why it matters here: it is the only real ASR engine that can be *executed* in this build environment
(no network access to model weights). It proves the ingestion → VAD → chunk → decode → segment →
timestamp pipeline with a genuine acoustic model and a genuine language model. It is not the production
quality target — Whisper-class models are — and the measured WER in `docs/phase03/` says so plainly.

Model: the `pocketsphinx` PyPI wheel (BSD-2-Clause) ships `en-us` acoustic model, `en-us.lm.bin` and
`cmudict-en-us.dict`. Only English is available, so asking for another language raises rather than
silently transcribing English over Hindi audio.
"""

from __future__ import annotations

import re
from pathlib import Path

from ..segmenter import DEFAULT_POLICY, segment_words
from ..types import AsrError, AsrResult, AsrWord

#: PocketSphinx's acoustic model frame rate for the en-us model: 100 frames per second.
FRAME_RATE_HZ = 100.0
#: Tokens the decoder emits that are not words.
NON_WORDS = {"<s>", "</s>", "<sil>", "[NOISE]", "[SPEECH]", "<unk>"}
#: Alternative pronunciations arrive as `word(2)`; keep the word, drop the index.
ALT_PRONUNCIATION = re.compile(r"\(\d+\)$")


class PocketsphinxUnavailable(AsrError):
    code = "ASR_ENGINE_UNAVAILABLE"


def model_paths(model_dir: str | None = None) -> dict[str, Path]:
    """Locate the bundled en-us model, or a caller-provided model directory."""
    if model_dir:
        root = Path(model_dir)
        candidates = {
            "hmm": root / "en-us",
            "lm": root / "en-us.lm.bin",
            "dict": root / "cmudict-en-us.dict",
        }
    else:
        try:
            import pocketsphinx
        except Exception as error:  # pragma: no cover - import guard
            raise PocketsphinxUnavailable("the pocketsphinx package is not installed") from error
        root = Path(pocketsphinx.get_model_path()) / "en-us"
        candidates = {
            "hmm": root / "en-us",
            "lm": root / "en-us.lm.bin",
            "dict": root / "cmudict-en-us.dict",
        }

    missing = [str(path) for path in candidates.values() if not path.exists()]
    if missing:
        raise PocketsphinxUnavailable(
            "the PocketSphinx English model files are missing",
            details={"code": "ASR_MODEL_MISSING", "missing": missing},
        )
    return candidates


class PocketsphinxProvider:
    """English-only, offline recogniser with word-level timings from the Viterbi alignment."""

    name = "pocketsphinx"
    model_name = "en-us"
    supported_languages = ("en",)

    def __init__(self, *, model_dir: str | None = None, beam: float | None = None) -> None:
        self._paths = model_paths(model_dir)
        self._beam = beam

    @property
    def model(self) -> str:
        return f"pocketsphinx/{self.model_name}"

    def supports_language(self, language: str | None) -> bool:
        return language is None or language.split("-")[0].lower() in self.supported_languages

    def transcribe(
        self,
        audio_path: str | Path,
        *,
        language: str | None = None,
        language_hint: str | None = None,
    ) -> AsrResult:
        from .audio_io import duration_seconds, read_pcm16

        requested = language or language_hint
        if not self.supports_language(requested):
            raise AsrError(
                f"the pocketsphinx engine only has an English acoustic model; {requested} needs a "
                "multilingual engine (faster-whisper or a hosted Whisper API)",
                details={"code": "ASR_LANGUAGE_UNSUPPORTED", "requested": requested, "engine": self.name},
            )

        try:
            from pocketsphinx import Config, Decoder
        except Exception as error:  # pragma: no cover - import guard
            raise PocketsphinxUnavailable("the pocketsphinx package is not installed") from error

        config = Config()
        config.set_string("-hmm", str(self._paths["hmm"]))
        config.set_string("-lm", str(self._paths["lm"]))
        config.set_string("-dict", str(self._paths["dict"]))
        config.set_string("-samprate", "16000")
        if self._beam is not None:
            config.set_float("-beam", float(self._beam))

        decoder = Decoder(config)
        pcm, sample_rate = read_pcm16(audio_path)
        if sample_rate != 16000:
            raise AsrError(
                "pocketsphinx needs 16 kHz audio; the extractor must resample first",
                details={"code": "ASR_SAMPLE_RATE", "sample_rate": sample_rate},
            )

        decoder.start_utt()
        step = 4096  # samples per feed: plenty for the decoder, small enough to cap memory
        for offset in range(0, len(pcm), step * 2):
            decoder.process_raw(pcm[offset : offset + step * 2], False, False)
        decoder.end_utt()

        hypothesis = decoder.hyp()
        text = hypothesis.hypstr.strip() if hypothesis and hypothesis.hypstr else ""

        words: list[AsrWord] = []
        for segment in decoder.seg():
            token = ALT_PRONUNCIATION.sub("", segment.word)
            if token in NON_WORDS or not token:
                continue
            start = segment.start_frame / FRAME_RATE_HZ
            end = segment.end_frame / FRAME_RATE_HZ
            if end <= start:
                end = start + 1.0 / FRAME_RATE_HZ
            confidence = float(segment.prob) if segment.prob is not None and segment.prob > 0 else None
            words.append(AsrWord(text=token, start=start, end=end, confidence=confidence))

        duration = duration_seconds(audio_path)
        segments = segment_words(words, language="en", policy=DEFAULT_POLICY)

        return AsrResult(
            provider=self.name,
            model=self.model,
            language="en",
            language_probability=None,
            segments=tuple(segments),
            duration_seconds=duration,
            chunked=False,
            metadata={
                "hypothesis": text,
                "hypothesis_probability": float(hypothesis.prob) if hypothesis else None,
                "acoustic_model": "en-us",
                "language_model": "en-us.lm.bin",
                "frame_rate_hz": FRAME_RATE_HZ,
                "words": len(words),
            },
        )
