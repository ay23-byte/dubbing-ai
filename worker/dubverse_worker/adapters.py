"""Provider adapters (pluggable AI services).

The boundary is deliberate: the pipeline knows only these protocols, so swapping a vendor is a
registration change, not a pipeline change. **No vendor wire code exists yet**, and that is a
truthful state rather than an oversight:

  * enabling a metered provider requires written budget authorization and a hard cap (rule R7);
  * every candidate model must pass the licence check in docs/ARCHITECTURE.md §2.3 (rule R8).

Consequently `resolve_adapters()` returns a `MissingAdapter` for any stage whose provider is unnamed,
and raises `ProviderNotConfigured` for a named provider with no implemented integration. The worker
therefore never fabricates audio, text or timings (rule R1).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

from .config import WorkerConfig
from .errors import ProviderNotConfigured


@dataclass(frozen=True)
class Segment:
    """A unit of speech: source text, its translation, and measured timing."""

    index: int
    start_seconds: float
    end_seconds: float
    source_text: str
    translated_text: str = ""

    @property
    def duration_seconds(self) -> float:
        return max(0.0, self.end_seconds - self.start_seconds)


@runtime_checkable
class AsrAdapter(Protocol):
    name: str

    def transcribe(self, audio_path: Path, *, language: str) -> list[Segment]:
        """Return segments with measured timings. Timings must come from the audio, never from a
        fixed split of the container duration."""


@runtime_checkable
class MtAdapter(Protocol):
    name: str

    def translate(self, segments: list[Segment], *, source: str, target: str) -> list[Segment]:
        """Return segments with `translated_text` filled in for the requested target language."""


@runtime_checkable
class TtsAdapter(Protocol):
    name: str

    def synthesize(self, text: str, *, language: str, voice: str, destination: Path) -> Path:
        """Render one segment of speech to a file. Watermarking is the adapter's responsibility."""


@runtime_checkable
class SeparationAdapter(Protocol):
    name: str

    def separate(self, audio_path: Path, *, workdir: Path) -> tuple[Path, Path]:
        """Return (vocals, accompaniment) so the dub keeps the original background audio."""


class MissingAdapter:
    """Explicit, non-functional placeholder. Every call fails closed.

    It exists so the pipeline can be assembled and reported on without pretending a stage works.
    """

    def __init__(self, stage: str, provider: str) -> None:
        self.stage = stage
        self.name = provider or "unconfigured"

    def _fail(self) -> None:
        raise ProviderNotConfigured(
            self.stage,
            (
                f"no integration is implemented for provider {self.name!r}"
                if self.name != "unconfigured"
                else "no provider is configured for this stage"
            ),
        )

    def transcribe(self, audio_path: Path, *, language: str) -> list[Segment]:
        self._fail()

    def translate(self, segments: list[Segment], *, source: str, target: str) -> list[Segment]:
        self._fail()

    def synthesize(self, text: str, *, language: str, voice: str, destination: Path) -> Path:
        self._fail()

    def separate(self, audio_path: Path, *, workdir: Path) -> tuple[Path, Path]:
        self._fail()


@dataclass(frozen=True)
class AdapterSet:
    asr: object
    mt: object
    tts: object
    separation: object

    def is_complete(self) -> bool:
        return not any(isinstance(adapter, MissingAdapter) for adapter in (self.asr, self.mt, self.tts))

    def missing(self) -> list[str]:
        return [
            name
            for name, adapter in (
                ("asr", self.asr),
                ("mt", self.mt),
                ("tts", self.tts),
                ("separation", self.separation),
            )
            if isinstance(adapter, MissingAdapter)
        ]


def resolve_adapters(config: WorkerConfig, *, env: dict | None = None) -> AdapterSet:
    """Build the adapter set for this deployment.

    ASR has a real implementation (Phase 03): a configured `ASR_PROVIDER` that can actually run here
    resolves to a live adapter. Everything else stays `MissingAdapter`, because no MT/TTS integration is
    authorised yet — which is why a full dubbing job is still refused while a transcription job runs.
    """
    asr: object
    asr_name = config.providers.get("asr", "")
    if asr_name:
        from .asr.adapter import SpeechRecognitionAdapter
        from .asr.registry import create_asr_provider

        try:
            asr = SpeechRecognitionAdapter(provider=create_asr_provider(config, env=env))
        except ProviderNotConfigured:
            asr = MissingAdapter("transcription", asr_name)
    else:
        asr = MissingAdapter("transcription", "")

    return AdapterSet(
        asr=asr,
        mt=MissingAdapter("translation", config.providers.get("mt", "")),
        tts=MissingAdapter("speech synthesis", config.providers.get("tts", "")),
        separation=MissingAdapter("source separation", config.providers.get("separation", "")),
    )
