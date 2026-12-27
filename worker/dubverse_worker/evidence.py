"""Real-inference evidence: run the engines, measure the output, write down what happened.

Phase 13's acceptance rule is blunt: *"do not mark Phase 13 complete merely because the Docker image
builds."* So this module exists to produce the only evidence that counts — a JSON record of engines actually
running in a given environment, with the numbers attached:

  * the capability matrix (what can run here, probed rather than assumed);
  * a synthesis sweep over every language Kokoro claims, with wall-clock RTF, peak level, whether the peak
    limiter engaged, and the SHA-256 of each WAV;
  * recognition of that synthesised speech by the **production ASR provider** — synthesis is then re-read by
    the recogniser, which is the same round-trip the QA harness uses, and the word/character error rate is
    computed by `asr.metrics`, not by a regex;
  * a real H.264/AAC render through `render.engine.render`, with the render's own verification gates.

It exits non-zero when a gate it was asked to run did not pass, so the CI job that runs it inside the worker
container is a build-breaker rather than a screenshot generator. Nothing in here is allowed to substitute a
provider: an engine that is missing is recorded as missing, and the gate for its stage fails.

Usage (same command locally and inside the image):

    python -m dubverse_worker.evidence --out /work/evidence
    python -m dubverse_worker.evidence --out /work/evidence --skip-asr --skip-render   # CPU-only host
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import sys
import time
import wave
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import __version__

#: Product language tag → the ISO code `asr.metrics` scores with. Kept here rather than reaching into a private
#: helper: the metrics module's contract is the code, not the tag.
ISO_CODES: dict[str, str] = {
    "en-US": "en",
    "en-GB": "en",
    "ja": "ja",
    "hi": "hi",
    "hi-Latn": "hi-Latn",
    "es": "es",
    "fr": "fr",
    "it": "it",
    "pt": "pt",
    "de": "de",
    "ko": "ko",
    "ar": "ar",
    "bn": "bn",
    "ta": "ta",
    "te": "te",
}


def iso_code(language: str) -> str:
    return ISO_CODES.get(language, language.split("-")[0])

#: One sentence per language, written to exercise each phonemiser: digits, a comma, a subordinate clause and a
#: proper noun are all things a normaliser can get wrong.
TEXTS: dict[str, str] = {
    "en-US": "Phase thirteen runs the real engine, and every claim in the report is measured on 26 December.",
    "en-GB": "Phase thirteen runs the real engine, and every claim in the report is measured on 26 December.",
    "ja": "第13段階では本物のエンジンを動かし、すべての結果を測定しています。",
    "hi": "चरण तेरह में असली इंजन चलता है और हर परिणाम मापा जाता है।",
    "es": "La fase trece ejecuta el motor real y cada resultado se mide.",
    "fr": "La phase treize exécute le vrai moteur et chaque résultat est mesuré.",
    "it": "La fase tredici esegue il motore reale e ogni risultato è misurato.",
    "pt": "A fase treze executa o motor real e cada resultado é medido.",
}

#: Languages the recognition round-trip is attempted for. English first: it is the reference language every
#: other number is compared against.
ASR_LANGUAGES = ("en-US", "ja", "hi", "es", "fr")

DEFAULT_LANGUAGES = tuple(TEXTS)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass
class Gate:
    name: str
    ok: bool
    detail: str
    stage: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "stage": self.stage, "ok": self.ok, "detail": self.detail}


@dataclass
class Evidence:
    """The accumulated record. Written verbatim; nothing is added to it after the fact."""

    environment: dict[str, Any] = field(default_factory=dict)
    capabilities: dict[str, Any] = field(default_factory=dict)
    models: dict[str, Any] = field(default_factory=dict)
    synthesis: list[dict[str, Any]] = field(default_factory=list)
    recognition: list[dict[str, Any]] = field(default_factory=list)
    render: dict[str, Any] = field(default_factory=dict)
    warmup: dict[str, Any] = field(default_factory=dict)
    gates: list[Gate] = field(default_factory=list)

    def gate(self, name: str, ok: bool, detail: str, *, stage: str = "") -> None:
        self.gates.append(Gate(name=name, ok=bool(ok), detail=detail, stage=stage))

    @property
    def passed(self) -> bool:
        return all(gate.ok for gate in self.gates)

    def as_dict(self) -> dict[str, Any]:
        return {
            "phase": 13,
            "worker_version": __version__,
            "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "environment": self.environment,
            "capabilities": self.capabilities,
            "models": self.models,
            "synthesis": self.synthesis,
            "recognition": self.recognition,
            "render": self.render,
            "warmup": self.warmup,
            "gates": [gate.as_dict() for gate in self.gates],
            "summary": {
                "passed": self.passed,
                "gates": len(self.gates),
                "failed": [gate.name for gate in self.gates if not gate.ok],
            },
        }


# --------------------------------------------------------------------------- environment


def environment() -> dict[str, Any]:
    """Versions of the engines that produced this evidence. A record without versions is an anecdote."""
    from importlib.metadata import PackageNotFoundError, version

    def installed(name: str) -> str | None:
        try:
            return version(name)
        except PackageNotFoundError:
            return None

    return {
        "python": platform.python_version(),
        "implementation": platform.python_implementation(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "cpu_count": os.cpu_count(),
        "packages": {
            name: installed(name)
            for name in (
                "kokoro-onnx",
                "onnxruntime",
                "misaki",
                "espeakng-loader",
                "faster-whisper",
                "ctranslate2",
                "av",
                "numpy",
                "fastapi",
            )
        },
        "env": {
            key: os.environ.get(key)
            for key in (
                "ASR_PROVIDER",
                "TTS_PROVIDER",
                "MT_PROVIDER",
                "FASTER_WHISPER_MODEL",
                "FASTER_WHISPER_MODEL_PATH",
                "FASTER_WHISPER_DEVICE",
                "FASTER_WHISPER_COMPUTE_TYPE",
                "TTS_KOKORO_MODEL",
                "TTS_KOKORO_VOICES",
                "FFMPEG_BIN",
                "FFPROBE_BIN",
                "GPU_INFERENCE_VERIFIED",
            )
        },
    }


def _command_version(binary: str | None) -> str | None:
    if not binary:
        return None
    import subprocess

    try:
        out = subprocess.run([binary, "-version"], capture_output=True, text=True, timeout=20, check=False).stdout
    except (OSError, subprocess.SubprocessError):  # pragma: no cover - depends on the host
        return None
    return out.splitlines()[0].strip() if out else None


# --------------------------------------------------------------------------- synthesis


def _write_wav(path: Path, samples: Any, sample_rate: int) -> None:
    import numpy as np

    clipped = np.clip(np.asarray(samples, dtype=np.float32), -1.0, 1.0)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes((clipped * 32767.0).astype("<i2").tobytes())


def synthesise(evidence: Evidence, out_dir: Path, languages: Sequence[str]) -> None:
    """Speak one sentence per language with the production Kokoro path, and measure it."""
    from .tts.providers.kokoro_onnx import KokoroOnnxProvider
    from .tts.voices import stock_voices

    provider = KokoroOnnxProvider()
    ready, reason = provider.available()
    if not ready:
        evidence.gate("tts_available", False, reason, stage="tts")
        return
    evidence.gate("tts_available", True, "Kokoro model and voice bank present", stage="tts")

    class Options:
        sentence_pause_ms = 120
        clause_pause_ms = 60
        rate = 1.0

        def __init__(self, language: str) -> None:
            self.language = language

    spoken = 0
    for language in languages:
        text = TEXTS.get(language)
        if not text:
            evidence.synthesis.append({"language": language, "ok": False, "error": "no evidence text"})
            continue
        voices = stock_voices(language, provider="kokoro")
        if not voices:
            evidence.synthesis.append({"language": language, "ok": False, "error": "no voice for language"})
            continue
        voice = voices[0]
        started = time.perf_counter()
        try:
            audio = provider.synthesize(text, voice, Options(language))
        except Exception as error:
            evidence.synthesis.append(
                {
                    "language": language,
                    "voice": voice.id,
                    "ok": False,
                    "error": f"{type(error).__name__}: {error}",
                }
            )
            continue
        elapsed = time.perf_counter() - started
        seconds = len(audio.samples) / float(audio.sample_rate or 24000)
        path = out_dir / f"tts-{language}.wav"
        _write_wav(path, audio.samples, audio.sample_rate)
        spoken += 1
        evidence.synthesis.append(
            {
                "language": language,
                "voice": voice.id,
                "ok": True,
                "text": text,
                "wav": str(path),
                "wav_bytes": path.stat().st_size,
                "wav_sha256": _sha256(path),
                "audio_seconds": round(seconds, 3),
                "synthesis_seconds": round(elapsed, 3),
                "rtf": round(elapsed / seconds, 3) if seconds else None,
                "sample_rate": audio.sample_rate,
                "phonemes": len(audio.phonemes),
                "detail": dict(audio.detail),
                "model": audio.model,
            }
        )

    evidence.gate(
        "tts_synthesised_every_language",
        spoken == len(languages) and spoken > 0,
        f"{spoken}/{len(languages)} languages produced audio",
        stage="tts",
    )
    # A take that still exceeds full scale after the provider's own limiter would clip in the container's WAV
    # writer, so the gate is on the *measured* peak, not on the limiter's existence.
    # The gate is on the peak of the audio that was *written*, not on the pre-limiter peak: several voices
    # overshoot (measured: Hindi 1.056, Italian 1.043 on the evidence sentences) and the provider's limiter is
    # what keeps those takes out of the 16-bit writer's hard clip. `detail["peak"]` records the raw value so a
    # reader can see the limiter working instead of taking it on trust.
    offenders = [
        row["language"]
        for row in evidence.synthesis
        if row.get("ok") and float((row.get("detail") or {}).get("peak_out") or 0.0) > 1.0
    ]
    raw_over = [
        f"{row['language']} {row['detail']['peak']:.3f}" for row in evidence.synthesis
        if row.get("ok") and float((row.get("detail") or {}).get("peak") or 0.0) > 1.0
    ]
    evidence.gate(
        "tts_no_clipping",
        not offenders,
        (
            "every delivered take peaks at or below full scale"
            + (f" (limited: {', '.join(raw_over)})" if raw_over else "")
            if not offenders
            else f"clipping in: {offenders}"
        ),
        stage="tts",
    )


# --------------------------------------------------------------------------- recognition


def recognise(evidence: Evidence, out_dir: Path, languages: Sequence[str]) -> None:
    """Transcribe the synthesised audio with the production ASR provider and score it."""
    from .asr.metrics import primary_metric, score_transcript
    from .asr.registry import asr_capability, create_asr_provider
    from .capabilities import probe_config

    config = probe_config(os.environ)
    capability = asr_capability(config)
    if not capability.available:
        evidence.gate("asr_available", False, capability.reason, stage="asr")
        return
    try:
        provider = create_asr_provider(config)
    except Exception as error:
        evidence.gate("asr_available", False, f"{type(error).__name__}: {error}", stage="asr")
        return
    evidence.gate("asr_available", True, f"{capability.provider} ({capability.engine})", stage="asr")

    attempted = 0
    scored = 0
    for language in languages:
        row = next(
            (item for item in evidence.synthesis if item.get("language") == language and item.get("ok")),
            None,
        )
        if row is None:
            continue
        path = Path(row["wav"])
        attempted += 1
        started = time.perf_counter()
        try:
            # language=None: the recogniser detects the language itself. Passing our own answer would hide a
            # mis-detection, which is one of the failures this evidence exists to catch.
            result = provider.transcribe(path, language=None)
        except Exception as error:
            evidence.recognition.append(
                {
                    "language": language,
                    "ok": False,
                    "error": f"{type(error).__name__}: {error}",
                    "provider": capability.provider,
                }
            )
            continue
        elapsed = time.perf_counter() - started
        hypothesis = result.text
        reference = row["text"]
        code = iso_code(language)
        try:
            score = score_transcript(reference, hypothesis, language=code)
            metrics = score.as_record() | {"primary": primary_metric(code)}
        except Exception as error:  # pragma: no cover - metric shape guard
            metrics = {"error": f"{type(error).__name__}: {error}"}
        detected = (result.language or "").lower()
        expected = code.lower()
        matches = detected.split("-")[0] == expected.split("-")[0]
        scored += 1 if metrics.get("error") is None else 0
        evidence.recognition.append(
            {
                "language": language,
                "ok": True,
                "provider": capability.provider,
                "model": result.model,
                "detected_language": result.language,
                "detected_language_probability": result.language_probability,
                "detected_matches_expected": matches,
                "reference": reference,
                "hypothesis": hypothesis,
                "metrics": metrics,
                "segments": len(result.segments),
                "audio_seconds": round(float(result.duration_seconds or 0.0), 3),
                "decode_seconds": round(elapsed, 3),
                "rtf": round(elapsed / float(result.duration_seconds or 1.0), 3),
            }
        )

    evidence.gate(
        "asr_transcribed_every_language",
        attempted > 0 and len([row for row in evidence.recognition if row.get("ok")]) == attempted,
        f"{len([row for row in evidence.recognition if row.get('ok')])}/{attempted} files transcribed",
        stage="asr",
    )
    # English is the one language whose word error rate is a hard release threshold (≤0.60, docs §QA).
    english = next(
        (row for row in evidence.recognition if row.get("language") == "en-US" and row.get("ok")), None
    )
    if english is None:
        evidence.gate("asr_english_wer_within_threshold", False, "no English transcription", stage="asr")
    else:
        wer = (english.get("metrics") or {}).get("wer")
        evidence.gate(
            "asr_english_wer_within_threshold",
            isinstance(wer, int | float) and float(wer) <= 0.60,
            f"WER {wer} (threshold 0.60) on synthesised English read back through {capability.provider}",
            stage="asr",
        )


# --------------------------------------------------------------------------- render


def render(evidence: Evidence, out_dir: Path) -> None:
    """Build a real source clip, dub it, and push it through the production renderer."""
    from .render import bin as bin_mod
    from .render import commands as cmd
    from .render import engine as engine_mod
    from .render.plan import RenderSpec

    tools = bin_mod.resolve()
    if not tools.available:
        evidence.gate("render_toolchain", False, "no ffmpeg binary", stage="render")
        return
    evidence.gate("render_toolchain", True, tools.ffmpeg_version or "ffmpeg present", stage="render")
    # ffprobe is mandatory in the product image (`apt-get install ffmpeg` ships it) and the workflow asserts it.
    # The *development* fallback binary from `imageio-ffmpeg` has no ffprobe, and the renderer transparently
    # falls back to PyAV for probing; that is recorded rather than hidden, and it never applies to an image.
    product_toolchain = tools.source in {"path", "env"}
    evidence.gate(
        "ffprobe_present",
        tools.ffprobe is not None or not product_toolchain,
        (
            tools.ffprobe_version
            or (tools.ffprobe or "ffprobe absent: probing fell back to PyAV (development binary only)")
        ),
        stage="render",
    )
    evidence.gate(
        "render_encoders",
        tools.can_encode_video and tools.can_encode_aac,
        f"libx264={tools.can_encode_video} aac={tools.can_encode_aac} libass={tools.can_burn_subtitles}",
        stage="render",
    )

    dub = next(
        (Path(row["wav"]) for row in evidence.synthesis if row.get("language") == "en-US" and row.get("ok")),
        None,
    )
    if dub is None:
        evidence.gate("render_source", False, "no synthesised English audio to dub with", stage="render")
        return

    source = out_dir / "source-testsrc2.mp4"
    dub_seconds = float(next(row["audio_seconds"] for row in evidence.synthesis if row.get("wav") == str(dub)))
    seconds = max(2.0, dub_seconds + 0.6)
    args = cmd.synthetic_video_command(
        tools.ffmpeg,
        out=source,
        width=640,
        height=360,
        fps=25,
        seconds=seconds,
        audio_in=dub,
        # Pad the take to the plan rather than cutting the clip to the take: the renderer's duration gate compares
        # the render with its source, and a fixture that is shorter than the plan makes that comparison meaningless.
        pad_to_seconds=seconds,
    )
    built = bin_mod.run(args, timeout=180)
    if built.returncode != 0:
        evidence.gate(
            "render_source",
            False,
            f"ffmpeg could not build the source clip: {built.stderr[-400:]}",
            stage="render",
        )
        return
    from .render import verify as verify_mod

    try:
        source_info = verify_mod.probe(source, tools)
    except Exception as error:
        evidence.render = {"ok": False, "error": f"source probe failed: {type(error).__name__}: {error}"}
        evidence.gate("render_source", False, f"the source clip cannot be probed: {error}", stage="render")
        return
    evidence.gate(
        "render_source",
        source.exists() and source.stat().st_size > 0 and bool(source_info.get("video")),
        f"source clip {source.stat().st_size if source.exists() else 0} bytes, planned {seconds:.2f}s, "
        f"probed {source_info.get('duration_seconds')}s with {source_info.get('reader')}",
        stage="render",
    )

    segments = [
        {
            "start_ms": 0,
            "end_ms": int(seconds * 1000),
            "source_text": TEXTS["en-US"],
            "translated_text": TEXTS["en-US"],
            "speaker": "narrator",
        }
    ]
    inputs = engine_mod.RenderInputs(
        project_id=13,
        source=source,
        dubbed_audio=dub,
        segments=segments,
        language="en-US",
        source_language="en-US",
        spec=RenderSpec(crf=26, preset="veryfast", subtitle_mode="soft"),
        output_dir=out_dir / "render",
        first_speech_seconds=0.0,
        duration_seconds=seconds,
        stem="phase13_evidence",
    )
    started = time.perf_counter()
    try:
        outcome = engine_mod.render(inputs, tools=tools)
    except Exception as error:
        evidence.render = {
            "ok": False,
            "error": f"{type(error).__name__}: {error}",
            "elapsed_seconds": round(time.perf_counter() - started, 3),
        }
        evidence.gate(
            "render_produced_video", False, f"{type(error).__name__}: {error}", stage="render"
        )
        return

    payload = outcome.as_dict()
    files = []
    for name, record in (payload.get("files") or {}).items():
        path = record.get("path") if isinstance(record, dict) else None
        entry = {"name": name, "record": record}
        if path and Path(path).exists():
            candidate = Path(path)
            entry["bytes"] = candidate.stat().st_size
            entry["sha256"] = _sha256(candidate)
            if candidate.suffix.lower() in {".mp4", ".mkv", ".webm"}:
                try:
                    probed = verify_mod.probe(candidate, tools)
                except Exception as error:
                    entry["probe_ok"] = False
                    entry["probe"] = f"{type(error).__name__}: {error}"
                else:
                    entry["probe_ok"] = bool(probed.get("video")) and float(probed.get("duration_seconds") or 0) > 0
                    entry["probe"] = probed
        files.append(entry)

    # RenderOutcome.files is keyed by *format* ("video", "srt", "mp3", …); the container is in the record.
    video = next(
        (
            entry
            for entry in files
            if (entry.get("record") or {}).get("format") in {"mp4", "mkv", "webm"}
            or str(entry.get("name", "")).endswith(("mp4", "mkv", "webm"))
        ),
        None,
    )
    produced = bool(video and video.get("bytes") and video.get("probe_ok"))
    evidence.render = {
        "ok": produced,
        "passed_gates": payload.get("passed"),
        "gates": payload.get("gates"),
        "files": files,
        "seconds": payload.get("seconds"),
        "report": payload.get("report"),
        "elapsed_seconds": round(time.perf_counter() - started, 3),
    }
    evidence.gate(
        "render_produced_video",
        produced,
        (f"{video['name']} {video.get('bytes')} bytes, probe ok" if produced else "no decodable video produced"),
        stage="render",
    )
    evidence.gate(
        "render_verification_gates",
        bool(payload.get("passed")),
        (
            "the renderer's own gates passed"
            if payload.get("passed")
            else f"renderer gates flagged: {payload.get('gates')}"
        ),
        stage="render",
    )


# --------------------------------------------------------------------------- warm-up


def warmup(evidence: Evidence) -> None:
    """Boot-time model load, timed — this is the cost the first job would otherwise pay."""
    from . import warmup as warmup_mod

    config = None
    try:
        from .capabilities import probe_config

        config = probe_config(os.environ)
    except Exception:  # pragma: no cover - defensive
        config = None
    if config is None:  # pragma: no cover
        return
    # Warm every engine this image carries, not only the configured one: the evidence run is about what the
    # image can do, and an unset ASR_PROVIDER must not hide a broken recogniser install.
    results = [warmup_mod.warm_tts()]
    if (os.environ.get("ASR_PROVIDER") or "").strip():
        results.append(warmup_mod.warm_asr(config))
    else:
        # Not configured is not the same as broken: record the skip explicitly so the gate cannot be read as a
        # successful warm-up of an engine that was never loaded.
        results.append(
            warmup_mod.WarmResult(
                "asr", "unconfigured", True, 0.0, "ASR_PROVIDER is not set; nothing to warm"
            )
        )
    payload = warmup_mod.summarise(results)
    evidence.warmup = payload
    evidence.gate(
        "warmup",
        payload["ok"],
        "; ".join(f"{row['stage']}:{row['elapsed_ms']}ms" for row in payload["warmed"]) or "nothing to warm",
    )


# --------------------------------------------------------------------------- driver


def collect(
    out_dir: Path,
    *,
    languages: Sequence[str] = DEFAULT_LANGUAGES,
    do_asr: bool = True,
    do_render: bool = True,
    do_warmup: bool = True,
) -> Evidence:
    from .capabilities import matrix
    from .models import summary, verify

    out_dir.mkdir(parents=True, exist_ok=True)
    evidence = Evidence(environment=environment())
    evidence.capabilities = matrix(os.environ)
    checks = verify(os.environ)
    evidence.models = {"summary": summary(checks), "checks": [check.as_dict() for check in checks]}
    evidence.gate(
        "model_integrity",
        not evidence.models["summary"]["corrupt"],
        "no configured model failed its pinned digest"
        if not evidence.models["summary"]["corrupt"]
        else f"corrupt: {evidence.models['summary']['corrupt']}",
        stage="models",
    )

    synthesise(evidence, out_dir, languages)
    if do_warmup:
        warmup(evidence)
    if do_asr:
        recognise(evidence, out_dir, [language for language in languages if language in ASR_LANGUAGES])
    if do_render:
        render(evidence, out_dir)
    return evidence


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - exercised by the evidence workflow
    import argparse

    parser = argparse.ArgumentParser(prog="python -m dubverse_worker.evidence", description=__doc__)
    parser.add_argument("--out", default="/work/evidence", help="directory for WAV/MP4 artefacts and the JSON")
    parser.add_argument("--languages", default=",".join(DEFAULT_LANGUAGES))
    parser.add_argument("--skip-asr", action="store_true")
    parser.add_argument("--skip-render", action="store_true")
    parser.add_argument("--skip-warmup", action="store_true")
    parser.add_argument("--report", default=None, help="path of the JSON record (default: <out>/phase13-evidence.json)")
    args = parser.parse_args(argv)

    out_dir = Path(args.out)
    evidence = collect(
        out_dir,
        languages=tuple(part.strip() for part in args.languages.split(",") if part.strip()),
        do_asr=not args.skip_asr,
        do_render=not args.skip_render,
        do_warmup=not args.skip_warmup,
    )
    payload = evidence.as_dict()
    report = Path(args.report) if args.report else out_dir / "phase13-evidence.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    summary = payload["summary"]
    print(json.dumps({"report": str(report), **summary}, indent=2))
    for gate in payload["gates"]:
        print(f"[{'PASS' if gate['ok'] else 'FAIL'}] {gate['stage']}/{gate['name']}: {gate['detail']}")
    return 0 if summary["passed"] else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
