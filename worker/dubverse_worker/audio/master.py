"""Mixing and mastering: ducking, conservative noise reduction, loudness targets and the export formats.

The mix is where a dub stops sounding like a technical demo. Three things have to be true at once, and they
pull against each other:

* the new voice must be intelligible over music that was written to sit *under* the original voice;
* the music must not disappear — a listener should hear the same song, not a karaoke track;
* the result must arrive at a platform's loudness and true-peak target, on every speaker and every segment.

Ducking solves the first two together: the bed is attenuated by a smoothed envelope of the *dialogue*, so it
gets out of the way exactly when someone speaks and comes back in the gaps. Noise reduction is applied to
the bed only, conservatively, because aggressive gating of a music bed is audible as breathing; the amount
is a profile parameter and the applied reduction is reported.

Mastering is a profile, not an opinion: a target integrated loudness, a true-peak ceiling, and tolerances
the quality gate checks. `PROFILES` records where each number comes from, and the numbers are the published
platform/standard values, not guesses.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import loudness
from .spectral import EPS, as_mono, db, istft, moving_median, split_channels, stft


@dataclass(frozen=True)
class MasteringProfile:
    """A delivery target. Every export names one, and the gate checks against it."""

    name: str
    target_lufs: float
    true_peak_dbtp: float
    loudness_tolerance_lu: float
    peak_tolerance_db: float
    duck_depth_db: float
    duck_attack_ms: float
    duck_release_ms: float
    dialogue_gain_db: float
    noise_reduction: float
    description: str
    source: str

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "target_lufs": self.target_lufs,
            "true_peak_dbtp": self.true_peak_dbtp,
            "loudness_tolerance_lu": self.loudness_tolerance_lu,
            "peak_tolerance_db": self.peak_tolerance_db,
            "duck_depth_db": self.duck_depth_db,
            "dialogue_gain_db": self.dialogue_gain_db,
            "noise_reduction": self.noise_reduction,
            "description": self.description,
            "source": self.source,
        }


#: Published delivery targets. Sources: YouTube's published normalisation target (-14 LUFS), EBU R128
#: (-23 LUFS / -1 dBTP, with the ±0.5 LU tolerance the recommendation states for programme loudness),
#: common podcast deliverable (-16 LUFS), cinema dialogue norm (-27 LKFS per ATSC A/85, carried here as
#: LUFS with a -2 dBTP ceiling because a theatrical master leaves more headroom).
PROFILES: dict[str, MasteringProfile] = {
    "youtube": MasteringProfile(
        name="youtube",
        target_lufs=-14.0,
        true_peak_dbtp=-1.0,
        loudness_tolerance_lu=1.0,
        peak_tolerance_db=0.5,
        duck_depth_db=-9.0,
        duck_attack_ms=60.0,
        duck_release_ms=320.0,
        dialogue_gain_db=2.0,
        noise_reduction=0.25,
        description="Streaming/YouTube deliverable: -14 LUFS integrated, -1 dBTP ceiling",
        source="YouTube loudness normalisation (public documentation), 2026-12-26",
    ),
    "broadcast_ebu": MasteringProfile(
        name="broadcast_ebu",
        target_lufs=-23.0,
        true_peak_dbtp=-1.0,
        loudness_tolerance_lu=0.5,
        peak_tolerance_db=0.3,
        duck_depth_db=-7.0,
        duck_attack_ms=80.0,
        duck_release_ms=400.0,
        dialogue_gain_db=1.0,
        noise_reduction=0.2,
        description="EBU R128 broadcast master: -23 LUFS, -1 dBTP, ±0.5 LU",
        source="EBU R128-2023 programme loudness and true-peak level",
    ),
    "podcast": MasteringProfile(
        name="podcast",
        target_lufs=-16.0,
        true_peak_dbtp=-1.0,
        loudness_tolerance_lu=1.0,
        peak_tolerance_db=0.5,
        duck_depth_db=-12.0,
        duck_attack_ms=40.0,
        duck_release_ms=250.0,
        dialogue_gain_db=2.5,
        noise_reduction=0.3,
        description="Podcast/spoken-word deliverable: -16 LUFS, -1 dBTP",
        source="Apple Podcasts / common spoken-word deliverable, 2026-12-26",
    ),
    "cinema": MasteringProfile(
        name="cinema",
        target_lufs=-27.0,
        true_peak_dbtp=-2.0,
        loudness_tolerance_lu=2.0,
        peak_tolerance_db=0.5,
        duck_depth_db=-6.0,
        duck_attack_ms=100.0,
        duck_release_ms=500.0,
        dialogue_gain_db=3.0,
        noise_reduction=0.15,
        description="Dialogue-norm theatrical master: -27 LUFS, -2 dBTP, wider tolerance",
        source="ATSC A/85 dialogue norm (-27 LKFS) carried as LUFS",
    ),
}

DEFAULT_PROFILE = "youtube"


@dataclass(frozen=True)
class MixOptions:
    """What goes into the mix besides the two stems."""

    profile: str = DEFAULT_PROFILE
    #: `replace` keeps only the separated bed (ambience) under the dub, `duck` keeps the original audio and
    #: ducks it, `blend` keeps the original at a fixed attenuation, `keep` leaves the original untouched.
    original_mode: str = "duck"
    #: Bed level relative to the dub in `replace` mode, dB. -18 keeps a room audible without competing.
    ambience_level_db: float = -18.0
    #: Applied in `blend` mode.
    original_attenuation_db: float = -12.0
    #: Conservative spectral noise reduction on the bed, 0..1 (profile default overwritten when set).
    noise_reduction: float | None = None
    #: Extra gain on the dub after loudness matching, so the voice sits above the bed.
    dialogue_gain_db: float | None = None
    sample_rate: int = 48000

    def resolved(self) -> MasteringProfile:
        return PROFILES.get(self.profile, PROFILES[DEFAULT_PROFILE])


ORIGINAL_MODES = ("replace", "duck", "blend", "keep")


def noise_reduce(
    samples: np.ndarray,
    sample_rate: int,
    amount: float,
    *,
    n_fft: int = 1024,
    hop: int = 256,
) -> tuple[np.ndarray, dict]:
    """Spectral-subtraction-style gating with a percentile noise estimate and a bounded gain.

    Conservative by construction: the noise profile is the 15th percentile of each bin over time (a bed's
    room floor, not its music), the gain never drops below `1 - amount` entirely, and the gain curve is
    smoothed across three frames so the result does not "breathe" between syllables. Report the amount of
    energy removed so a listener can be told what was done in their name.
    """
    amount = float(np.clip(amount, 0.0, 0.9))
    x = np.asarray(samples, dtype=np.float64)
    if amount <= 1e-6 or x.size < n_fft:
        return np.array(x, copy=True), {"amount": 0.0, "applied": False, "energy_change_db": 0.0}
    stereo = x.ndim == 2
    channels = [x[0], x[1]] if stereo and x.shape[0] == 2 else ([x[:, 0], x[:, 1]] if stereo else [x])
    def reduce_block(channel: np.ndarray) -> np.ndarray:
        spec = stft(channel, n_fft=n_fft, hop=hop)
        magnitude = np.abs(spec)
        noise = np.percentile(magnitude, 15, axis=0)[None, :]
        snr = (magnitude**2) / (noise**2 + EPS)
        gain = 1.0 - amount * np.clip(1.0 / np.maximum(snr, 1.0), 0.0, 1.0)
        gain = moving_median(gain, 3, axis=0)
        np.clip(gain, 1.0 - amount, 1.0, out=gain)
        spec *= gain
        return istft(spec, n_fft=n_fft, hop=hop, length=channel.size)

    # Bound the largest time-frequency matrix, regardless of programme length. Estimate the
    # room floor locally (8-second windows), overlapping adjacent estimates to avoid gain seams.
    # Align the block stride to the STFT grid; use linear complementary weights so a constant
    # signal is not amplified. Short clips retain the original whole-clip operation.
    window = max(4 * n_fft, (8 * sample_rate // hop) * hop)
    overlap = max(n_fft, (sample_rate // 4 // hop) * hop)
    overlap = min(overlap, window // 4)
    stride = window - overlap
    processed = []
    for channel in channels:
        if channel.size <= window:
            processed.append(reduce_block(channel))
            continue
        output = np.empty_like(channel)
        for start in range(0, channel.size, stride):
            end = min(start + window, channel.size)
            block_out = reduce_block(channel[start:end])
            if start:
                n = min(overlap, block_out.size)
                ramp = np.linspace(0.0, 1.0, n)
                output[start:start+n] = output[start:start+n] * (1.0 - ramp) + block_out[:n] * ramp
                output[start+n:end] = block_out[n:]
            else:
                output[:end] = block_out
            if end == channel.size:
                break
        processed.append(output)
    out = np.stack(processed) if stereo else processed[0]
    change = db(float(np.sqrt(np.mean(np.square(as_mono(out))))) + EPS) - db(
        float(np.sqrt(np.mean(np.square(as_mono(x))))) + EPS
    )
    return out, {"amount": round(amount, 3), "applied": True, "energy_change_db": round(change, 2),
                 "window_seconds": round(window / sample_rate, 3)}


def duck_gain(
    dialogue: np.ndarray,
    sample_rate: int,
    *,
    depth_db: float,
    attack_ms: float,
    release_ms: float,
    threshold_dbfs: float = -38.0,
) -> tuple[np.ndarray, dict]:
    """Per-sample ducking gain for the bed, driven by the dialogue envelope.

    The envelope is measured in 10 ms frames, converted to dB, mapped through a soft knee below
    `threshold_dbfs`, then smoothed with separate attack and release one-poles — fast in, slow out, so the
    music drops before the voice arrives and comes back after it leaves rather than pumping between words.
    """
    voice = as_mono(dialogue)
    if voice.size == 0:
        return np.ones(1), {"ducking": False, "active_ratio": 0.0, "depth_db": depth_db}
    frame = max(1, int(0.01 * sample_rate))
    count = voice.size // frame
    frames = voice[: count * frame].reshape(count, frame)
    envelope = np.sqrt(np.mean(np.square(frames), axis=1) + EPS)
    if voice.size % frame:
        tail = np.sqrt(np.mean(np.square(voice[count * frame:])) + EPS)
        envelope = np.append(envelope, tail)
    envelope_db = 20.0 * np.log10(np.maximum(envelope, 1e-6))
    # Soft knee: full depth 12 dB above the threshold, no ducking 12 dB below it.
    knee = np.clip((envelope_db - (threshold_dbfs - 12.0)) / 24.0, 0.0, 1.0)
    target = 10.0 ** (depth_db * knee / 20.0)
    attack = math.exp(-1.0 / max(1.0, sample_rate * attack_ms / 1000.0 / frame))
    release = math.exp(-1.0 / max(1.0, sample_rate * release_ms / 1000.0 / frame))
    smoothed = np.empty_like(target)
    state = 1.0
    for i in range(target.size):
        coefficient = attack if target[i] < state else release
        state = target[i] + (state - target[i]) * coefficient
        smoothed[i] = state
    per_sample = np.repeat(smoothed, frame)
    if per_sample.size < voice.size:
        per_sample = np.pad(per_sample, (0, voice.size - per_sample.size), mode="edge")
    else:
        per_sample = per_sample[: voice.size]
    return per_sample, {
        "ducking": True,
        "depth_db": depth_db,
        "active_ratio": round(float(np.mean(smoothed < 0.99)), 4),
        "min_gain_db": round(db(float(np.min(smoothed))), 2),
    }


def _align_lengths(*signals: np.ndarray, length: int) -> list[np.ndarray]:
    out = []
    for signal in signals:
        if signal.size < length:
            out.append(np.pad(signal, (0, length - signal.size)))
        else:
            out.append(signal[:length])
    return out


def mix(
    dialogue: np.ndarray,
    background: np.ndarray,
    sample_rate: int,
    options: MixOptions | None = None,
    *,
    duration_samples: int | None = None,
) -> dict:
    """Build the three deliverables: dubbed-only, background-only and mixed (mastered).

    Returns the signals and a report of every decision (duck depth actually applied, noise reduction
    energy change, per-stem and final loudness). Nothing is normalised twice: the stems are measured, mixed
    at the requested balance, and only the *mixed* deliverable is driven to the profile target.
    """
    options = options or MixOptions()
    profile = options.resolved()
    if options.original_mode not in ORIGINAL_MODES:
        raise ValueError(f"unknown original_mode {options.original_mode!r}")
    voice = np.asarray(dialogue, dtype=np.float64)
    bed = np.asarray(background, dtype=np.float64)
    voice_mono = as_mono(voice)
    bed_left, bed_right = split_channels(bed)
    if bed_left.size != bed_right.size:  # pragma: no cover - split_channels guarantees equal lengths
        raise ValueError("background channels disagree in length")
    length = duration_samples or max(voice_mono.size, bed_left.size)
    voice_mono = _align_lengths(voice_mono, length=length)[0]
    bed_left, bed_right = _align_lengths(bed_left, bed_right, length=length)

    duck_stats = {"ducking": False}
    if options.original_mode == "duck" and np.any(voice_mono):
        gain, duck_stats = duck_gain(
            voice_mono,
            sample_rate,
            depth_db=profile.duck_depth_db,
            attack_ms=profile.duck_attack_ms,
            release_ms=profile.duck_release_ms,
        )
        gain = _align_lengths(gain, length=length)[0]
        bed_left, bed_right = bed_left * gain, bed_right * gain
    elif options.original_mode == "blend":
        scale = 10.0 ** (options.original_attenuation_db / 20.0)
        bed_left, bed_right = bed_left * scale, bed_right * scale
        duck_stats = {"ducking": False, "blend_db": options.original_attenuation_db}
    elif options.original_mode == "replace":
        scale = 10.0 ** (options.ambience_level_db / 20.0)
        bed_left, bed_right = bed_left * scale, bed_right * scale
        duck_stats = {"ducking": False, "ambience_level_db": options.ambience_level_db}
    elif options.original_mode == "keep":
        duck_stats = {"ducking": False, "mode": "keep"}

    reduction = options.noise_reduction if options.noise_reduction is not None else profile.noise_reduction
    bed_left, nr_left = noise_reduce(bed_left, sample_rate, reduction)
    bed_right, nr_right = noise_reduce(bed_right, sample_rate, reduction)

    dialogue_gain = options.dialogue_gain_db if options.dialogue_gain_db is not None else profile.dialogue_gain_db
    voice_gained = voice_mono * 10.0 ** (dialogue_gain / 20.0)

    background_only = np.stack([bed_left, bed_right])
    mixed = np.stack([bed_left + voice_gained, bed_right + voice_gained])
    dubbed_only = voice_gained

    stats = {
        "profile": profile.as_dict(),
        "original_mode": options.original_mode,
        "ducking": duck_stats,
        "noise_reduction": {
            "requested": reduction,
            "applied": nr_left.get("applied", False),
            "energy_change_db": nr_left.get("energy_change_db", 0.0),
        },
        "dialogue_gain_db": dialogue_gain,
        "length_ms": round(length * 1000.0 / sample_rate, 1),
        "stems": {
            "dialogue": loudness.measure(voice_mono, sample_rate).as_dict(),
            "background": loudness.measure(background_only, sample_rate).as_dict(),
            "mixed_pre_master": loudness.measure(mixed, sample_rate).as_dict(),
        },
    }
    return {
        "dubbed_only": dubbed_only,
        "background_only": background_only,
        "mixed": mixed,
        "stats": stats,
        "sample_rate": sample_rate,
    }


def master(mixed: np.ndarray, sample_rate: int, profile: MasteringProfile) -> tuple[np.ndarray, dict]:
    """Drive the mix to the profile's loudness and true-peak targets."""
    # Four passes, not two: on high-crest material (two alternating voices, short utterances) the limiter
    # costs more loudness than one gain-then-limit step recovers, and two passes left real masters ~1.2 LU
    # below target — outside the profile the file claims to hit (Phase 11 finding, fixed here).
    out, normalisation = loudness.normalise_to(
        mixed,
        sample_rate,
        target_lufs=profile.target_lufs,
        ceiling_dbtp=profile.true_peak_dbtp,
        passes=4,
    )
    # Inter-sample overshoot can appear when a 48 kHz master is resampled by the platform; a final
    # true-peak check on the deliverable itself is the only trustworthy verification.
    peak = loudness.true_peak(out, sample_rate)
    if peak > profile.true_peak_dbtp:
        out = out * 10.0 ** ((profile.true_peak_dbtp - peak) / 20.0)
        # Scaling for the peak moves the loudness; bring it back before measuring the deliverable, or the
        # gate would be measuring a file that no longer matches the number reported.
        out, _ = loudness.normalise_to(
            out,
            sample_rate,
            target_lufs=profile.target_lufs,
            ceiling_dbtp=profile.true_peak_dbtp,
            passes=2,
        )
    measurement = loudness.measure(out, sample_rate)
    return out, {
        "profile": profile.name,
        "normalisation": normalisation,
        "measured": measurement.as_dict(),
        "loudness_error_lu": round(measurement.integrated_lufs - profile.target_lufs, 3),
        "peak_error_db": round(measurement.true_peak_dbtp - profile.true_peak_dbtp, 3),
        "within_profile": (
            abs(measurement.integrated_lufs - profile.target_lufs) <= profile.loudness_tolerance_lu
            and measurement.true_peak_dbtp <= profile.true_peak_dbtp + profile.peak_tolerance_db
        ),
    }


def measure_spread(stems: list[tuple[str, np.ndarray]], sample_rate: int) -> dict:
    """Consistency of level across speakers/segments: the spread of short-term loudness, in LU."""
    levels = []
    detail = []
    for label, signal in stems:
        if np.size(signal) < sample_rate // 2:
            continue
        value = loudness.integrated_loudness(signal, sample_rate)[0]
        levels.append(value)
        detail.append({"label": label, "lufs": round(value, 2)})
    if len(levels) < 2:
        return {"spread_lu": 0.0, "measured": len(levels), "detail": detail, "consistent": True}
    spread = float(max(levels) - min(levels))
    return {
        "spread_lu": round(spread, 2),
        "measured": len(levels),
        "detail": detail,
        "consistent": spread <= 3.0,
        "note": "spread of integrated loudness across stems; >3 LU means one speaker is audibly hotter",
    }


EXPORT_FORMATS = ("wav", "flac", "m4a")


def export(
    samples: np.ndarray,
    path: str | Path,
    sample_rate: int,
    *,
    fmt: str | None = None,
    bit_depth: int = 16,
    bit_rate: int = 192_000,
) -> dict:
    """Write a deliverable. WAV/FLAC by hand, M4A (AAC) through PyAV, which is already a worker dependency.

    Everything is clipped at the file boundary rather than wrapped: a float master can legally exceed ±1.0
    and a 16-bit file cannot, so the export reports whether it had to clamp (it should never happen if the
    profile's true-peak ceiling was respected, and a non-zero count is a defect, not a detail).
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fmt = (fmt or target.suffix.lstrip(".") or "wav").lower()
    if fmt not in EXPORT_FORMATS:
        raise ValueError(f"unsupported export format {fmt!r}")
    mono_or_stereo = np.asarray(samples, dtype=np.float64)
    channels = 2 if mono_or_stereo.ndim == 2 and 2 in mono_or_stereo.shape else 1
    frames = mono_or_stereo.shape[-1] if mono_or_stereo.ndim == 2 else mono_or_stereo.size
    frame_view = mono_or_stereo if mono_or_stereo.ndim == 2 else mono_or_stereo[None, :]
    if frame_view.shape[0] != channels and channels == 2:
        frame_view = frame_view.T
    clamped = int(np.count_nonzero(np.abs(frame_view) > 1.0))
    clipped = np.clip(frame_view, -1.0, 1.0)
    interleaved = clipped.T.reshape(-1) if channels == 2 else clipped.reshape(-1)

    if fmt == "wav":
        import struct

        with target.open("wb") as handle:
            data = interleaved
            if bit_depth == 16:
                payload = (np.clip(data, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
                audio_format, bits = 1, 16
            else:
                payload = data.astype("<f4").tobytes()
                audio_format, bits = 3, 32
            header = b"RIFF" + struct.pack("<I", 36 + len(payload)) + b"WAVEfmt "
            header += struct.pack("<IHHIIHH", 16, audio_format, channels, sample_rate,
                                  sample_rate * channels * bits // 8, channels * bits // 8, bits)
            header += b"data" + struct.pack("<I", len(payload))
            handle.write(header + payload)
    elif fmt in ("flac", "m4a"):
        import av

        layout = "stereo" if channels == 2 else "mono"
        if fmt == "flac":
            # FLAC in PyAV wants packed integer samples: shape (1, frames * channels), interleaved.
            packed = (np.clip(frame_view, -1.0, 1.0) * 32767.0).astype("<i2")
            interleaved_packed = packed.T.reshape(1, -1) if channels == 2 else packed.reshape(1, -1)
            audio = av.AudioFrame.from_ndarray(np.ascontiguousarray(interleaved_packed), format="s16", layout=layout)
            audio.sample_rate = sample_rate
            with av.open(str(target), mode="w", format="flac") as container:
                stream = container.add_stream("flac", rate=sample_rate)
                stream.layout = layout
                for packet in stream.encode(audio):
                    container.mux(packet)
                for packet in stream.encode(None):
                    container.mux(packet)
        else:
            # AAC wants float planar: shape (channels, frames).
            planar = np.ascontiguousarray(np.clip(frame_view, -1.0, 1.0).astype(np.float32))
            audio = av.AudioFrame.from_ndarray(planar, format="fltp", layout=layout)
            audio.sample_rate = sample_rate
            with av.open(str(target), mode="w", format="mp4") as container:
                stream = container.add_stream("aac", rate=sample_rate, layout=layout)
                stream.bit_rate = bit_rate
                for packet in stream.encode(audio):
                    container.mux(packet)
                for packet in stream.encode(None):
                    container.mux(packet)
    return {
        "format": fmt,
        "path": str(target),
        "sample_rate": sample_rate,
        "channels": channels,
        "frames": int(frames),
        "duration_ms": round(frames * 1000.0 / sample_rate, 1),
        "bytes": target.stat().st_size if target.exists() else 0,
        "clamped_samples": clamped,
        "bit_depth": bit_depth if fmt == "wav" else None,
    }


__all__ = [
    "DEFAULT_PROFILE",
    "EXPORT_FORMATS",
    "ORIGINAL_MODES",
    "PROFILES",
    "MasteringProfile",
    "MixOptions",
    "duck_gain",
    "export",
    "master",
    "measure_spread",
    "mix",
    "noise_reduce",
]
