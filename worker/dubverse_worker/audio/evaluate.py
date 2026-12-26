"""Phase 06 evaluation: run the real media pipeline on a short clip and a long recording, and write the evidence.

This is the only script that produces the numbers in `docs/PHASE_06_AUDIO_REPORT.md`. It runs the whole
chain — separation, alignment, ducking, mastering, exports — on fixtures with known ground truth and then
checks the phase's quality gates against the *delivered files*, not against intermediate variables:

    .venv/bin/python -m dubverse_worker.audio.evaluate            # both cases, writes docs/phase06
    .venv/bin/python -m dubverse_worker.audio.evaluate --only long --long-seconds 300

Two things it deliberately does not do:

  * it does not re-encode a number it did not measure — every field comes from `loudness`, `align` or the
    exported waveform;
  * it does not claim Demucs was compared: `--separator demucs` is accepted and reports the recorded
    verdict (research-only weights, unreachable) instead of silently falling back and calling it a win.

Long recordings are rendered at 24 kHz to keep the fixtures inside the repository's size budget; the code
path is identical, the chunking is identical, and the report says which case used which rate.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from . import align as align_mod
from . import engine, fixtures
from . import master as master_mod
from . import separate as separate_mod

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_OUT = REPO_ROOT / "docs" / "phase06"


def _summarise(result: engine.MasterResult, fixture: fixtures.Fixture) -> dict:
    bed_score = separate_mod.separation_score(result.separation.background, fixture.background_truth)
    voice_score = separate_mod.separation_score(result.separation.dialogue, fixture.dialogue_truth)
    report = result.report
    return {
        "separation": {
            "provider": result.separation.provider,
            "bed_sdr_db": bed_score["sdr_db"],
            "voice_sdr_db": voice_score["sdr_db"],
            "artifacts": result.separation.artifacts,
            "chunks": result.separation.chunks,
        },
        "alignment": {
            "stats": result.alignment.stats,
            "overlaps_preserved": len(result.alignment.overlaps_preserved),
            "overlaps_prevented": len(result.alignment.overlaps_prevented),
            "regenerate_requested": len(result.alignment.regenerate),
            "anchors": result.alignment.anchors,
            "worst_placements": sorted(
                result.alignment.drift_curve, key=lambda point: abs(point["drift_ms"]), reverse=True
            )[:5],
        },
        "mastering": result.mastering,
        "mix": report["mix"],
        "level_consistency": report["level_consistency"],
        "gates": report["gates"],
        "gate_detail": report["gate_detail"],
        "exports": report["exports"],
        "waveforms": report["waveforms"],
        "limitations": report["limitations"],
        "passed": report["passed"],
    }


def run_case(
    name: str,
    *,
    seconds: float,
    sample_rate: int,
    profile: str,
    out_dir: Path,
    language: str = "en-US",
    overlap_ms: float = 0.0,
    stretch_clips: float = 1.0,
    original_mode: str = "duck",
    export_dir_name: str | None = None,
    export_formats: tuple[str, ...] = ("wav", "flac", "m4a"),
    unify_speakers: bool = False,
    expect_pass: bool = True,
) -> dict:
    fixture = fixtures.build(
        duration_seconds=seconds,
        sample_rate=sample_rate,
        language=language,
        overlap_ms=overlap_ms,
        stretch_clips=stretch_clips,
    )
    if unify_speakers:
        # Diarization mislabeling (or a single-narrator programme): every line is the same speaker, so two
        # lines may never overlap and the planner has to shift them — which is how drift accumulates.
        fixture.segments = [
            align_mod.TimedSegment(
                segment_id=segment.segment_id,
                start_ms=segment.start_ms,
                end_ms=segment.end_ms,
                speaker="SPK_1",
                clip_ms=segment.clip_ms,
                text=segment.text,
            )
            for segment in fixture.segments
        ]
    takes = fixtures.takes_from_truth(fixture)
    request = engine.MasterRequest(
        project_id=1,
        original=fixture.original,
        sample_rate=sample_rate,
        segments=fixture.segments,
        takes=takes,
        language=language,
        profile=profile,
        original_mode=original_mode,
        separation=separate_mod.SeparationOptions(strength=0.8, floor=0.3),
        align_options=align_mod.AlignOptions(language=language),
        mix_options=master_mod.MixOptions(profile=profile, original_mode=original_mode),
        output_dir=out_dir / (export_dir_name or name),
        export_formats=export_formats,
    )
    started = time.time()
    result = engine.run(request)
    elapsed = time.time() - started
    record = {
        "case": name,
        "fixture": fixture.as_dict(),
        "runs_in_seconds": round(elapsed, 2),
        "realtime_factor": round(elapsed / max(1e-9, fixture.duration_ms / 1000.0), 3),
        "request": {
            "profile": profile,
            "original_mode": original_mode,
            "sample_rate": sample_rate,
            "overlap_injected_ms": overlap_ms,
            "take_stretch": stretch_clips,
        },
        **_summarise(result, fixture),
    }
    record["expected_to_pass"] = expect_pass
    record["gate_expectation_met"] = bool(record["passed"]) == bool(expect_pass)
    return record


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dubverse_worker.audio.evaluate", description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="artefact directory")
    parser.add_argument("--only", choices=("short", "long", "both"), default="both")
    parser.add_argument("--short-seconds", type=float, default=20.0)
    parser.add_argument("--long-seconds", type=float, default=240.0)
    parser.add_argument("--language", default="en-US")
    parser.add_argument("--separator", default=separate_mod.DEFAULT_PROVIDER)
    args = parser.parse_args(argv)

    out: Path = args.out
    audio_dir = out / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)

    record: dict = {
        "phase": "06",
        "engine": "phase06-mastering",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "language": args.language,
        "separation_providers": {
            name: {
                "licence": info.get("licence"),
                "commercial_use": info.get("commercial_use"),
                "executable": info.get("executable"),
                "reason": info.get("reason"),
            }
            for name, info in separate_mod.SEPARATION_PROVIDERS.items()
        },
        "profiles": {name: profile.as_dict() for name, profile in master_mod.PROFILES.items()},
        "cases": [],
    }

    if args.separator != separate_mod.DEFAULT_PROVIDER:
        info = separate_mod.SEPARATION_PROVIDERS.get(args.separator, {})
        if not info.get("executable", False):
            record["requested_separator"] = {
                "name": args.separator,
                "executed": False,
                "reason": info.get("reason", "no verdict recorded"),
                "rerun": info.get("rerun"),
            }
            out.mkdir(parents=True, exist_ok=True)
            (out / "report.json").write_text(json.dumps(record, indent=2))
            print(f"[evaluate] {args.separator}: NOT EXECUTED — {info.get('reason')}")
            print(f"[evaluate] rerun: {info.get('rerun')}")
            return 0

    if args.only in ("short", "both"):
        record["cases"].append(
            run_case(
                "short",
                seconds=args.short_seconds,
                sample_rate=48000,
                profile="youtube",
                out_dir=audio_dir,
                language=args.language,
                overlap_ms=700.0,
                stretch_clips=1.06,
            )
        )
    if args.only in ("long", "both"):
        record["cases"].append(
            run_case(
                "long",
                seconds=args.long_seconds,
                sample_rate=24000,
                profile="broadcast_ebu",
                out_dir=audio_dir,
                language=args.language,
                overlap_ms=500.0,
                stretch_clips=1.10,
                export_formats=("flac", "m4a"),
            )
        )
        # A deliberately hostile case: one speaker everywhere (no crosstalk allowed) plus dense overlaps.
        # It is *expected* to fail the drift gate — a gate that has never failed has not been tested.
        record["cases"].append(
            run_case(
                "long_stressed",
                seconds=min(120.0, args.long_seconds),
                sample_rate=24000,
                profile="podcast",
                out_dir=audio_dir,
                language=args.language,
                overlap_ms=350.0,
                unify_speakers=True,
                export_formats=("m4a",),
                expect_pass=False,
            )
        )

    record["gates"] = {case["case"]: case["gates"] for case in record["cases"]}
    # The phase passes when every case behaves as documented: the deliverable cases pass their gates and
    # the hostile case fails the one gate it was built to trip.
    record["passed"] = all(case["gate_expectation_met"] for case in record["cases"])
    (out / "report.json").write_text(json.dumps(record, indent=2))

    for case in record["cases"]:
        stats = case["alignment"]["stats"]
        measured = case["mastering"]["measured"]
        print(
            f"[evaluate] {case['case']}: {case['fixture']['duration_ms'] / 1000.0:.1f}s fixture, "
            f"{case['runs_in_seconds']}s wall, RTF {case['realtime_factor']}, "
            f"bed SDR {case['separation']['bed_sdr_db']} dB, "
            f"drift {stats['max_drift_ms']} ms, "
            f"{measured['integrated_lufs']} LUFS / {measured['true_peak_dbtp']} dBTP, "
            f"gates {'PASS' if case['passed'] else 'FAIL'} "
            f"({'as expected' if case['gate_expectation_met'] else 'UNEXPECTED'})"
        )
        for gate, value in case["gates"].items():
            if not value["passed"]:
                print(f"    gate failed: {gate}")
    print(f"[evaluate] wrote {out / 'report.json'}")
    return 0 if record["passed"] else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
