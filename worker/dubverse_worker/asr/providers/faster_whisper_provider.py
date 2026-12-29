"""Faster-Whisper: the production multilingual engine.

Whisper's weights are MIT-licensed, faster-whisper is MIT, and the CTranslate2 runtime is MIT — the
combination passes the licence gate in `docs/ARCHITECTURE.md` §2.3. It gives what the product needs:
100-language coverage, automatic language identification, word-level timestamps and an internal VAD.

Loading is lazy and strict. In an environment without the model weights (no network, no cache) this
provider raises `AsrEngineUnavailable` with the reason, and the pipeline surfaces that as "ASR not
configured" instead of inventing a transcript (rule R1/R3).
"""

from __future__ import annotations

from pathlib import Path

from ..segmenter import DEFAULT_POLICY
from ..types import AsrError, AsrResult, AsrSegment, AsrWord


class FasterWhisperUnavailable(AsrError):
    code = "ASR_ENGINE_UNAVAILABLE"


class FasterWhisperProvider:
    """Multilingual, offline once the model is cached on disk."""

    name = "faster_whisper"

    def __init__(
        self,
        *,
        model_size: str = "small",
        model_path: str | None = None,
        device: str = "cpu",
        compute_type: str = "int8",
        beam_size: int = 5,
    ) -> None:
        self.model_size = model_size
        self.model_path = model_path
        self.device = device
        self.compute_type = compute_type
        self.beam_size = beam_size
        self._engine = None

    @property
    def model(self) -> str:
        return f"faster-whisper/{self.model_size}"

    def available(self) -> tuple[bool, str]:
        """Whether the engine and weights are usable *here*, with a reason when they are not."""
        try:
            import faster_whisper  # noqa: F401
        except Exception:
            return False, "the faster-whisper package is not installed"
        if self.model_path:
            root = Path(self.model_path)
            missing = [name for name in ("model.bin", "config.json", "tokenizer.json")
                       if not (root / name).is_file() or (root / name).stat().st_size == 0]
            if missing:
                return False, "incomplete local model: " + ", ".join(missing)
            return True, ""
        return True, ""

    def _load(self):
        if self._engine is not None:
            return self._engine
        try:
            from faster_whisper import WhisperModel
        except Exception as error:
            raise FasterWhisperUnavailable(
                "the faster-whisper package is not installed",
                details={"code": "ASR_ENGINE_UNAVAILABLE", "engine": self.name},
            ) from error

        try:
            self._engine = WhisperModel(
                self.model_path or self.model_size,
                device=self.device,
                compute_type=self.compute_type,
                local_files_only=bool(self.model_path),
            )
        except Exception as error:
            # Model download blocked, corrupt cache, unsupported compute type — all fatal here.
            raise FasterWhisperUnavailable(
                f"the faster-whisper model could not be loaded: {error}",
                details={
                    "code": "ASR_MODEL_UNAVAILABLE",
                    "engine": self.name,
                    "model": self.model_path or self.model_size,
                },
            ) from error
        return self._engine

    def transcribe(
        self,
        audio_path: str | Path,
        *,
        language: str | None = None,
        language_hint: str | None = None,
        vad: bool = True,
        word_timestamps: bool = True,
    ) -> AsrResult:
        engine = self._load()
        requested = language or language_hint

        try:
            segments_iter, info = engine.transcribe(
                str(audio_path),
                language=requested,
                beam_size=self.beam_size,
                word_timestamps=word_timestamps,
                vad_filter=vad,
                condition_on_previous_text=False,
            )
            raw_segments = list(segments_iter)
        except Exception as error:
            raise AsrError(
                f"faster-whisper failed to transcribe: {error}",
                details={"code": "ASR_DECODE_FAILED", "engine": self.name},
            ) from error

        segments: list[AsrSegment] = []
        for raw in raw_segments:
            words = tuple(
                AsrWord(
                    text=word.word.strip(),
                    start=float(word.start),
                    end=float(word.end),
                    confidence=float(getattr(word, "probability", 0.0)) or None,
                )
                for word in (raw.words or [])
                if word.word.strip()
            )
            text = raw.text.strip()
            if not text:
                continue
            confident = [word.confidence for word in words if word.confidence]
            confidence = round(sum(confident) / len(confident), 4) if confident else None
            segments.append(
                AsrSegment(
                    index=len(segments),
                    start=float(raw.start),
                    end=float(raw.end),
                    text=text,
                    words=words,
                    confidence=confidence,
                )
            )

        detected = getattr(info, "language", requested or "und")
        return AsrResult(
            provider=self.name,
            model=self.model,
            language=detected,
            language_probability=float(getattr(info, "language_probability", 0.0)) or None,
            segments=tuple(segments),
            duration_seconds=float(getattr(info, "duration", 0.0)),
            metadata={
                "device": self.device,
                "compute_type": self.compute_type,
                "vad_filter": vad,
                "word_timestamps": word_timestamps,
                "policy_max_seconds": DEFAULT_POLICY.max_seconds,
                "all_language_probabilities": dict(getattr(info, "all_language_probs", []) or []),
            },
        )
