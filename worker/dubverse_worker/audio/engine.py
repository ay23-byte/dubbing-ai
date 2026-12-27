"""The Phase 06 engine: separation → alignment → mixing → mastering → gates → artefacts.

One call takes what the pipeline already has (the original audio, the timed translations and a synthesised
take per segment) and produces the three deliverables plus a report that either passes the phase's quality
gates or names the one it failed. It is deliberately the only place those pieces are wired together, so a
test can run the whole chain on a fixture and a report can be traced back to one function.

The gates are the point. Each one is a measurement with a threshold, not a checklist:

===================  ==========================================================================
gate                 measurement
===================  ==========================================================================
no_missing_audio     every expected segment is on the timeline, with finite samples and non-zero energy
no_unintended_overlap  no two different speakers overlap unless the source overlapped too
no_cumulative_drift  maximum |drift| against the source timeline is inside the budget
no_clipping          no sample at or beyond full scale in any deliverable
loudness_in_profile  integrated LUFS and true peak inside the selected profile's tolerances
duration_preserved   output length equals the source length exactly
===================  ==========================================================================
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from . import align as align_mod
from . import loudness, png, stretch
from . import master as master_mod
from . import separate as separate_mod
from .spectral import as_mono, db, resample


@dataclass(frozen=True)
class ClipTake:
    """One synthesised take: samples at their own rate, as the voice engine produced them."""

    segment_id: int
    samples: np.ndarray
    sample_rate: int

    def duration_ms(self) -> float:
        return self.samples.size * 1000.0 / self.sample_rate if self.sample_rate else 0.0


@dataclass
class MasterRequest:
    """Everything the engine needs. Paths are written only when `output_dir` is given."""

    project_id: int
    original: np.ndarray
    sample_rate: int
    segments: list[align_mod.TimedSegment]
    takes: list[ClipTake]
    language: str = "en-US"
    profile: str = master_mod.DEFAULT_PROFILE
    original_mode: str = "duck"
    separation: separate_mod.SeparationOptions | None = None
    align_options: align_mod.AlignOptions | None = None
    mix_options: master_mod.MixOptions | None = None
    output_dir: Path | None = None
    source_sha256: str | None = None
    #: Which files to write. A five-minute master as 16-bit WAV is 26 MB, so long-form cases export FLAC
    #: and M4A and skip the WAVs; the samples are identical either way.
    export_formats: tuple[str, ...] = ("wav", "flac", "m4a")


@dataclass
class MasterResult:
    mix: dict
    alignment: align_mod.AlignmentPlan
    separation: separate_mod.SeparationResult
    mastered: np.ndarray
    mastering: dict
    gates: dict
    exports: list[dict]
    waveforms: list[dict]
    report: dict = field(default_factory=dict)


def render_dub(
    takes: list[ClipTake],
    plan: align_mod.AlignmentPlan,
    sample_rate: int,
    *,
    total_samples: int,
) -> tuple[np.ndarray, list[dict]]:
    """Place each take on the timeline at its planned position, stretching only where the plan says to.

    Missing takes leave silence and are reported: a gap in the dub is a defect to be named, never something
    to paper over with another segment's audio.
    """
    track = np.zeros(total_samples)
    by_id = {take.segment_id: take for take in takes}
    detail: list[dict] = []
    for placement in plan.placements:
        take = by_id.get(placement.segment_id)
        if take is None:
            detail.append({"segment_id": placement.segment_id, "placed": False, "reason": "no_take"})
            continue
        samples = as_mono(take.samples)
        if take.sample_rate != sample_rate:
            samples = resample(samples, take.sample_rate, sample_rate)
        start = max(0, placement.start_sample)
        room = max(0, total_samples - start)
        if room <= 0:
            detail.append({"segment_id": placement.segment_id, "placed": False, "reason": "past_timeline_end"})
            continue
        target_length = min(placement.length_samples, room)
        fitted = stretch.fit_to_duration(samples, sample_rate, target_length)
        chunk = fitted.samples[:target_length]
        track[start : start + chunk.size] += chunk
        detail.append(
            {
                "segment_id": placement.segment_id,
                "placed": True,
                "start_ms": round(start * 1000.0 / sample_rate, 1),
                "length_ms": round(chunk.size * 1000.0 / sample_rate, 1),
                "stretch_rate": round(fitted.rate, 4),
                "bounded": fitted.bounded,
                "energy_dbfs": round(db(float(np.sqrt(np.mean(np.square(chunk))))) if chunk.size else -120.0, 2),
            }
        )
    return track, detail


def _clipping(samples: np.ndarray, sample_rate: int) -> dict:
    data = np.asarray(samples, dtype=np.float64)
    hard = int(np.count_nonzero(np.abs(data) >= 1.0))
    near = int(np.count_nonzero(np.abs(data) >= 0.999))
    peak = float(np.max(np.abs(data))) if data.size else 0.0
    return {
        "samples_at_full_scale": hard,
        "samples_near_full_scale": near,
        "sample_peak_dbfs": round(db(peak), 3),
        "true_peak_dbtp": round(loudness.true_peak(data, sample_rate), 3),
        "passed": hard == 0,
    }


def _finite(samples: np.ndarray) -> bool:
    return bool(np.all(np.isfinite(np.asarray(samples, dtype=np.float64))))


def run(request: MasterRequest) -> MasterResult:
    """Execute the whole chain and return everything the report and the caller need."""
    sample_rate = request.sample_rate
    original = np.asarray(request.original, dtype=np.float64)
    source_length = as_mono(original).size

    separation = separate_mod.separate(original, sample_rate, request.separation)
    separation_dict = separation.as_dict()

    durations = {take.segment_id: take.duration_ms() for take in request.takes}
    timed = [
        align_mod.TimedSegment(
            segment_id=segment.segment_id,
            start_ms=segment.start_ms,
            end_ms=segment.end_ms,
            speaker=segment.speaker,
            clip_ms=durations.get(segment.segment_id, segment.clip_ms),
            text=segment.text,
        )
        for segment in request.segments
    ]
    options = request.align_options or align_mod.AlignOptions(language=request.language)
    if options.language != request.language:
        options = align_mod.AlignOptions(**{**options.__dict__, "language": request.language})
    plan = align_mod.plan(timed, sample_rate, options, source_duration_ms=source_length * 1000.0 / sample_rate)

    dub_track, placed = render_dub(request.takes, plan, sample_rate, total_samples=source_length)

    mix_options = request.mix_options or master_mod.MixOptions(
        profile=request.profile, original_mode=request.original_mode
    )
    mix_result = master_mod.mix(
        dub_track,
        separation.background,
        sample_rate,
        mix_options,
        duration_samples=source_length,
    )
    profile = mix_options.resolved()
    mastered, mastering = master_mod.master(mix_result["mixed"], sample_rate, profile)
    # The stems are deliverables too, so they get the same true-peak ceiling as the mix. The pre-master sum
    # is allowed to overshoot (it is an intermediate), and is reported separately rather than gated.
    for stem in ("dubbed_only", "background_only"):
        limited, stats = loudness.limiter(mix_result[stem], sample_rate, ceiling_dbtp=profile.true_peak_dbtp)
        mix_result[stem] = limited
        mix_result["stats"].setdefault("stem_limiters", {})[stem] = stats

    overlap = align_mod.overlap_report(plan)
    drift = align_mod.drift_summary(plan, options)
    clipping = {
        name: _clipping(mix_result[name], sample_rate)
        for name in ("dubbed_only", "background_only", "mixed")
    }
    clipping["mastered"] = _clipping(mastered, sample_rate)
    delivered = {name: clipping[name] for name in ("dubbed_only", "background_only", "mastered")}
    placed_ok = [entry for entry in placed if entry.get("placed")]
    missing = [
        {"segment_id": entry["segment_id"], "reason": entry.get("reason")}
        for entry in placed
        if not entry.get("placed")
    ]
    expected = len([s for s in request.segments])
    silence = [e["segment_id"] for e in placed_ok if e.get("energy_dbfs", -120.0) <= -80.0]
    gates = {
        "no_missing_audio": {
            "passed": len(placed_ok) == expected and not missing and not silence and _finite(mastered),
            "placed": len(placed_ok),
            "expected": expected,
            "missing": missing,
            "silent_segments": silence,
            "finite": _finite(mastered),
        },
        "no_unintended_overlap": {"passed": overlap["passed"], "detail": overlap},
        "no_cumulative_drift": {"passed": drift["passed"], "detail": drift},
        "no_clipping": {
            "passed": all(entry["passed"] for entry in delivered.values()),
            "detail": {
                "delivered": delivered,
                "pre_master_sum": {
                    **clipping["mixed"],
                    "note": "intermediate sum before mastering; allowed to exceed full scale",
                },
            },
        },
        "loudness_in_profile": {
            "passed": bool(mastering["within_profile"]),
            "detail": {
                "profile": profile.name,
                "measured": mastering["measured"],
                "target_lufs": profile.target_lufs,
                "true_peak_ceiling": profile.true_peak_dbtp,
                "loudness_error_lu": mastering["loudness_error_lu"],
                "peak_error_db": mastering["peak_error_db"],
            },
        },
        "duration_preserved": {
            "passed": as_mono(mastered).size == source_length,
            "expected_samples": int(source_length),
            "actual_samples": int(as_mono(mastered).size),
        },
    }

    stem_spread = master_mod.measure_spread(
        [(f"segment:{entry['segment_id']}", by_id_chunk(request.takes, entry, sample_rate))
         for entry in placed_ok],
        sample_rate,
    )

    exports: list[dict] = []
    waveforms: list[dict] = []
    if request.output_dir is not None:
        output = Path(request.output_dir)
        output.mkdir(parents=True, exist_ok=True)
        formats = tuple(dict.fromkeys(f.lower() for f in request.export_formats))
        for fmt in formats:
            try:
                if fmt in ("wav", "flac"):
                    exports.append(
                        master_mod.export(
                            mix_result["dubbed_only"], output / f"dubbed_only.{fmt}", sample_rate, fmt=fmt
                        )
                    )
                    exports.append(
                        master_mod.export(
                            mix_result["background_only"],
                            output / f"background_only.{fmt}",
                            sample_rate,
                            fmt=fmt,
                        )
                    )
                exports.append(master_mod.export(mastered, output / f"mixed_mastered.{fmt}", sample_rate, fmt=fmt))
            except Exception as error:  # pragma: no cover - depends on the PyAV build
                exports.append({"format": fmt, "error": str(error)})
        regions = [
            (p.start_sample * 1000.0 / sample_rate, p.end_sample * 1000.0 / sample_rate) for p in plan.placements
        ]
        waveforms.append(
            png.write_waveform_png(output / "waveform_mixed.png", mastered, sample_rate, regions=regions)
        )
        waveforms.append(
            png.write_waveform_png(output / "waveform_dubbed_only.png", mix_result["dubbed_only"], sample_rate)
        )
        waveforms.append(
            png.write_waveform_png(
                output / "waveform_background.png", separation.background, sample_rate, regions=regions
            )
        )
        waveforms.append(png.write_waveform_png(output / "waveform_original.png", original, sample_rate))

    report = {
        "engine": "phase06-mastering",
        "project_id": request.project_id,
        "language": request.language,
        "profile": profile.as_dict(),
        "source": {
            "sample_rate": sample_rate,
            "samples": int(source_length),
            "duration_ms": round(source_length * 1000.0 / sample_rate, 1),
            "sha256": request.source_sha256 or hashlib.sha256(original.tobytes()).hexdigest(),
            "peak_dbfs": round(db(float(np.max(np.abs(original))) if original.size else 0.0), 2),
        },
        "separation": separation_dict,
        "alignment": plan.as_dict(),
        "placement": placed,
        "mix": mix_result["stats"],
        "mastering": mastering,
        "level_consistency": stem_spread,
        "gates": {name: {"passed": bool(gate["passed"])} for name, gate in gates.items()},
        "gate_detail": gates,
        "exports": exports,
        "waveforms": waveforms,
        "limitations": _limitations(separation_dict, stem_spread),
    }
    report["passed"] = all(gate["passed"] for gate in gates.values())
    return MasterResult(
        mix=mix_result,
        alignment=plan,
        separation=separation,
        mastered=mastered,
        mastering=mastering,
        gates=gates,
        exports=exports,
        waveforms=waveforms,
        report=report,
    )


def by_id_chunk(takes: list[ClipTake], entry: dict, sample_rate: int) -> np.ndarray:
    """The placed audio for one segment, re-derived for per-stem level measurement."""
    for take in takes:
        if take.segment_id == entry["segment_id"]:
            samples = as_mono(take.samples)
            if take.sample_rate != sample_rate:
                samples = resample(samples, take.sample_rate, sample_rate)
            return samples
    return np.zeros(1)


def _limitations(separation: dict, spread: dict) -> list[str]:
    notes = []
    provider = separation.get("provider")
    if provider == "spectral-mask-v1":
        notes.append(
            "separation uses the in-repo spectral mask, not Demucs: Demucs weights are research-only and "
            "Spleeter's are unreachable here (see SEPARATION_PROVIDERS)"
        )
    artifacts = separation.get("artifacts", {})
    for flag in artifacts.get("flags", []):
        notes.append(f"separation artifact detected: {flag}")
    if not artifacts.get("executed", True):
        notes.append("separation artifacts were not measured for this run")
    if spread.get("measured", 0) >= 2 and not spread.get("consistent", True):
        notes.append(f"level spread across segments is {spread.get('spread_lu')} LU (over 3 LU is audible)")
    return notes


__all__ = ["ClipTake", "MasterRequest", "MasterResult", "by_id_chunk", "render_dub", "run"]
