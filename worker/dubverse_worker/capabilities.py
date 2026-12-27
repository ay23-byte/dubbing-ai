"""The engine capability matrix: what this worker can actually do, and what is missing.

Phase 12 could say "ASR is configured". That is a statement about an environment variable, not about
inference. This module answers the question an operator and a customer both need answered, for **every**
engine in the pipeline:

    transcription? synthesis? translation? rendering? on which accelerator?

and it answers it by *probing*, never by reading configuration alone:

  * the ASR entry point is imported and the provider's own `available()` is called;
  * the synthesis registry's availability report is consulted, and every model file is hashed against
    `model_manifest.json`;
  * ffmpeg/ffprobe are resolved and asked for their encoders, filters and versions;
  * espeak-ng is imported and its library and data directories are checked;
  * CTranslate2 and onnxruntime are asked which execution providers exist.

Two rules keep it honest:

  * **A capability that is absent is reported as absent, with the reason.** Nothing here substitutes a
    provider, invents a language, or marks a stage green because a variable is set.
  * **GPU inference is reported as *unverified* unless a CUDA device is actually visible.** The GPU image
    builds (the evidence workflow builds it), but building is not inference — and this repository has no
    GPU, so the matrix says `unverified` and names what was checked.

`python -m dubverse_worker.capabilities --json` is the machine-readable form; `/ready` consumes the same
probes, so the report and the health endpoint cannot disagree.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

#: When these facts were last checked against the installed runtimes on the audit host.
VERIFIED_ON = "2026-12-26"

STAGES = ("asr", "mt", "tts", "render")


@dataclass(frozen=True)
class EngineReport:
    """One engine, one environment, one verdict."""

    stage: str
    provider: str
    available: bool
    detail: str
    missing: tuple[str, ...] = ()
    extra: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "provider": self.provider,
            "available": self.available,
            "detail": self.detail,
            "missing": list(self.missing),
            **({"extra": dict(self.extra)} if self.extra else {}),
        }


def _env(env: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if env is None else env


# --------------------------------------------------------------------------- system binaries


def ffmpeg_report(env: Mapping[str, str] | None = None) -> EngineReport:
    """ffmpeg + ffprobe, resolved and interrogated — not assumed to be on PATH."""
    try:
        from .render.bin import resolve
    except Exception as error:  # pragma: no cover - import guard
        return EngineReport("render", "ffmpeg", False, f"cannot import the toolchain module: {error}")

    # No `reset_cache()` here: the toolchain probe shells out to `ffmpeg -encoders`/`-filters`, and `/ready` is
    # polled every 30 s by every orchestrator. The lru cache in render/bin.py is the point.
    try:
        toolchain = resolve()
    except Exception as error:  # pragma: no cover - defensive: resolve() is designed not to raise
        return EngineReport("render", "ffmpeg", False, f"ffmpeg probe failed: {error}")

    missing = toolchain.missing_capabilities(burn_in=True)
    # ffprobe is not strictly required to *render*: `render.verify.probe` falls back to PyAV. It is required in the
    # product image (Debian's ffmpeg package ships it) and the evidence workflow asserts it there, so its absence is
    # reported — but reported as a note, not as "this deployment cannot render" when the PyAV fallback exists.
    notes: list[str] = []
    if toolchain.ffprobe is None:
        try:
            import av  # noqa: F401

            notes.append("ffprobe is absent; container probing falls back to PyAV (development binary only)")
        except ImportError:
            missing.append("ffprobe binary (and no PyAV fallback)")
    extra = {
        "source": toolchain.source,
        "ffmpeg": toolchain.ffmpeg,
        "ffprobe": toolchain.ffprobe,
        "ffmpeg_version": toolchain.ffmpeg_version,
        "ffprobe_version": toolchain.ffprobe_version,
        "encoders": list(toolchain.encoders),
        "filters": list(toolchain.filters),
        "can_encode_video": toolchain.can_encode_video,
        "can_encode_aac": toolchain.can_encode_aac,
        "can_burn_subtitles": toolchain.can_burn_subtitles,
        "notes": [*toolchain.notes, *notes],
    }
    if not toolchain.available:
        return EngineReport("render", "ffmpeg", False, "no ffmpeg binary", tuple(["ffmpeg binary"]), extra)
    detail = f"{toolchain.ffmpeg_version or 'ffmpeg'} via {toolchain.source}"
    if notes:
        detail += f" — {notes[0]}"
    if missing:
        detail += " — cannot render: " + ", ".join(missing)
    return EngineReport("render", "ffmpeg", not missing, detail, tuple(missing), extra)


def espeak_report(env: Mapping[str, str] | None = None) -> EngineReport:
    """espeak-ng is a *phonemiser*, and Kokoro needs it for six of its eight languages."""
    try:
        import espeakng_loader
    except ImportError:
        return EngineReport(
            "tts",
            "espeak-ng",
            False,
            "espeakng-loader is not installed; English/Hindi/Spanish/French/Italian/Portuguese synthesis "
            "cannot phonemise",
            ("espeakng-loader",),
        )
    try:
        library = str(espeakng_loader.get_library_path())
        data = str(espeakng_loader.get_data_path())
    except Exception as error:  # pragma: no cover - depends on the wheel
        return EngineReport("tts", "espeak-ng", False, f"espeak-ng loader failed: {error}")
    missing = tuple(
        name for name, path in (("libespeak-ng", library), ("espeak-ng-data", data)) if not os.path.exists(path)
    )
    return EngineReport(
        "tts",
        "espeak-ng",
        not missing,
        "library and data present" if not missing else "espeak-ng files missing",
        missing,
        {"library": library, "data": data, "licence": "GPL-3.0-or-later"},
    )


def accelerator_report(env: Mapping[str, str] | None = None) -> EngineReport:
    """Where inference will run, and whether a GPU has ever been *exercised* here.

    `available` means "a CUDA device is visible to CTranslate2". `extra["inference_verified"]` is True only
    when the container evidence job ran a transcription on that device; on CPU-only hardware it is False and
    this report says so rather than implying the GPU path works because the image built.
    """
    source = _env(env)
    extra: dict[str, Any] = {
        "cuda_devices": 0,
        "ctranslate2": None,
        "onnxruntime_providers": [],
        "inference_verified": False,
    }
    try:
        import ctranslate2

        extra["ctranslate2"] = getattr(ctranslate2, "__version__", "unknown")
        extra["cuda_devices"] = int(ctranslate2.get_cuda_device_count())
    except Exception as error:  # pragma: no cover - depends on the installed wheel
        extra["ctranslate2_error"] = str(error)
    try:
        import onnxruntime

        extra["onnxruntime_providers"] = list(onnxruntime.get_available_providers())
    except Exception as error:  # pragma: no cover
        extra["onnxruntime_error"] = str(error)

    requested = (source.get("FASTER_WHISPER_DEVICE") or "cpu").strip().lower()
    extra["requested_device"] = requested
    verified = source.get("GPU_INFERENCE_VERIFIED", "").strip().lower() in {"1", "true", "yes"}
    extra["inference_verified"] = bool(verified and extra["cuda_devices"] > 0)

    if extra["cuda_devices"] > 0:
        detail = f"{extra['cuda_devices']} CUDA device(s) visible to CTranslate2"
        only_cpu = [p for p in extra["onnxruntime_providers"] if "CUDA" not in p and "TensorRT" not in p]
        if len(only_cpu) == len(extra["onnxruntime_providers"]) and extra["onnxruntime_providers"]:
            detail += "; onnxruntime exposes no GPU provider, so Kokoro runs on CPU"
        return EngineReport("accelerator", "cuda", True, detail, (), extra)
    return EngineReport(
        "accelerator",
        "cpu",
        True,
        "CPU only: no CUDA device visible, so GPU inference is UNVERIFIED (the GPU image builds; it has "
        "never been run here)",
        (),
        extra,
    )


# --------------------------------------------------------------------------- model weights


def model_report(env: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    """Every manifest entry that is configured here, with its digest verdict."""
    try:
        from .models import check_entry, load_manifest
    except Exception as error:  # pragma: no cover
        return [{"id": "manifest", "status": "unknown", "detail": str(error)}]
    rows = []
    for entry in load_manifest().models:
        rows.append(check_entry(entry, _env(env)).as_dict())
    return rows


# --------------------------------------------------------------------------- pipeline stages


def config_probe(env: Mapping[str, str] | None = None) -> tuple[Any, str | None]:
    """Return the worker configuration **and** why it is empty, when it is empty.

    Reporting "ASR_PROVIDER is not set" for a box whose configuration was rejected outright is a small lie with a
    large consequence: Phase 13's container job did exactly that (`MONTHLY_SPEND_CAP_USD=0` fails rule R7 for a
    named provider), and the capability matrix blamed the operator's provider setting instead of the actual fault.
    """
    from .config import WorkerConfig, load_config

    try:
        return load_config(dict(_env(env))), None
    except Exception as error:
        return (
            WorkerConfig(
                database_url="",
                providers={},
                provider_keys={},
                spend_cap_usd=0.0,
                worker_id="capability-probe",
                port=0,
                host="127.0.0.1",
                log_level="warning",
                lease_seconds=60,
                max_attempts=3,
                poll_interval_seconds=2.0,
                work_dir="/tmp",
                ffmpeg_bin="",
                ffprobe_bin="",
                run_loop=False,
            ),
            f"{type(error).__name__}: {error}",
        )


def probe_config(env: Mapping[str, str] | None):
    config, _ = config_probe(env)
    return config


def asr_reports(env: Mapping[str, str] | None = None) -> list[EngineReport]:
    from .asr.registry import KNOWN_PROVIDERS, asr_capability

    config, config_error = config_probe(env)
    capability = asr_capability(config, env=dict(_env(env)))
    selected = (config.providers.get("asr") or "").strip()
    reason = capability.reason
    if config_error and not capability.available:
        reason = f"the worker configuration was rejected, so no provider is selected: {config_error}"
    reports = [
        EngineReport(
            "asr",
            capability.provider,
            capability.available,
            reason if not capability.available else f"{capability.languages}",
            () if capability.available else (capability.provider,),
            {"configured": capability.configured, "engine": capability.engine, "selected": selected},
        )
    ]
    for name in KNOWN_PROVIDERS:
        if name == capability.provider:
            continue
        reports.append(
            EngineReport("asr", name, False, "not selected", (), {"selected": selected})
        )
    return reports


def tts_reports(env: Mapping[str, str] | None = None) -> list[EngineReport]:
    from .tts.capabilities import availability

    reports = []
    for name, entry in availability(dict(_env(env))).items():
        reports.append(
            EngineReport(
                "tts",
                name,
                entry.available,
                entry.detail,
                entry.missing,
                {"configured": entry.configured, "model": entry.model},
            )
        )
    return reports


def mt_reports(env: Mapping[str, str] | None = None) -> list[EngineReport]:
    from .mt.registry import availability_report

    config = probe_config(env)
    report = availability_report(config, env=dict(_env(env)))
    selected = report.get("provider")
    reports = []
    for entry in report.get("providers") or []:
        reports.append(
            EngineReport(
                "mt",
                entry["name"],
                bool(entry["available"]),
                entry["detail"],
                tuple(entry.get("missing") or ()),
                {"configured": entry["configured"], "model": entry.get("model"), "selected": entry["name"] == selected},
            )
        )
    return reports


# --------------------------------------------------------------------------- the matrix


def matrix(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """The whole picture. Never raises: an engine that cannot be probed is reported as unavailable."""
    source = _env(env)
    stages: dict[str, list[EngineReport]] = {"asr": [], "mt": [], "tts": [], "render": []}
    for stage, probe in (
        ("asr", asr_reports),
        ("mt", mt_reports),
        ("tts", tts_reports),
    ):
        try:
            stages[stage] = probe(source)
        except Exception as error:
            stages[stage] = [EngineReport(stage, "unknown", False, f"probe failed: {error}")]
    try:
        stages["tts"].append(espeak_report(source))
    except Exception as error:  # pragma: no cover
        stages["tts"].append(EngineReport("tts", "espeak-ng", False, f"probe failed: {error}"))
    try:
        stages["render"] = [ffmpeg_report(source)]
    except Exception as error:  # pragma: no cover
        stages["render"] = [EngineReport("render", "ffmpeg", False, f"probe failed: {error}")]

    available = {
        stage: sorted(report.provider for report in reports if report.available)
        for stage, reports in stages.items()
    }
    models = model_report(source)
    accelerator = accelerator_report(source)
    _config, config_error = config_probe(source)
    return {
        "verified_on": VERIFIED_ON,
        # A rejected configuration is a first-class finding: without it every stage below reads "not
        # configured", and the report blames the operator's provider settings instead of the actual fault.
        "configuration": {
            "ok": config_error is None,
            "detail": config_error or "the worker environment is valid",
        },
        "stages": {
            stage: {
                "available": available[stage],
                "engines": [report.as_dict() for report in reports],
            }
            for stage, reports in stages.items()
        },
        "accelerator": accelerator.as_dict(),
        "models": models,
        "summary": {
            "can_transcribe": bool(available["asr"]),
            "can_translate": bool(available["mt"]),
            # espeak-ng is a phonemiser, not a voice: reporting it as a synthesis provider would make a worker
            # claim voice work it cannot do (the same distinction `tts.capabilities.synthesis_availability` makes).
            "can_synthesise": bool(
                [name for name in available["tts"] if name not in {"espeak-ng", "espeak_ng"}]
            ),
            "can_render": bool(available["render"]),
            "gpu_inference": "verified" if accelerator.extra.get("inference_verified") else "unverified",
            # `verified` means the bytes on disk match a pinned digest. `not_configured` means the entry is not
            # used by this deployment — deliberately listed apart, because "not configured" is not "verified".
            "models_verified": sorted(row["id"] for row in models if row.get("status") == "verified"),
            "models_not_configured": sorted(row["id"] for row in models if row.get("status") == "not_configured"),
            "unpinned_models": sorted(row["id"] for row in models if row.get("status") == "unpinned"),
            "corrupt_models": sorted(row["id"] for row in models if row.get("corrupt")),
        },
    }


def readiness_check(env: Mapping[str, str] | None = None) -> tuple[bool, str]:
    """The `/ready` probe: are any configured model files corrupted? Returns (ok, detail).

    A *missing* model is already reported by the per-provider availability probes, which own the question
    "can this stage run at all". This probe owns the narrower, nastier question: "are the bytes we are about
    to feed a customer's audio the bytes we pinned?" A digest mismatch blocks readiness; an unpinned model is
    reported as a note, because the ASR weights are pinned by the evidence job rather than by this file.
    """
    try:
        from .models import summary, verify
    except Exception as error:  # pragma: no cover
        return False, f"cannot load the model manifest: {error}"
    checks = verify(_env(env))
    report = summary(checks)
    if report["corrupt"]:
        return False, "model digest mismatch: " + ", ".join(report["corrupt"])
    notes = []
    if report["missing"]:
        notes.append("missing: " + ", ".join(report["missing"]))
    if report["unpinned"]:
        notes.append("unpinned: " + ", ".join(report["unpinned"]))
    if report["verified"]:
        notes.insert(0, "verified: " + ", ".join(report["verified"]))
    return True, "; ".join(notes) or "no model configured for this worker"


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - CLI, exercised by the evidence job
    import argparse

    parser = argparse.ArgumentParser(prog="python -m dubverse_worker.capabilities", description=__doc__)
    parser.add_argument("--json", action="store_true", help="machine-readable output (default: the same JSON)")
    parser.add_argument("--require", action="append", default=[], metavar="STAGE",
                        help="exit non-zero unless this stage can run (asr/mt/tts/render)")
    args = parser.parse_args(argv)

    payload = matrix()
    print(json.dumps(payload, indent=2))
    failures = [
        stage
        for stage in args.require
        if not {
            "asr": payload["summary"]["can_transcribe"],
            "mt": payload["summary"]["can_translate"],
            "tts": payload["summary"]["can_synthesise"],
            "render": payload["summary"]["can_render"],
        }.get(stage, False)
    ]
    if failures:
        # stderr, so `--json` stays machine-readable: the CLI is consumed by the evidence workflow.
        import sys

        sys.stderr.write(f"not available: {', '.join(failures)}\n")
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
