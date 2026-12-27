"""Synthetic fixtures with known stems, so separation and drift can be *measured* rather than eyeballed.

No recorded corpus is available in this environment (no microphone, no downloadable dataset), so the
evaluation builds its own programme material from three known parts:

* **dialogue** — real Kokoro speech rendered in Phase 05 (`docs/phase05/audio/<lang>/*.wav`), placed at
  known timestamps with speaker changes and realistic pauses. This part is genuinely recorded speech from a
  real engine, not a tone;
* **music** — a chord bed with bass and a kick pattern, panned wide, generated deterministically;
* **ambience** — filtered noise with slow level movement, i.e. room tone.

Because the three parts are known exactly, the separation can be scored (scale-invariant SDR against the
true background) and the alignment can be checked against a timeline it did not produce. That is a real
measurement — but it is a *fixture*, and the report says so: it cannot tell you how the engine behaves on a
film mixed by a human, and the synthetic music is easier to separate than real music with a centred vocal.

The fixtures are deterministic: same seed, same samples, so an evaluation number can be reproduced.
"""

from __future__ import annotations

import wave
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from . import align as align_mod
from . import spectral, stretch

REPO_ROOT = Path(__file__).resolve().parents[3]
SPEECH_DIR = REPO_ROOT / "docs" / "phase05" / "audio"

#: Lines that make up the fixture script. Kept short and factual: this text is never shipped, it only
#: gives the alignment planner something with a real character count.
SCRIPT = [
    ("SPK_1", "Good morning, this is Priya calling from Aurora Support about your order."),
    ("SPK_1", "Your replacement was dispatched on Tuesday and should arrive within three days."),
    ("SPK_2", "Thank you. Can you confirm the delivery address on the account?"),
    ("SPK_2", "We moved last month, so the old address is no longer correct."),
    ("SPK_1", "I can see the new address here. I will update the courier now."),
    ("SPK_1", "You will receive a text message with the tracking number before six this evening."),
    ("SPK_2", "Perfect, and could you also send the receipt by email?"),
    ("SPK_1", "Of course. I have sent it to the address on file, and the reference is four eight two one three."),
]


@dataclass
class Fixture:
    """A fixture with its ground truth."""

    original: np.ndarray  # stereo (2, n)
    dialogue_truth: np.ndarray  # mono, exactly the speech that was placed
    background_truth: np.ndarray  # stereo, music + ambience exactly
    sample_rate: int
    segments: list[align_mod.TimedSegment]
    duration_ms: float
    seed: int
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "sample_rate": self.sample_rate,
            "duration_ms": round(self.duration_ms, 1),
            "segments": len(self.segments),
            "speakers": sorted({segment.speaker for segment in self.segments}),
            "seed": self.seed,
            "notes": self.notes,
        }


def _read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as handle:
        channels = handle.getnchannels()
        rate = handle.getframerate()
        width = handle.getsampwidth()
        raw = handle.readframes(handle.getnframes())
    if width == 2:
        data = np.frombuffer(raw, dtype="<i2").astype(np.float64) / 32768.0
    elif width == 4:
        data = np.frombuffer(raw, dtype="<i4").astype(np.float64) / 2147483648.0
    else:  # pragma: no cover - the phase 05 fixtures are 16-bit
        raise ValueError(f"unsupported sample width {width}")
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    return data, rate


def speech_bank(language: str = "en-US") -> list[np.ndarray]:
    """The Phase 05 renders for `language`, as mono float arrays (24 kHz)."""
    directory = SPEECH_DIR / language
    if not directory.exists():  # pragma: no cover - the fixtures are committed
        raise FileNotFoundError(f"no speech fixtures at {directory}; run the Phase 05 evaluation first")
    takes = []
    for path in sorted(directory.glob("*.wav")):
        samples, _ = _read_wav(path)
        takes.append(samples)
    if not takes:  # pragma: no cover
        raise FileNotFoundError(f"no WAV files in {directory}")
    return takes


def _music(seconds: float, sample_rate: int, rng: np.random.Generator) -> np.ndarray:
    """A chord bed, a bass line and a kick: wide stereo, deliberately *not* centre-panned."""
    n = max(1, int(seconds * sample_rate))
    chords = [(220.0, 261.63, 329.63), (196.0, 246.94, 293.66), (174.61, 220.0, 261.63), (196.0, 246.94, 329.63)]
    left = np.zeros(n)
    right = np.zeros(n)
    bar = max(1, int(2.0 * sample_rate))
    for bar_index, start in enumerate(range(0, n, bar)):
        freqs = chords[bar_index % len(chords)]
        stop = min(n, start + bar)
        local = np.arange(stop - start) / sample_rate
        envelope = 0.55 + 0.45 * np.sin(2 * np.pi * 0.25 * local) ** 2
        for freq in freqs:
            phase_l = rng.uniform(0, 2 * np.pi)
            phase_r = rng.uniform(0, 2 * np.pi)
            left[start:stop] += 0.05 * envelope * np.sin(2 * np.pi * (freq + 0.6) * local + phase_l)
            right[start:stop] += 0.05 * envelope * np.sin(2 * np.pi * (freq + 1.1) * local + phase_r)
        left[start:stop] += 0.05 * envelope * np.sin(2 * np.pi * freqs[0] / 2 * local)  # bass
        right[start:stop] += 0.05 * envelope * np.sin(2 * np.pi * freqs[0] / 2 * local + 0.4)
    kick = np.zeros(n)
    for beat in range(int(seconds * 2)):
        start = int(beat * 0.5 * sample_rate)
        length = min(int(0.12 * sample_rate), n - start)
        if length <= 0:
            break
        envelope = np.exp(-np.arange(length) / (0.03 * sample_rate))
        kick[start : start + length] += 0.18 * np.sin(2 * np.pi * 55 * np.arange(length) / sample_rate) * envelope
    return np.stack([left + kick, right + kick])


def _ambience(seconds: float, sample_rate: int, rng: np.random.Generator) -> np.ndarray:
    """Room tone: filtered noise with a slow swell, decorrelated between channels."""
    n = max(1, int(seconds * sample_rate))
    out = []
    for seed_offset in (0.0, 0.7):
        noise = rng.standard_normal(n)
        # One-pole smoothing gives a pink-ish tilt without a filter dependency.
        smoothed = np.copy(noise)
        alpha = 0.06
        for _ in range(2):
            smoothed = _one_pole(smoothed, alpha)
        swell = 0.6 + 0.4 * np.sin(2 * np.pi * 0.05 * np.arange(n) / sample_rate + seed_offset)
        out.append(smoothed * swell)
    stacked = np.stack(out)
    return stacked * (0.05 / max(1e-9, float(np.max(np.abs(stacked)))))


def _one_pole(signal: np.ndarray, alpha: float) -> np.ndarray:
    """y[n] = (1-alpha) y[n-1] + alpha x[n], applied blockwise with a running state."""
    out = np.empty_like(signal)
    state = 0.0
    # A Python loop over 10 M samples is too slow for a long fixture, so the filter runs per 4096-sample
    # block with the state carried across; the difference from a sample loop is far below the noise floor.
    block = 4096
    coefficient = (1.0 - alpha) ** np.arange(block)
    for start in range(0, signal.size, block):
        stop = min(signal.size, start + block)
        local = signal[start:stop]
        decay = coefficient[: local.size]
        # Convolve with the block's own impulse response plus the carried state's decay.
        filtered = np.convolve(local, alpha * np.power(1.0 - alpha, np.arange(local.size)))[: local.size]
        out[start:stop] = filtered + state * decay
        state = out[stop - 1]
    return out


def build(
    *,
    duration_seconds: float = 20.0,
    sample_rate: int = 48000,
    seed: int = 11,
    language: str = "en-US",
    music: bool = True,
    ambience: bool = True,
    speech_gap_ms: float = 260.0,
    overlap_ms: float = 0.0,
    stretch_clips: float = 1.0,
) -> Fixture:
    """Build a fixture: speech placed on a known timeline over a known background.

    `overlap_ms` deliberately overlaps two speakers (to exercise genuine crosstalk handling) and
    `stretch_clips` lengthens the takes by resampling the timeline, which gives the alignment planner
    something to correct and the drift check something to catch.
    """
    rng = np.random.default_rng(seed)
    n = max(sample_rate, int(duration_seconds * sample_rate))
    bank = speech_bank(language)
    dialogue = np.zeros(n)
    segments: list[align_mod.TimedSegment] = []
    position = int(0.4 * sample_rate)
    index = 0
    while position < n - int(0.5 * sample_rate):
        take = bank[index % len(bank)]
        take = spectral.resample(take, 24000, sample_rate)
        speaker, text = SCRIPT[index % len(SCRIPT)]
        if stretch_clips != 1.0:
            take = stretch.time_stretch(take, sample_rate, 1.0 / stretch_clips).samples
        length = min(take.size, n - position)
        dialogue[position : position + length] += take[:length] * 0.85
        start_ms = position * 1000.0 / sample_rate
        end_ms = (position + length) * 1000.0 / sample_rate
        segments.append(
            align_mod.TimedSegment(
                segment_id=len(segments) + 1,
                start_ms=start_ms,
                end_ms=end_ms,
                speaker=speaker,
                clip_ms=end_ms - start_ms,
                text=text,
            )
        )
        position += length + int(speech_gap_ms * sample_rate / 1000.0)
        index += 1
        next_speaker = SCRIPT[index % len(SCRIPT)][0]
        if overlap_ms and index % 3 == 0 and next_speaker != speaker:
            # Pull the next line back so two *different* speakers genuinely overlap, as they do in real
            # dialogue. A speaker overlapping themselves is physically impossible, and injecting it would
            # make the fixture test the wrong thing (the planner would have to shift a line to fix a
            # transcript that could never have existed).
            position = max(0, position - int(overlap_ms * sample_rate / 1000.0))

    background = np.zeros((2, n))
    if music:
        background += _music(n / sample_rate, sample_rate, rng)
    if ambience:
        background += _ambience(n / sample_rate, sample_rate, rng)
    dialogue_peak = float(np.max(np.abs(dialogue)))
    if dialogue_peak > 0:
        dialogue *= 0.85 / dialogue_peak

    original = background + np.stack([dialogue, dialogue])
    peak = float(np.max(np.abs(original)))
    if peak > 0.98:  # keep the fixture itself unclipped; a clipped fixture would mask a real defect
        scale = 0.98 / peak
        original *= scale
        background *= scale
        dialogue *= scale
    return Fixture(
        original=original,
        dialogue_truth=dialogue,
        background_truth=background,
        sample_rate=sample_rate,
        segments=segments,
        duration_ms=n * 1000.0 / sample_rate,
        seed=seed,
        notes=[
            "dialogue is real Kokoro speech from the Phase 05 renders; music and ambience are synthesised",
            "ground truth is exact, so separation SDR is a real measurement — of a fixture, not of a film",
        ],
    )


def takes_from_truth(fixture: Fixture, *, noise_db: float | None = -45.0, seed: int = 5) -> list:
    """Stand-in 'synthesised' takes: the fixture's own speech slices, optionally with added noise.

    The engine under test must not care where a take came from, and using the fixture's speech means the
    alignment test measures placement rather than the voice engine (which Phase 05 already measures).
    """
    from .engine import ClipTake

    rng = np.random.default_rng(seed)
    takes = []
    for segment in fixture.segments:
        start = int(segment.start_ms * fixture.sample_rate / 1000.0)
        stop = int(segment.end_ms * fixture.sample_rate / 1000.0)
        slice_ = fixture.dialogue_truth[start:stop].copy()
        if noise_db is not None and slice_.size:
            rms = float(np.sqrt(np.mean(slice_**2)) + 1e-12)
            sigma = rms * 10.0 ** (noise_db / 20.0)
            slice_ = slice_ + rng.standard_normal(slice_.size) * sigma
        takes.append(ClipTake(segment_id=segment.segment_id, samples=slice_, sample_rate=fixture.sample_rate))
    return takes


__all__ = ["SCRIPT", "SPEECH_DIR", "Fixture", "build", "speech_bank", "takes_from_truth"]
