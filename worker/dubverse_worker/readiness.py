"""Readiness evaluation (FND-004).

Liveness and readiness answer different questions and must not be conflated:

  * liveness  — "is this process able to run its event loop?" (always true if we respond);
  * readiness — "can it actually do work?" A worker that cannot reach the queue or has no provider
    must report **not ready** and must claim no jobs. That is how "no simulated processing" is
    enforced structurally rather than by discipline.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from .config import WorkerConfig


@dataclass(frozen=True)
class Check:
    name: str
    required: bool
    ok: bool
    detail: str

    def as_dict(self) -> dict:
        return {"ok": self.ok, "detail": self.detail, "required": self.required}


@dataclass(frozen=True)
class ReadinessReport:
    checks: tuple[Check, ...] = field(default_factory=tuple)

    @property
    def ready(self) -> bool:
        return all(check.ok for check in self.checks if check.required)

    def check(self, name: str) -> Check | None:
        """Look one probe up by name: the dispatcher needs to know *which* capability is missing."""
        return next((check for check in self.checks if check.name == name), None)

    @property
    def blocking_failures(self) -> list[Check]:
        return [check for check in self.checks if check.required and not check.ok]

    def as_dict(self) -> dict:
        return {
            "status": "ready" if self.ready else "not_ready",
            "checks": {check.name: check.as_dict() for check in self.checks},
        }


def _evaluate(name: str, required: bool, probe: Callable[[], str]) -> Check:
    try:
        return Check(name=name, required=required, ok=True, detail=probe())
    except Exception as error:
        return Check(name=name, required=required, ok=False, detail=str(error) or type(error).__name__)


def metered_stages(config: WorkerConfig) -> list[str]:
    """Which configured stages bill per call (delegates to the config module's single definition)."""
    from .config import metered_stages as configured_metered_stages

    return configured_metered_stages(config.providers)


def evaluate_readiness(
    config: WorkerConfig,
    *,
    database_probe: Callable[[], str],
    ffmpeg_probe: Callable[[], str],
    asr_probe: Callable[[], str] | None = None,
    mt_probe: Callable[[], str] | None = None,
    tts_probe: Callable[[], str] | None = None,
    model_probe: Callable[[], tuple[bool, str]] | None = None,
    accelerator_probe: Callable[[], str] | None = None,
) -> ReadinessReport:
    """Run the dependency probes. Probes are injected so this stays testable without a database, the
    binaries or a model; production passes the real ones.

    `asr` is required: transcription is the one stage that can run alone, so a worker that cannot
    transcribe has nothing to do. `pipeline` is *informational* — it reports whether a **full** dubbing
    job could run (asr + mt + tts), which is what keeps "no simulated processing" honest without
    blocking transcription-only work.

    Phase 13 adds two probes that answer different questions from "is a provider configured?":

      * `models` — are the configured model files the bytes the manifest pinned? A **missing** model is
        already reported by the provider probes above; this one is about *corruption*, and only a digest or
        size mismatch (a swapped, truncated or corrupted checkpoint) makes it **required**. A wrong model
        produces confidently wrong audio, which is worse than no model, so it blocks readiness.
      * `accelerator` — CPU or GPU, and whether GPU inference has ever been *verified*. Informational: a
        CPU-only worker is a valid worker. It exists so `/ready` cannot imply a GPU path nobody has run.
    """

    def asr() -> str:
        if asr_probe is not None:
            return asr_probe()
        name = (config.providers.get("asr") or "").strip()
        if not name:
            raise RuntimeError("ASR_PROVIDER is not set — no transcript can be produced")
        return f"asr={name}"

    def mt() -> str:
        """Translation is *informational*: a worker with only ASR still has honest work to do.

        Reporting it as required would force every transcription-only deployment to invent an MT
        provider; reporting it not at all would hide that translation is unavailable.
        """
        if mt_probe is not None:
            return mt_probe()
        name = (config.providers.get("mt") or "").strip()
        if not name:
            raise RuntimeError("MT_PROVIDER is not set — no transcript can be translated")
        return f"mt={name}"

    def tts() -> str:
        """Synthesis is *informational*, for the same reason translation is.

        A worker with a voice model and no ASR can still speak an existing translated transcript, and saying
        so here is what lets the dispatcher claim `synthesize` jobs instead of idling.
        """
        if tts_probe is not None:
            return tts_probe()
        from .tts.capabilities import synthesis_availability

        report = synthesis_availability()
        ready = sorted(name for name, entry in report.items() if entry.available)
        if not ready:
            reasons = "; ".join(f"{name}: {entry.detail}" for name, entry in report.items())
            raise RuntimeError("no TTS provider can run: " + reasons)
        return "tts=" + ",".join(ready)

    def pipeline() -> str:
        missing = [stage for stage in ("asr", "mt", "tts") if not config.providers.get(stage)]
        if missing:
            raise RuntimeError(
                "full dubbing is unavailable, no provider configured for: " + ", ".join(missing)
            )
        configured = ", ".join(f"{stage}={config.providers[stage]}" for stage in ("asr", "mt", "tts"))
        return "all stages configured: " + configured

    def spend_cap() -> str:
        metered = metered_stages(config)
        if metered and config.spend_cap_usd <= 0:
            raise RuntimeError(
                "MONTHLY_SPEND_CAP_USD is 0 while metered stages are configured ("
                + ", ".join(metered)
                + ") — set a hard cap before enabling them (rule R7)"
            )
        if not metered:
            return "no metered provider configured; cap not required"
        return f"hard cap ${config.spend_cap_usd:.2f}/month for {', '.join(metered)}"

    def models() -> Check:
        if model_probe is not None:
            ok, detail = model_probe()
        else:
            from .capabilities import readiness_check

            ok, detail = readiness_check()
        # Blocking only on corruption. "missing"/"unpinned" are notes here because the provider probes own the
        # availability question, and the ASR weights are pinned by the evidence job rather than by this worker.
        corrupt = not ok
        return Check(name="models", required=corrupt, ok=ok, detail=detail)

    def accelerator() -> str:
        if accelerator_probe is not None:
            return accelerator_probe()
        from .capabilities import accelerator_report

        return accelerator_report().detail

    # Keep the probes' actual verdicts: configured names alone do not make a full pipeline ready.
    asr_check = _evaluate("asr", True, asr)
    mt_check = _evaluate("mt", False, mt)
    tts_check = _evaluate("tts", False, tts)
    try:
        model_check = models()
    except Exception as error:
        model_check = Check("models", True, False, str(error) or type(error).__name__)

    from .qa import production_asr

    qa_check = _evaluate("qa_asr", True, production_asr.probe) if production_asr.required() else None

    def complete_pipeline() -> str:
        detail = pipeline()
        unavailable = [check.name for check in (asr_check, mt_check, tts_check, model_check) if not check.ok]
        # Tests and callers that omit real probes only have configuration evidence.
        real_probes = any(probe is not None for probe in (asr_probe, mt_probe, tts_probe))
        if unavailable and (real_probes or not model_check.ok):
            raise RuntimeError("full dubbing dependencies unavailable: " + ", ".join(unavailable))
        if qa_check is not None and not qa_check.ok:
            raise RuntimeError("full dubbing dependencies unavailable: qa_asr")
        return detail

    return ReadinessReport(
        checks=(
            _evaluate("database", True, database_probe),
            _evaluate("ffmpeg", True, ffmpeg_probe),
            asr_check,
            mt_check,
            tts_check,
            model_check,
            _evaluate("accelerator", False, accelerator),
            _evaluate("spend_cap", True, spend_cap),
            _evaluate("pipeline", False, complete_pipeline),
            *((qa_check,) if qa_check is not None else ()),
        )
    )
