"""Audio extraction and normalisation.

Speech models are trained on 16 kHz mono PCM. Extracting to exactly that is not cosmetic: resampling
twice, or handing a model 44.1 kHz stereo, measurably degrades accuracy.

Two backends, same output format:

  * **ffmpeg CLI** (production) - `-vn -ac 1 -ar 16000` plus `loudnorm` (EBU R128, -16 LUFS, -1.5 dBTP),
    the reference loudness normalisation.
  * **PyAV** (no binaries available) — decode, resample to 16 kHz mono s16 in-process, then apply a
    measured gain so the peak sits at -1 dBFS and RMS lands near -20 dBFS. This is peak/RMS
    normalisation, not EBU R128; the result records which normalisation was used, and tests assert
    the output format and the measured levels rather than pretending the two are identical.

Both backends refuse to produce output when the source has no decodable audio, and both report the
measured duration so the caller can compare it with the container's claim.
"""

from __future__ import annotations

import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ..errors import MediaError
from .probe import FfprobeCli, PyAvProbe
from .sandbox import bounded_run

TARGET_SAMPLE_RATE = 16_000
TARGET_CHANNELS = 1
#: EBU R128 target used by the CLI backend.
LOUDNESS_TARGET_LUFS = -16.0
TRUE_PEAK_TARGET_DBTP = -1.5
#: The PyAV fallback aims for this RMS/peak pair.
FALLBACK_RMS_DBFS = -20.0
FALLBACK_PEAK_DBFS = -1.0
#: Extraction bound: 10 minutes of wall clock for a 60-minute source is generous on any CPU.
EXTRACT_TIMEOUT_SECONDS = 900
#: A file whose RMS is below this is treated as silence, not as speech with poor audio.
SILENCE_RMS_DBFS = -55.0


@dataclass(frozen=True)
class ExtractedAudio:
    path: Path
    duration_seconds: float
    sample_rate: int
    channels: int
    backend: str
    normalized: bool
    normalization: str
    rms_dbfs: float
    peak_dbfs: float
    silent_ratio: float
    is_silent: bool

    def as_record(self) -> dict:
        return {
            "duration_seconds": round(self.duration_seconds, 3),
            "sample_rate": self.sample_rate,
            "channels": self.channels,
            "backend": self.backend,
            "normalized": self.normalized,
            "normalization": self.normalization,
            "rms_dbfs": round(self.rms_dbfs, 2),
            "peak_dbfs": round(self.peak_dbfs, 2),
            "silent_ratio": round(self.silent_ratio, 4),
            "is_silent": self.is_silent,
        }


def read_wav(path: str | Path) -> tuple[np.ndarray, int]:
    """Read a PCM WAV into float32 samples in [-1, 1] plus its sample rate."""
    with wave.open(str(path), "rb") as handle:
        channels = handle.getnchannels()
        width = handle.getsampwidth()
        rate = handle.getframerate()
        frames = handle.readframes(handle.getnframes())

    if width != 2:
        raise MediaError(
            "expected 16-bit PCM audio",
            details={"code": "MEDIA_UNEXPECTED_PCM_WIDTH", "bytes_per_sample": width},
        )

    samples = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    return samples, rate


def write_wav(path: str | Path, samples: np.ndarray, sample_rate: int = TARGET_SAMPLE_RATE) -> Path:
    """Write mono float samples as 16-bit PCM."""
    clipped = np.clip(samples, -1.0, 1.0)
    pcm = (clipped * 32767.0).astype("<i2")
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(destination), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(pcm.tobytes())
    return destination


def dbfs(value: float) -> float:
    """Amplitude ratio → dBFS. Zero amplitude is -inf, which callers clamp for display."""
    if value <= 0:
        return float("-inf")
    return 20.0 * float(np.log10(value))


def frame_rms(samples: np.ndarray, sample_rate: int, frame_ms: int = 20) -> np.ndarray:
    """Per-frame RMS — the shared primitive behind VAD and the silence ratio."""
    frame_length = max(1, int(sample_rate * frame_ms / 1000))
    usable = len(samples) - (len(samples) % frame_length)
    if usable == 0:
        return np.zeros(0, dtype=np.float32)
    frames = samples[:usable].reshape(-1, frame_length)
    return np.sqrt(np.mean(np.square(frames), axis=1)).astype(np.float32)


def measure_silence(samples: np.ndarray, sample_rate: int) -> tuple[float, bool]:
    """Fraction of 20 ms frames below the silence threshold, and whether the whole file is silent."""
    rms = frame_rms(samples, sample_rate)
    if rms.size == 0:
        return 1.0, True
    with np.errstate(divide="ignore"):
        levels = 20.0 * np.log10(np.maximum(rms, 1e-12))
    silent = float(np.mean(levels < SILENCE_RMS_DBFS))
    is_silent = float(np.max(levels)) < SILENCE_RMS_DBFS
    return silent, is_silent


def _normalise(samples: np.ndarray, *, rms_target_dbfs: float, peak_ceiling_dbfs: float) -> tuple[np.ndarray, float]:
    """Apply one scalar gain so RMS reaches the target without the peak crossing the ceiling."""
    if samples.size == 0:
        return samples, 1.0
    rms = float(np.sqrt(np.mean(np.square(samples))))
    peak = float(np.max(np.abs(samples)))
    if rms <= 1e-9 or peak <= 1e-9:
        return samples, 1.0

    rms_gain = 10 ** (rms_target_dbfs / 20.0) / rms
    peak_gain = 10 ** (peak_ceiling_dbfs / 20.0) / peak
    gain = min(rms_gain, peak_gain)
    return np.clip(samples * gain, -1.0, 1.0), gain


def extract_audio(
    source: str | Path,
    destination: str | Path,
    *,
    prefer: str | None = None,
    normalize: bool = True,
) -> ExtractedAudio:
    """Extract mono 16 kHz PCM from `source` into `destination`."""
    target = Path(destination)
    target.parent.mkdir(parents=True, exist_ok=True)

    backend = _choose_backend(prefer)
    if backend == "ffmpeg":
        stats = _extract_with_ffmpeg(Path(source), target, normalize=normalize)
    else:
        stats = _extract_with_pyav(Path(source), target, normalize=normalize)

    samples, rate = read_wav(target)
    if rate != TARGET_SAMPLE_RATE:
        raise MediaError(
            "extraction produced the wrong sample rate",
            details={"code": "MEDIA_EXTRACTION_FAILED", "sample_rate": rate},
        )

    silent_ratio, is_silent = measure_silence(samples, rate)
    duration = samples.size / rate
    rms = float(np.sqrt(np.mean(np.square(samples)))) if samples.size else 0.0
    peak = float(np.max(np.abs(samples))) if samples.size else 0.0

    return ExtractedAudio(
        path=target,
        duration_seconds=duration,
        sample_rate=rate,
        channels=TARGET_CHANNELS,
        backend=backend,
        normalized=normalize,
        normalization=stats["normalization"],
        rms_dbfs=dbfs(rms),
        peak_dbfs=dbfs(peak),
        silent_ratio=silent_ratio,
        is_silent=is_silent,
    )


def _choose_backend(prefer: str | None) -> str:
    if prefer == "ffmpeg":
        return "ffmpeg"
    if prefer == "pyav":
        return "pyav"
    if FfprobeCli("ffmpeg").available():
        return "ffmpeg"
    if PyAvProbe().available():
        return "pyav"
    raise MediaError(
        "no audio extraction backend is available (install ffmpeg or the `av` package)",
        details={"code": "MEDIA_EXTRACTION_BACKEND_MISSING"},
    )


def _extract_with_ffmpeg(source: Path, destination: Path, *, normalize: bool) -> dict:
    args = ["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(source), "-vn"]
    if normalize:
        args += [
            "-af",
            f"loudnorm=I={LOUDNESS_TARGET_LUFS}:TP={TRUE_PEAK_TARGET_DBTP}:LRA=11",
        ]
    args += ["-ac", str(TARGET_CHANNELS), "-ar", str(TARGET_SAMPLE_RATE), "-f", "wav", str(destination)]

    completed = bounded_run(args, timeout=EXTRACT_TIMEOUT_SECONDS, stage="audio extraction")
    if completed.returncode != 0 or not destination.is_file():
        raise MediaError(
            "ffmpeg could not extract audio from the file",
            details={
                "code": "MEDIA_EXTRACTION_FAILED",
                "backend": "ffmpeg",
                "stderr": completed.stderr.strip()[:500],
            },
        )
    return {"normalization": "ebu-r128-loudnorm" if normalize else "none"}


def _extract_with_pyav(source: Path, destination: Path, *, normalize: bool) -> dict:
    try:
        import av
    except Exception as error:  # pragma: no cover - guarded by `_choose_backend`
        raise MediaError(
            "PyAV is not installed",
            details={"code": "MEDIA_EXTRACTION_BACKEND_MISSING"},
        ) from error

    try:
        container = av.open(str(source))
    except Exception as error:
        raise MediaError(
            "the file could not be opened for decoding",
            details={"code": "MEDIA_UNDECODABLE", "backend": "pyav", "error": str(error)[:300]},
        ) from error

    chunks: list[np.ndarray] = []
    try:
        stream = next((candidate for candidate in container.streams if candidate.type == "audio"), None)
        if stream is None:
            raise MediaError(
                "the file has no audio stream",
                details={"code": "MEDIA_NO_AUDIO_STREAM"},
            )
        resampler = av.AudioResampler(format="s16", layout="mono", rate=TARGET_SAMPLE_RATE)
        for frame in container.decode(stream):
            for resampled in resampler.resample(frame):
                chunks.append(resampled.to_ndarray().reshape(-1).astype(np.float32) / 32768.0)
        for resampled in resampler.resample(None):
            chunks.append(resampled.to_ndarray().reshape(-1).astype(np.float32) / 32768.0)
    except MediaError:
        raise
    except Exception as error:
        raise MediaError(
            "the audio stream could not be decoded",
            details={"code": "MEDIA_UNDECODABLE", "backend": "pyav", "error": str(error)[:300]},
        ) from error
    finally:
        container.close()

    if not chunks:
        raise MediaError("the audio stream produced no samples", details={"code": "MEDIA_UNDECODABLE"})

    samples = np.concatenate(chunks)
    normalization = "none"
    if normalize:
        samples, _gain = _normalise(samples, rms_target_dbfs=FALLBACK_RMS_DBFS, peak_ceiling_dbfs=FALLBACK_PEAK_DBFS)
        normalization = "rms-peak"
    write_wav(destination, samples, TARGET_SAMPLE_RATE)
    return {"normalization": normalization}
