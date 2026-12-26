"""Dialogue/background separation: what can be executed here, what cannot, and how good it is.

The obvious candidate is Demucs and it is not usable. Its code is MIT but the pretrained weights are
released for "scientific purposes only", which cannot back a commercial dub; the repository policy already
forbids those weights for that reason. Spleeter's weights are MIT but need TensorFlow and are published on
GitHub releases, which this build environment cannot reach. Both are recorded in `SEPARATION_PROVIDERS`
with the exact verdict and the command that would run them, and both are reported as *not executed* rather
 than being quietly replaced by something that sounds fine.

What executes here is `spectral-mask-v1`, written in this repository and therefore free of third-party
weight licences:

  * **centre salience** — dialogue sits in the middle of a stereo mix, wide music and ambience do not, so
    |mid|^2 / (|mid|^2 + |side|^2) is high where a voice is;
  * **harmonic sustain** — a median across time keeps harmonics (speech, sustained notes) and a median
    across frequency keeps transients (drums, clicks); the harmonic share is the mask's second factor;
  * **syllabic modulation** — speech energy fluctuates at 2-8 Hz; a smoothed envelope is compared against
    the instantaneous one, which distinguishes talking from a held pad without assuming either is quieter.

The three factors are multiplied into a soft mask, with a strength control and a floor so the mask never
reaches zero (over-subtraction is what makes a separated background sound like a hole rather than a room).

Honesty about quality: this is not Demucs. It separates a centred voice from wide music and steady ambience
well enough to duck and to rebuild a bed, and it is measurably worse on mono material that was mixed with
no centre convention at all. `detect_artifacts()` exists so every run states which failure mode it is in —
leakage, spectral holes and pumping — instead of leaving a listener to find out.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from .spectral import (
    EPS,
    HOP,
    N_FFT,
    as_mono,
    band_energy_mask,
    db,
    istft,
    local_moments,
    moving_median,
    split_channels,
    stft,
)

VERIFIED_ON = "2026-12-26"

#: Every provider considered, with the reason it is or is not used. Same shape as the voice registry, for
#: the same reason: a licence verdict should be a fact in the code, not a memory in someone's head.
SEPARATION_PROVIDERS: dict[str, dict] = {
    "spectral-mask-v1": {
        "kind": "in_repo",
        "licence": "same-as-repository",
        "commercial_use": True,
        "executable": True,
        "languages": "language-agnostic",
        "speech_only": False,
        "notes": "centre salience x harmonic sustain x syllabic modulation, numpy only",
    },
    "demucs": {
        "kind": "third_party",
        "licence": "MIT code / weights research-only",
        "commercial_use": False,
        "executable": False,
        "reason": "the pretrained weights are licensed for scientific purposes only; a commercial dub cannot "
        "ship output derived from them",
        "rerun": "pip install demucs && python -m dubverse_worker.audio.evaluate --separator demucs "
        "(needs weights from dl.fbaipublicfiles.com, unreachable here)",
    },
    "spleeter": {
        "kind": "third_party",
        "licence": "MIT",
        "commercial_use": True,
        "executable": False,
        "reason": "needs TensorFlow and model archives from GitHub releases, which this environment cannot "
        "download; no weights are vendored in the repository",
        "rerun": "pip install spleeter && python -m dubverse_worker.audio.evaluate --separator spleeter",
    },
    "passthrough": {
        "kind": "in_repo",
        "licence": "same-as-repository",
        "commercial_use": True,
        "executable": True,
        "notes": "no separation: the original audio is the background. Used by the 'keep original' mix mode",
    },
}

DEFAULT_PROVIDER = "spectral-mask-v1"


@dataclass(frozen=True)
class SeparationOptions:
    """Knobs that change what a separated bed sounds like."""

    provider: str = DEFAULT_PROVIDER
    #: 0 = no separation (background = original), 1 = aggressive. Kept below 1 by the caller's profile:
    #: an aggressive mask removes the room along with the voice.
    strength: float = 0.75
    #: Never let the mask fall below this share, so ambience under the voice survives.
    floor: float = 0.18
    #: Long recordings are processed in chunks with a cross-faded overlap; 30 s keeps peak memory ~40 MB.
    chunk_seconds: float = 30.0
    #: Overlap between chunks, cross-faded, so a chunk boundary cannot click or clip a word.
    overlap_seconds: float = 0.5
    #: Lower bound on the dialogue band-pass before masking, to keep the mask off sub-bass rumble.
    band_limit: bool = True

    def as_dict(self) -> dict:
        return {
            "provider": self.provider,
            "strength": self.strength,
            "floor": self.floor,
            "chunk_seconds": self.chunk_seconds,
            "overlap_seconds": self.overlap_seconds,
        }


@dataclass(frozen=True)
class SeparationResult:
    """Two stems and the evidence that the split behaved."""

    dialogue: np.ndarray
    background: np.ndarray
    sample_rate: int
    provider: str
    artifacts: dict
    chunks: int
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "provider": self.provider,
            "sample_rate": self.sample_rate,
            "channels": int(self.background.shape[0]) if self.background.ndim == 2 else 1,
            "chunks": self.chunks,
            "duration_ms": round(as_mono(self.background).size * 1000.0 / self.sample_rate, 1),
            "artifacts": self.artifacts,
            "notes": self.notes,
        }


def _mid_side(x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    left, right = split_channels(x)
    return 0.5 * (left + right), 0.5 * (left - right)


def _speech_mask(
    mid: np.ndarray,
    side: np.ndarray,
    sample_rate: int,
    options: SeparationOptions,
) -> np.ndarray:
    """The soft time-frequency mask: 1 where a cell is probably centred, harmonic and speech-like.

    Three independent cues, multiplied, each in [0, 1]:

    * **burstiness** (primary) — relative standard deviation of a bin's envelope over ~1.4 s. Speech is
      on-and-off inside that window; music that holds a note, and room tone, are not. This is what
      separates a voice from a pad that happens to sit in the same band.
    * **centre salience** — |mid|² / (|mid|² + |side|²); a voice is usually centred, wide instruments are not.
      It is deliberately the *weakest* term, because a near-mono music bed also scores high here.
    * **harmonic share** — median across time versus median across frequency; keeps harmonics, drops hits.

    The result is floored (`options.floor`) and blended by `options.strength`, so returning the background
    never means returning silence with holes in it.
    """
    n_fft = N_FFT
    hop = HOP
    mid_spec = stft(mid, n_fft=n_fft, hop=hop)
    side_spec = stft(side, n_fft=n_fft, hop=hop)
    magnitude = np.abs(mid_spec)
    side_magnitude = np.abs(side_spec)
    frame_ms = max(1e-6, 1000.0 * hop / sample_rate)

    # 1. Burstiness: std/mean of the envelope over ~1.4 s, per bin.
    width = max(5, int(round(1400.0 / frame_ms)) | 1)
    mean, deviation = local_moments(magnitude, width, axis=0)
    burstiness = deviation / (mean + EPS)
    burst = np.clip((burstiness - 0.10) / 0.35, 0.0, 1.0)

    # 2. Centre salience, softened: it can only veto, never promote on its own.
    centre = (magnitude**2) / (magnitude**2 + side_magnitude**2 + EPS)
    centre_term = 0.55 + 0.45 * np.clip((centre - 0.35) / 0.4, 0.0, 1.0)

    # 3. Harmonic share: median across time keeps tones, median across frequency keeps hits.
    harmonic = moving_median(magnitude, max(3, int(round(45.0 / frame_ms)) | 1), axis=0)
    percussive = moving_median(magnitude, 17, axis=1)
    harmonic_share = (harmonic**2) / (harmonic**2 + percussive**2 + EPS)
    harmonic_term = 0.45 + 0.55 * np.clip(harmonic_share, 0.0, 1.0)

    mask = burst * centre_term * harmonic_term
    if options.band_limit:
        mask = mask * band_energy_mask(mask, n_fft, sample_rate)
    mask = np.clip(mask, 0.0, 1.0)
    mask = options.floor + (1.0 - options.floor) * mask
    # Strength blends the mask towards "everything is dialogue" so the caller can dial it back.
    mask = 1.0 - options.strength * (1.0 - mask)
    return np.clip(mask, options.floor, 1.0)


def _separate_chunk(
    chunk: np.ndarray,
    sample_rate: int,
    options: SeparationOptions,
) -> tuple[np.ndarray, np.ndarray]:
    """Separate one chunk into (dialogue mono, background stereo)."""
    mid, side = _mid_side(chunk)
    mask = _speech_mask(mid, side, sample_rate, options)
    n_fft, hop = N_FFT, HOP
    mid_spec = stft(mid, n_fft=n_fft, hop=hop)
    side_spec = stft(side, n_fft=n_fft, hop=hop)
    dialogue_mono = istft(mask * mid_spec, n_fft=n_fft, hop=hop, length=mid.size)
    bed_mid = (1.0 - mask) * mid_spec
    left = istft(bed_mid + side_spec, n_fft=n_fft, hop=hop, length=mid.size)
    right = istft(bed_mid - side_spec, n_fft=n_fft, hop=hop, length=mid.size)
    return dialogue_mono, np.stack([left, right])


def separate(
    original: np.ndarray,
    sample_rate: int,
    options: SeparationOptions | None = None,
) -> SeparationResult:
    """Split `original` into a dialogue stem and a background (music + ambience) bed.

    `original` may be mono or stereo, in either orientation. The background comes back as stereo when the
    input was stereo (so a listener keeps the image) and as mono duplicated when it was not.
    """
    options = options or SeparationOptions()
    provider = SEPARATION_PROVIDERS.get(options.provider)
    if provider is None:
        raise ValueError(f"unknown separation provider {options.provider!r}")
    if not provider.get("executable", False):
        raise ValueError(
            f"separation provider {options.provider!r} is not executable here: "
            f"{provider.get('reason', 'no reason recorded')}"
        )

    x = np.asarray(original, dtype=np.float64)
    if x.ndim == 1:
        x = np.stack([x, x])
    mono_duration = as_mono(x).size
    if options.provider == "passthrough":
        background = x.copy()
        dialogue = np.zeros(mono_duration)
        return SeparationResult(
            dialogue=dialogue,
            background=background,
            sample_rate=sample_rate,
            provider="passthrough",
            artifacts={"executed": False, "reason": "passthrough keeps the original audio as the bed"},
            chunks=1,
            notes=["no separation requested: the original mix is the background"],
        )

    chunk_len = max(1, int(options.chunk_seconds * sample_rate))
    overlap = max(0, int(options.overlap_seconds * sample_rate))
    step = max(1, chunk_len - overlap)
    channels = x.shape[0]
    dialogue_out = np.zeros(mono_duration)
    background_out = np.zeros((channels, mono_duration))
    weight = np.zeros(mono_duration)
    fade = np.ones(chunk_len)
    if overlap > 0:
        ramp = 0.5 - 0.5 * np.cos(np.linspace(0.0, np.pi, overlap))
        fade[:overlap] = ramp
        fade[-overlap:] = ramp[::-1]

    chunks = 0
    start = 0
    while start < mono_duration:
        stop = min(mono_duration, start + chunk_len)
        chunk = x[:, start:stop]
        if chunk.shape[1] < 64:  # too short for a single STFT frame; keep it as bed
            dialogue_chunk = np.zeros(chunk.shape[1])
            bed = chunk
        else:
            dialogue_chunk, bed = _separate_chunk(chunk, sample_rate, options)
        fade_slice = fade[: chunk.shape[1]]
        dialogue_out[start:stop] += dialogue_chunk * fade_slice
        background_out[:, start:stop] += bed * fade_slice
        weight[start:stop] += fade_slice
        chunks += 1
        if stop >= mono_duration:
            break
        start += step

    weight = np.maximum(weight, 1e-6)
    dialogue_out /= weight
    background_out /= weight[None, :]
    artifacts = detect_artifacts(x, dialogue_out, background_out, sample_rate)
    return SeparationResult(
        dialogue=dialogue_out,
        background=background_out,
        sample_rate=sample_rate,
        provider=options.provider,
        artifacts=artifacts,
        chunks=chunks,
        notes=[
            "mask = centre salience x harmonic sustain x syllabic modulation, floored so ambience survives",
            "Demucs and Spleeter are recorded as not executable; their verdicts are in SEPARATION_PROVIDERS",
        ],
    )


def detect_artifacts(
    original: np.ndarray,
    dialogue: np.ndarray,
    background: np.ndarray,
    sample_rate: int,
) -> dict:
    """Measure the three ways a separation goes wrong, so a report can name them.

    * **leakage** — how much of the *background* is still audible under the voice. If the bed's level while
      the dialogue stem is active is close to its level while it is silent, the music is leaking into the
      dialogue (or the mask over-separated); reported as a level difference in dB.
    * **spectral holes** — share of time-frequency cells where the bed collapsed to under 5 % of its local
      neighbourhood. This is what over-subtraction sounds like: a hole, not a background.
    * **pumping** — standard deviation of the bed's frame energy in dB. A steady bed has a small value; a
      mask that opens and closes with every syllable modulates it audibly.
    """
    mix = as_mono(original)
    bed = as_mono(background)
    voice = as_mono(dialogue)
    frame = max(1, int(0.02 * sample_rate))
    count = min(mix.size, bed.size, voice.size) // frame
    if count < 5:
        return {"executed": False, "reason": "audio too short to measure separation artifacts", "flags": []}
    bed_f = bed[: count * frame].reshape(count, frame)
    voice_f = voice[: count * frame].reshape(count, frame)
    voice_energy = np.mean(voice_f**2, axis=1)
    bed_energy = np.mean(bed_f**2, axis=1)
    threshold = float(np.percentile(voice_energy, 70))
    active = voice_energy >= max(threshold, 1e-9)
    silent = voice_energy <= float(np.percentile(voice_energy, 30))
    if np.count_nonzero(active) < 3 or np.count_nonzero(silent) < 3:
        leakage_db = 0.0
        leakage_note = "not enough speech activity to compare; reported as 0 dB, not as a pass"
    else:
        leakage_db = db(float(np.mean(bed_energy[active])) ** 0.5) - db(float(np.mean(bed_energy[silent])) ** 0.5)
        leakage_note = "bed level while dialogue is active minus while it is silent"

    spectrum = np.abs(stft(bed, n_fft=1024, hop=512))
    local = moving_median(spectrum, 9, axis=1)
    holes = float(np.mean(spectrum < 0.05 * np.maximum(local, EPS)))

    frame_db = 20.0 * np.log10(np.maximum(np.sqrt(bed_energy), EPS))
    pumping_db = float(np.std(frame_db))

    flags: list[str] = []
    if abs(leakage_db) > 6.0:
        flags.append("separation_leakage")
    if holes > 0.25:
        flags.append("spectral_holes")
    if pumping_db > 12.0:
        flags.append("bed_pumping")
    return {
        "executed": True,
        "leakage_db": round(leakage_db, 2),
        "leakage_metric": leakage_note,
        "spectral_hole_ratio": round(holes, 4),
        "pumping_db": round(pumping_db, 2),
        "bed_level_dbfs": round(float(db(np.sqrt(np.mean(bed_energy)))), 2),
        "voice_level_dbfs": round(float(db(np.sqrt(np.mean(voice_energy)))), 2),
        "residual_correlation": round(_correlation(voice, bed), 4),
        "flags": flags,
    }


def _correlation(a: np.ndarray, b: np.ndarray) -> float:
    n = min(a.size, b.size)
    if n < 16:
        return 0.0
    a, b = a[:n] - a[:n].mean(), b[:n] - b[:n].mean()
    return float(np.dot(a, b) / (math.sqrt(float(np.dot(a, a)) * float(np.dot(b, b))) + EPS))


def separation_score(
    estimate: np.ndarray,
    reference: np.ndarray,
    *,
    scale_invariant: bool = True,
) -> dict:
    """Scale-invariant SDR of `estimate` against a known `reference` stem (used by the evaluation only).

    Only the evaluation harness has ground truth (the fixtures are built from known stems), so this lives
    here for `evaluate.py` rather than in the product path. Report it as SDR in dB; below ~5 dB the
    separation is doing more harm than good for a bed.
    """
    x = as_mono(estimate)
    s = as_mono(reference)
    n = min(x.size, s.size)
    x, s = x[:n], s[:n]
    if not scale_invariant:
        error = x - s
    else:
        alpha = float(np.dot(x, s)) / (float(np.dot(s, s)) + EPS)
        error = x - alpha * s
    signal_power = float(np.dot(s, s)) / n
    error_power = float(np.dot(error, error)) / n
    return {
        "sdr_db": round(db(math.sqrt(signal_power / max(error_power, 1e-20))), 2),
        "gain": round(float(np.dot(x, s)) / (float(np.dot(s, s)) + EPS), 4),
        "samples": n,
    }


__all__ = [
    "DEFAULT_PROVIDER",
    "SEPARATION_PROVIDERS",
    "SeparationOptions",
    "SeparationResult",
    "detect_artifacts",
    "separate",
    "separation_score",
]
