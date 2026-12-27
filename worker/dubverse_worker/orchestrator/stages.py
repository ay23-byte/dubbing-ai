"""The twelve pipeline stages, as data.

Phase 08's brief names the order: **upload → validation → audio extraction → ASR → diarization →
translation → voice synthesis → alignment → mixing → rendering → quality verification → export.** This module
is that list, with the properties the orchestrator needs to schedule and checkpoint them:

* `pool` — `cpu` or `gpu`; a `gpu` stage is only claimed by a worker that advertises a GPU.
* `provider` — which rate limit applies (or `None` for local work that needs no limit).
* `checkpoint` — what a resumed run needs from earlier stages, so a restart does not re-run the expensive
  part. `asr` needs nothing but the extracted audio; `render` needs the mastered audio *and* the source.
* `idempotent` — whether running the stage twice is harmless. Every stage here is either idempotent or
  guarded by `job_stages` (a `succeeded` row is never re-run), and the two that write money or artefacts
  say so explicitly.

Stage functions return a JSON-serialisable dict (their checkpoint output). A stage that cannot run on this
deployment raises `StageUnavailable` — the job waits rather than inventing output, which is the rule this
repository has held since Phase 01. A stage that fails raises anything else.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class StageUnavailable(RuntimeError):
    """The deployment cannot run this stage (no provider, no model, no GPU). The job waits, it does not fail."""

    code = "PROVIDER_NOT_CONFIGURED"

    def __init__(self, stage: str, reason: str, *, needs: list[str] | None = None) -> None:
        super().__init__(f"{stage}: {reason}")
        self.stage = stage
        self.reason = reason
        self.needs = needs or []


class StageFailed(RuntimeError):
    """The stage ran and failed. Retried with backoff, then dead-lettered."""

    code = "STAGE_FAILED"

    def __init__(self, stage: str, reason: str, *, code: str | None = None, retryable: bool = True) -> None:
        super().__init__(f"{stage}: {reason}")
        self.stage = stage
        self.reason = reason
        self.code = code or self.code
        self.retryable = retryable


@dataclass(frozen=True)
class Stage:
    """One step of the pipeline."""

    name: str
    label: str
    position: int
    pool: str = "cpu"
    provider: str | None = None
    needs: tuple[str, ...] = ()
    idempotent: bool = True
    #: Weight used to turn stage completion into a real percentage (a render is not worth as much as a probe).
    weight: float = 1.0

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "label": self.label,
            "position": self.position,
            "pool": self.pool,
            "provider": self.provider,
            "needs": list(self.needs),
            "idempotent": self.idempotent,
            "weight": self.weight,
        }


#: The pipeline, in order. Positions are stable: `job_stages.position` orders the timeline in the UI.
STAGES: tuple[Stage, ...] = (
    Stage("upload", "Receiving the source media", 0, needs=("storage",), weight=0.5),
    Stage("validate", "Validating the source media", 1, needs=("ffmpeg",), weight=0.5),
    Stage("extract", "Extracting the audio track", 2, needs=("ffmpeg",), weight=1.0),
    Stage("asr", "Transcribing the original speech", 3, provider="asr", needs=("asr",), weight=3.0),
    Stage("diarize", "Separating the speakers", 4, provider="diarize", needs=("diarize",), weight=1.0),
    Stage("translate", "Translating into the target language", 5, provider="mt", needs=("mt",), weight=2.0),
    Stage("synthesize", "Synthesizing the dubbed voice", 6, provider="tts", needs=("tts",), weight=3.0),
    Stage("align", "Fitting each line to its time slot", 7, needs=("alignment",), weight=1.5),
    Stage("mix", "Mixing the dub with the background", 8, needs=("mastering",), weight=1.5),
    Stage("render", "Rendering the dubbed video", 9, pool="gpu", needs=("ffmpeg",), weight=3.0),
    Stage("verify", "Verifying the rendered artifacts", 10, needs=("ffmpeg",), weight=1.5),
    Stage("export", "Storing the verified exports", 11, needs=("storage",), weight=0.5),
)

STAGE_ORDER: tuple[str, ...] = tuple(stage.name for stage in STAGES)
BY_NAME: dict[str, Stage] = {stage.name: stage for stage in STAGES}

#: Stages whose failure is worth retrying immediately versus stages that are deterministic given their input.
RETRYABLE_STAGES = frozenset({"asr", "diarize", "translate", "synthesize", "render"})


def stage_positions() -> dict[str, int]:
    return {stage.name: stage.position for stage in STAGES}


def progress_after(stage_name: str) -> int:
    """Real progress: the weighted share of the pipeline that is finished once `stage_name` succeeds."""
    total = sum(stage.weight for stage in STAGES)
    done = sum(stage.weight for stage in STAGES if stage.position <= BY_NAME[stage_name].position)
    return int(round(100.0 * done / total))


def required_capabilities(target_stage: str | None = None) -> list[str]:
    """Capabilities a worker must advertise to run the whole pipeline (or up to `target_stage`)."""
    limit = BY_NAME[target_stage].position if target_stage else 10**6
    capabilities: set[str] = set()
    for stage in STAGES:
        if stage.position <= limit:
            capabilities.update(stage.needs)
    return sorted(capabilities)


@dataclass
class StageContext:
    """Everything a stage function is allowed to see."""

    job_id: str
    project_id: int
    workspace_id: str
    payload: dict[str, Any]
    work_dir: Path
    #: Checkpoint outputs of the stages that already succeeded, keyed by stage name.
    outputs: dict[str, dict] = field(default_factory=dict)
    #: Called with a 0-100 number for the *current* stage, to drive real progress.
    report_progress: Callable[[int], None] = lambda percent: None
    #: Called before and inside long loops; raises `StageCancelled`/`StagePaused` when the customer asked.
    check_control: Callable[[], None] = lambda: None
    #: Provider limit slot, when the stage declares a provider.
    acquire_provider: Callable[[], Any] | None = None
    logger: Callable[[str, str, dict], None] = lambda level, message, data: None

    def output(self, stage_name: str) -> dict:
        return self.outputs.get(stage_name, {})


StageFunction = Callable[[StageContext], dict]
StageRegistry = dict[str, StageFunction]


def production_stages() -> StageRegistry:
    """The stages wired to the modules this repository actually has.

    Every entry either runs real code or raises `StageUnavailable` with the reason. Nothing here returns a
    placeholder transcript, a silent audio file or a fixed split of the duration.
    """
    from .production import PRODUCTION_STAGES  # imported lazily: pulls in media/render/adapters

    return dict(PRODUCTION_STAGES)


__all__ = [
    "BY_NAME",
    "RETRYABLE_STAGES",
    "STAGES",
    "STAGE_ORDER",
    "Stage",
    "StageContext",
    "StageFailed",
    "StageRegistry",
    "StageUnavailable",
    "production_stages",
    "progress_after",
    "required_capabilities",
    "stage_positions",
]
