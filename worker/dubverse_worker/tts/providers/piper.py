"""Piper (VITS) through its command-line binary.

Piper is the second open option worth having: MIT code, small VITS voices, fast on a CPU, and a mature
`piper --output_file` interface. Two things stop it being the default here, and both are facts rather than
preferences:

  * **no Japanese voice exists upstream**, so a Japanese dub cannot come from Piper at all;
  * **voice licences differ per checkpoint.** Some are CC-BY, some are research-only. This repository ships
    no Piper voice, so nothing is claimed about the ones we could not read a model card for — the registry
    marks the model `requires_review` and the loader refuses a voice whose licence file is missing.

The adapter itself is real code: it runs the binary in a sandbox-shaped argv (list form, no shell), reads the
WAV it wrote, and refuses with `TTS_MODEL_UNAVAILABLE` when either the binary or the voice is absent.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from typing import Any

import numpy as np

from ..audio import decode_wav
from ..capabilities import PIPER, ProviderCapability
from ..types import ModelUnavailable, ProviderFailed, TextTooLong, UnsupportedLanguage, VoiceSpec
from .base import SynthesizedAudio

#: Languages with a Piper voice this adapter knows how to address. Japanese is absent because upstream has
#: no Japanese checkpoint — a refusal is the correct behaviour, not a fallback to another language.
PIPER_LANGUAGES = ("en-US", "en-GB", "es", "fr", "de", "it", "pt", "hi")


class PiperProvider:
    """Local VITS synthesis via the piper binary."""

    name = "piper"

    def __init__(
        self,
        binary: str | None = None,
        voice_path: str | None = None,
        *,
        model: str | None = None,
        timeout: float = 60.0,
        sample_rate: int = 22050,
    ) -> None:
        self.binary = (binary or os.environ.get("TTS_PIPER_BIN", "")).strip()
        self.voice_path = (voice_path or os.environ.get("TTS_PIPER_VOICE", "")).strip()
        self.model = (model or PIPER.default_model)
        self.timeout = timeout
        self.sample_rate = sample_rate

    def capability(self) -> ProviderCapability:
        return PIPER

    def available(self) -> tuple[bool, str]:
        if not self.binary or not self.voice_path:
            return False, "TTS_PIPER_BIN and TTS_PIPER_VOICE must point at the binary and a voice checkpoint"
        for label, path in (("binary", self.binary), ("voice", self.voice_path)):
            if not os.path.exists(path):
                return False, f"the Piper {label} does not exist: {path}"
        if not os.path.exists(f"{self.voice_path}.json"):
            return False, (
                f"the Piper voice {self.voice_path} has no .json model card, so its licence cannot be read; "
                "refusing rather than assuming it is commercially usable"
            )
        return True, "piper binary and a voice with a model card are present"

    def synthesize(
        self,
        text: str,
        voice: VoiceSpec,
        options: Any,
        *,
        phonemes: str | None = None,
    ) -> SynthesizedAudio:
        ready, reason = self.available()
        if not ready:
            raise ModelUnavailable(reason, details={"code": "TTS_MODEL_UNAVAILABLE", "provider": self.name})
        language = getattr(options, "language", "")
        if language not in PIPER_LANGUAGES:
            raise UnsupportedLanguage(
                f"piper has no voice for {language!r}; it covers {', '.join(PIPER_LANGUAGES)}",
                details={"code": "TTS_UNSUPPORTED_LANGUAGE", "language": language},
            )
        if len(text) > PIPER.max_chars_per_request:
            raise TextTooLong(
                f"{len(text)} characters exceeds the Piper limit of {PIPER.max_chars_per_request}",
                details={"code": "TTS_TEXT_TOO_LONG", "characters": len(text)},
            )
        with tempfile.TemporaryDirectory(prefix="piper-") as directory:
            target = os.path.join(directory, "out.wav")
            argv = [
                self.binary,
                "--model",
                self.voice_path,
                "--output_file",
                target,
                "--length_scale",
                f"{1.0 / max(0.5, min(2.0, float(getattr(options, 'rate', 1.0)))):.4f}",
            ]
            try:
                completed = subprocess.run(
                    argv,
                    input=text.encode("utf-8"),
                    capture_output=True,
                    timeout=self.timeout,
                    check=False,
                    env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
                )
            except (OSError, subprocess.TimeoutExpired) as error:
                raise ProviderFailed(
                    f"piper failed to run: {error}",
                    details={"code": "TTS_PROVIDER_ERROR", "provider": self.name},
                ) from error
            if completed.returncode != 0:
                raise ProviderFailed(
                    f"piper exited {completed.returncode}: {completed.stderr.decode('utf-8', 'replace')[:200]}",
                    details={"code": "TTS_PROVIDER_ERROR", "provider": self.name},
                )
            with open(target, "rb") as handle:
                data = handle.read()
        samples, sample_rate = decode_wav(data)
        return SynthesizedAudio(
            samples=np.asarray(samples, dtype=np.float32),
            sample_rate=sample_rate or self.sample_rate,
            provider=self.name,
            model=self.model,
            characters=len(text),
            detail={"voice_file": os.path.basename(self.voice_path)},
        )
