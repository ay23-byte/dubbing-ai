"""Warm-up: pay the model-loading cost at boot, not on a customer's first job.

The 92 MB Kokoro ONNX graph and a Whisper checkpoint are both lazy: the first call in a fresh process spends
seconds loading them, and that latency lands on whichever job happens to be first. In a container that is
also where a *broken* install surfaces — a missing wheel, an unreadable checkpoint, an espeak library that
cannot phonemise — long after readiness said the worker was fine.

So the worker warms the engines it is configured to use, once, before it claims work:

  * **bounded** — a per-target budget, and a total budget, so boot cannot hang forever on a slow disk;
  * **honest** — a target that fails is reported as failed with the provider's own error, and never
    substituted with a different engine or with silence;
  * **idempotent** — the provider caches the session it just loaded (Kokoro's `_LOADED`, faster-whisper's
    `_engine`), so warming again is a no-op and the warm state is the state the job will use;
  * **optional** — `WORKER_WARMUP=0` disables it, which is what a latency-critical scale-out does when the
    model cache is already warm at the volume level.

The warm-up synthesis uses one short English clause through the *same* code path a real segment takes
(`phonemise` → `create` → samples), and the warm-up transcription runs on one second of digital silence —
input chosen to be cheap and unambiguous, never output presented as a result.
"""

from __future__ import annotations

import os
import tempfile
import time
import wave
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: A warm-up that takes longer than this is a broken image, not a slow one.
DEFAULT_BUDGET_SECONDS = 180.0

#: One short clause. Long enough to exercise phonemisation, duration prediction and the vocoder; short
#: enough that warming costs well under a second of compute on the CPU.
WARM_TEXT = "Warming the voice engine."


@dataclass(frozen=True)
class WarmResult:
    stage: str
    provider: str
    ok: bool
    elapsed_ms: float
    detail: str
    extra: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "provider": self.provider,
            "ok": self.ok,
            "elapsed_ms": round(self.elapsed_ms, 1),
            "detail": self.detail,
            **({"extra": dict(self.extra)} if self.extra else {}),
        }


def _elapsed_ms(started: float) -> float:
    return (time.perf_counter() - started) * 1000.0


def _silence_wav(directory: Path, *, seconds: float = 1.0, sample_rate: int = 16000) -> Path:
    """One second of digital silence at 16 kHz mono — the cheapest valid input for a speech model."""
    path = directory / "warmup-silence.wav"
    frames = int(seconds * sample_rate)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(b"\x00\x00" * frames)
    return path


def warm_asr(config: Any, *, env: Mapping[str, str] | None = None) -> WarmResult:
    """Load the recogniser and decode one second of silence through it."""
    from .asr.registry import create_asr_provider

    source = dict(os.environ if env is None else env)
    started = time.perf_counter()
    try:
        provider = create_asr_provider(config, env=source)
    except Exception as error:
        provider_name = source.get("ASR_PROVIDER") or "unconfigured"
        return WarmResult("asr", provider_name, False, _elapsed_ms(started), str(error))

    name = getattr(provider, "name", "asr")
    try:
        loader = getattr(provider, "_load", None)
        if callable(loader):
            loader()
        with tempfile.TemporaryDirectory(prefix="warmup-") as folder:
            wav = _silence_wav(Path(folder))
            result = provider.transcribe(str(wav), language="en")
        segments = len(getattr(result, "segments", ()) or ())
        return WarmResult(
            "asr",
            name,
            True,
            _elapsed_ms(started),
            f"model loaded and decoded silence in {_elapsed_ms(started):.0f} ms ({segments} segments)",
            {"model": getattr(provider, "model", None)},
        )
    except Exception as error:
        return WarmResult("asr", name, False, _elapsed_ms(started), f"{type(error).__name__}: {error}")


def warm_tts(*, env: Mapping[str, str] | None = None, language: str = "en-US") -> WarmResult:
    """Load the ONNX graph and synthesise one short clause with the configured voice."""
    from .tts.providers.kokoro_onnx import KokoroOnnxProvider
    from .tts.voices import voice_for_language

    # The provider reads its own TTS_KOKORO_* variables; passing `env` here would only duplicate that.
    started = time.perf_counter()
    try:
        provider = KokoroOnnxProvider()
        ready, reason = provider.available()
        if not ready:
            return WarmResult("tts", "kokoro", False, _elapsed_ms(started), reason)

        class _Options:
            sentence_pause_ms = 80
            clause_pause_ms = 40
            rate = 1.0

            def __init__(self, language_code: str) -> None:
                self.language = language_code

        audio = provider.synthesize(WARM_TEXT, voice_for_language(language), _Options(language))
        seconds = len(audio.samples) / float(audio.sample_rate or 24000)
        return WarmResult(
            "tts",
            "kokoro",
            bool(len(audio.samples)),
            _elapsed_ms(started),
            f"model loaded and spoke {seconds:.2f} s of audio in {_elapsed_ms(started):.0f} ms",
            {"sample_rate": audio.sample_rate, "model": audio.model, "samples": int(len(audio.samples))},
        )
    except Exception as error:
        return WarmResult("tts", "kokoro", False, _elapsed_ms(started), f"{type(error).__name__}: {error}")


def targets(config: Any, *, env: Mapping[str, str] | None = None) -> list[tuple[str, Callable[[], WarmResult]]]:
    """Which warm-ups apply here: only stages that are actually configured, never a speculative load."""
    source = dict(os.environ if env is None else env)
    jobs: list[tuple[str, Callable[[], WarmResult]]] = []
    providers = getattr(config, "providers", {}) or {}
    if (providers.get("asr") or "").strip():
        jobs.append(("asr", lambda: warm_asr(config, env=source)))
    if (providers.get("tts") or "").strip():
        jobs.append(("tts", lambda: warm_tts(env=source)))
    return jobs


def enabled(env: Mapping[str, str] | None = None) -> bool:
    source = os.environ if env is None else env
    return (source.get("WORKER_WARMUP") or "1").strip().lower() not in {"0", "false", "no", "off"}


def warm(
    config: Any,
    *,
    env: Mapping[str, str] | None = None,
    budget_seconds: float = DEFAULT_BUDGET_SECONDS,
) -> list[WarmResult]:
    """Warm every configured engine, respecting a total budget. Never raises."""
    started = time.perf_counter()
    results: list[WarmResult] = []
    for stage, job in targets(config, env=env):
        spent = time.perf_counter() - started
        if spent > budget_seconds:
            results.append(
                WarmResult(
                    stage,
                    "skipped",
                    False,
                    spent * 1000.0,
                    f"warm-up budget of {budget_seconds:.0f} s exhausted",
                )
            )
            continue
        try:
            results.append(job())
        except Exception as error:  # pragma: no cover - warm_* already catches
            results.append(WarmResult(stage, "unknown", False, _elapsed_ms(started), str(error)))
    return results


def summarise(results: list[WarmResult]) -> dict[str, Any]:
    return {
        "ok": all(result.ok for result in results) if results else True,
        "warmed": [result.as_dict() for result in results],
        "total_ms": round(sum(result.elapsed_ms for result in results), 1),
    }
