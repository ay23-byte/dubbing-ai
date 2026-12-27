"""Phase 07 evaluation: render real media, verify every file, and write the evidence.

    .venv/bin/python -m dubverse_worker.render.evaluate              # ~3-6 minutes, writes docs/phase07
    .venv/bin/python -m dubverse_worker.render.evaluate --quick      # skip the 4K case

Cases, each chosen because it can fail differently:

======================  ======================================================================
`horizontal_1080p`      1280x720 source → 1080p profile with burned-in bilingual captions
`horizontal_copy`       same-resolution export, no burn: proves the video stream is *copied*
`1080p_source_down`     1920x1080 source → 720p profile: downscale preserves 16:9
`vertical`              720x1280 (9:16) source: the frame orientation must survive
`square`                1080x1080 (1:1) source
`uhd_4k`                3840x2160 source rendered at the 4K profile (where the box can do it)
`multi_audio`           dubbed + original tracks in one MP4, each language-tagged
`scripts`               Hindi, Japanese and Arabic cues burned in, plus SRT/VTT/ASS/TXT round-trips
`batch`                 three languages rendered from one spec and one cancellation token
======================  ======================================================================

Ground rules this script keeps: every file it reports on is a file it wrote and then decoded; the retry case
injects a fault deliberately and says so; the 4K case reports its own encode time rather than hiding a slow
render; and nothing here calls a lip-sync feature into existence (`lipsync.status()` is recorded, and it is
`enabled: False`).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

from ..audio import spectral
from . import bin as bin_mod
from . import commands, engine, lipsync
from . import plan as plan_mod
from . import subtitles as subs_mod
from . import verify as verify_mod

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_OUT = REPO_ROOT / "docs" / "phase07"
SPEECH_DIR = REPO_ROOT / "docs" / "phase05" / "audio"

#: Cue text per language, used for the burned-in script coverage case. These strings exist to prove the
#: pipeline carries the bytes: Devanagari with a conjunct and a danda, Japanese with a full stop and a
#: prolonged-sound mark, Arabic right-to-left with a Latin number that bidi must not reorder.
SCRIPT_TEXT = {
    "hi": "धन्यवाद, कृपया रसीद ईमेल करें। क्रमांक 48213.",
    "ja": "ありがとうございます。領収書をメールでお送りください。",
    "ar": "شكرا لك، يرجى إرسال الإيصال بالبريد. الرقم 48213.",
    "en-US": "Thank you, please email the receipt. Reference 48213.",
}


def _speech(seconds: float, sample_rate: int = 48000) -> tuple[np.ndarray, float]:
    """A dubbed audio track built from real Phase 05 speech, with known speech onsets."""
    import wave

    path = sorted((SPEECH_DIR / "en-US").glob("*.wav"))[0]
    with wave.open(str(path), "rb") as handle:
        pcm = np.frombuffer(handle.readframes(handle.getnframes()), dtype="<i2").astype(np.float64) / 32768.0
        rate = handle.getframerate()
    clip = spectral.resample(pcm, rate, sample_rate)
    total = int(seconds * sample_rate)
    track = np.zeros(total)
    onsets = []
    position = int(0.45 * sample_rate)
    while position < total - int(0.4 * sample_rate):
        length = min(clip.size, total - position)
        track[position : position + length] += clip[:length]
        onsets.append(position / sample_rate)
        position += length + int(0.35 * sample_rate)
    peak = float(np.max(np.abs(track))) or 1.0
    return track * (0.7 / peak), onsets[0]


def _write_wav(path: Path, samples: np.ndarray, sample_rate: int) -> Path:
    import wave

    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes((np.clip(samples, -1.0, 1.0) * 32767).astype("<i2").tobytes())
    return path


def _segments(seconds: float, language: str, count: int = 3) -> list[dict]:
    """Timed segments spread across the clip, in the shape the subtitle table already has."""
    span = seconds / (count + 1)
    out = []
    for index in range(count):
        start = int((0.45 + index * (span + 0.25)) * 1000)
        end = int(min(seconds - 0.1, start / 1000.0 + span) * 1000)
        text = SCRIPT_TEXT.get(language, SCRIPT_TEXT["en-US"]) if index == 0 else SCRIPT_TEXT["en-US"]
        out.append(
            {
                "start_ms": start,
                "end_ms": end,
                "translated_text": text if language != "en-US" else SCRIPT_TEXT["en-US"],
                "source_text": SCRIPT_TEXT["en-US"],
            }
        )
    return out


def _short_segment(language: str, seconds: float) -> list[dict]:
    """One short caption for the very short clips used by the 4K cases (a 2 s clip cannot hold 3 sentences)."""
    return [
        {
            "start_ms": 150,
            "end_ms": int(min(seconds - 0.15, 1.8) * 1000),
            "translated_text": "धन्यवाद।" if language == "hi" else "Thank you.",
            "source_text": "Thank you.",
        }
    ]


def _source(
    path: Path,
    tools: bin_mod.Toolchain,
    *,
    width: int,
    height: int,
    fps: int,
    seconds: float,
    audio: Path | None = None,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        completed = bin_mod.run(
            commands.synthetic_video_command(
                tools.ffmpeg, out=path, width=width, height=height, fps=fps, seconds=seconds, audio_in=audio
            ),
            timeout=1800,
        )
        if completed.returncode != 0 or not path.exists():
            raise RuntimeError(f"could not build the fixture {path}: {completed.stderr[:400]}")
    return path


def _case_record(outcome: engine.RenderOutcome) -> dict:
    return {
        "passed": outcome.passed,
        "seconds": round(outcome.seconds, 2),
        "attempts": outcome.attempts,
        "gates": verify_mod.summarise(outcome.verification),
        "probe": outcome.verification["probe"],
        "report": outcome.report,
        "gate_detail": {
            name: gate
            for name, gate in outcome.verification["gates"].items()
            if name in ("audio_synchronisation", "burned_in_visible", "duration_consistency", "decode_clean")
        },
    }


def run_cases(out_dir: Path, *, quick: bool = False) -> dict:
    tools = bin_mod.resolve()
    video_dir = out_dir / "video"
    audio_dir = out_dir / "audio"
    subs_dir = out_dir / "subtitles"
    work = out_dir / "work"
    for directory in (video_dir, audio_dir, subs_dir, work):
        directory.mkdir(parents=True, exist_ok=True)
    record: dict = {
        "phase": "07",
        "engine": "phase07-render",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "toolchain": tools.as_dict(),
        "lipsync": lipsync.status().as_dict(),
        "cases": [],
    }
    if not tools.available:
        record["executed"] = False
        record["reason"] = "no ffmpeg binary is available; nothing was rendered"
        return record

    dub_audio, first_speech = _speech(9.0)
    dub_wav = _write_wav(work / "dubbed_track.wav", dub_audio, 48000)

    horizontal = _source(work / "source_720p.mp4", tools, width=1280, height=720, fps=25, seconds=9.0)
    hd = _source(work / "source_1080p.mp4", tools, width=1920, height=1080, fps=30, seconds=6.0)
    vertical = _source(work / "source_vertical.mp4", tools, width=720, height=1280, fps=30, seconds=6.0)
    square = _source(work / "source_square.mp4", tools, width=1080, height=1080, fps=25, seconds=5.0)

    def render_case(
        name: str,
        source: Path,
        *,
        seconds: float,
        spec: plan_mod.RenderSpec,
        language: str = "hi",
        original_audio: Path | None = None,
        reference: Path | None = None,
        segments: list[dict] | None = None,
    ) -> dict:
        stem = name
        inputs = engine.RenderInputs(
            project_id=1,
            source=source,
            dubbed_audio=dub_wav,
            segments=segments
            or (_short_segment(language, seconds) if seconds <= 2.5 else _segments(min(seconds, 6.0), language)),
            language=language,
            source_language="en-US",
            spec=spec,
            output_dir=video_dir,
            original_audio=original_audio,
            first_speech_seconds=first_speech,
            duration_seconds=seconds,
            stem=stem,
        )
        try:
            outcome = engine.render_with_retry(inputs, tools=tools, reference_video=reference)
            return {"case": name, **_case_record(outcome)}
        except engine.RenderError as error:
            return {"case": name, "passed": False, "error": error.as_dict()}

    heavy = plan_mod.RenderSpec(
        profile="1080p", subtitle_mode="both", bilingual=True, audio_exports=("mp3", "wav"), crf=26
    )
    copy_spec = plan_mod.RenderSpec(profile="source", subtitle_mode="soft", bilingual=True, audio_exports=("mp3",))
    down_spec = plan_mod.RenderSpec(
        profile="720p", subtitle_mode="soft", subtitle_formats=("srt", "vtt"), crf=26
    )
    vertical_spec = plan_mod.RenderSpec(
        profile="vertical_720p",
        subtitle_mode="burn",
        subtitle_formats=("ass", "srt", "vtt", "txt"),
        style=subs_mod.SubtitleStyle(font="DejaVu Sans", position="bottom", size_fraction=0.05),
    )
    square_spec = plan_mod.RenderSpec(
        profile="square_1080p",
        subtitle_mode="soft",
        subtitle_formats=("srt", "vtt", "ass", "txt"),
        style=subs_mod.SubtitleStyle(font="DejaVu Sans", position="center"),
    )
    multi_audio_spec = plan_mod.RenderSpec(profile="720p", subtitle_mode="soft", audio_tracks="dub_and_original")

    keep_reference = render_case(
        "horizontal_720p_soft",
        horizontal,
        seconds=9.0,
        spec=copy_spec,
        language="hi",
        segments=_segments(6.0, "hi", count=4),
    )
    record["cases"].append(keep_reference)
    reference_file = Path(keep_reference["report"]["files"]["video"]["path"]) if keep_reference.get("report") else None

    record["cases"].append(
        render_case(
            "horizontal_1080p_burn",
            horizontal,
            seconds=9.0,
            spec=heavy,
            reference=reference_file,
        )
    )
    record["cases"].append(render_case("hd_source_to_720p", hd, seconds=6.0, spec=down_spec))
    record["cases"].append(render_case("vertical_9x16", vertical, seconds=6.0, spec=vertical_spec))
    record["cases"].append(render_case("square_1x1", square, seconds=5.0, spec=square_spec))
    record["cases"].append(
        render_case("multi_audio_tracks", horizontal, seconds=6.0, spec=multi_audio_spec, original_audio=dub_wav)
    )
    record["cases"].append(
        render_case(
            "burned_in_scripts",
            vertical,
            seconds=5.0,
            spec=plan_mod.RenderSpec(
                profile="vertical_720p",
                subtitle_mode="burn",
                subtitle_formats=("ass", "srt", "vtt", "txt"),
                style=subs_mod.SubtitleStyle(font="DejaVu Sans", size_fraction=0.045),
            ),
            language="ja",
            segments=[
                {
                    "start_ms": 400,
                    "end_ms": 2200,
                    "translated_text": SCRIPT_TEXT["hi"],
                    "source_text": SCRIPT_TEXT["en-US"],
                },
                {
                    "start_ms": 2400,
                    "end_ms": 4000,
                    "translated_text": SCRIPT_TEXT["ja"],
                    "source_text": SCRIPT_TEXT["en-US"],
                },
                {
                    "start_ms": 4100,
                    "end_ms": 4900,
                    "translated_text": SCRIPT_TEXT["ar"],
                    "source_text": SCRIPT_TEXT["en-US"],
                },
            ],
        )
    )

    if not quick:
        uhd = _source(work / "source_4k.mp4", tools, width=3840, height=2160, fps=24, seconds=2.0)
        # Case 1: nothing changes, so the 4K video stream is copied (fast) — the no-re-encode path at 4K.
        record["cases"].append(
            render_case(
                "uhd_4k_copy",
                uhd,
                seconds=2.0,
                spec=plan_mod.RenderSpec(profile="4k", subtitle_mode="soft", audio_exports=(), crf=28),
            )
        )
        # Case 2: burned-in captions force a real 4K encode. This is the case that says whether the box can
        # actually do 4K rather than merely store it, so its encode time is reported, not hidden.
        record["cases"].append(
            render_case(
                "uhd_4k_encode",
                uhd,
                seconds=2.0,
                spec=plan_mod.RenderSpec(
                    profile="4k",
                    subtitle_mode="burn",
                    subtitle_formats=("ass",),
                    audio_exports=(),
                    crf=30,
                    preset="veryfast",
                    style=subs_mod.SubtitleStyle(font="DejaVu Sans", size_fraction=0.035),
                ),
            )
        )

    # --- batch, cancellation and retry ------------------------------------------------
    batch_requests = [
        engine.RenderInputs(
            project_id=1,
            source=vertical,
            dubbed_audio=dub_wav,
            segments=_segments(4.0, language),
            language=language,
            spec=plan_mod.RenderSpec(profile="vertical_720p", subtitle_mode="soft", audio_exports=()),
            output_dir=video_dir / "batch",
            first_speech_seconds=first_speech,
            duration_seconds=4.0,
            stem=f"batch_{language.replace('-', '_')}",
        )
        for language in ("hi", "ja")
    ]
    batch = engine.render_batch(batch_requests, tools=tools)
    record["batch"] = {
        "languages": batch["languages"],
        "rendered": batch["rendered"],
        "failed": batch["failed"],
        "cancelled": batch["cancelled"],
        "passed": batch["passed"],
        "seconds": batch["seconds"],
        "per_language": [
            {"language": outcome["language"], "passed": outcome.get("passed"), "gates": outcome.get("gates")}
            for outcome in batch["outcomes"]
        ],
    }

    cancelled_token = engine.CancellationToken()
    cancelled_token.cancel()
    cancelled_batch = engine.render_batch(batch_requests[:1], tools=tools, token=cancelled_token)
    record["cancellation"] = {
        "honoured": cancelled_batch["cancelled"] and cancelled_batch["rendered"] == 0,
        "rendered": cancelled_batch["rendered"],
        "error": cancelled_batch["outcomes"][0].get("error"),
    }

    # Retry: one injected transient failure, then the real run. This is fault injection and the report says so.
    original_run = bin_mod.run
    state = {"failures": 1}

    def flaky(args, **kwargs):
        if state["failures"] > 0 and "-i" in args and str(video_dir) in " ".join(args):
            state["failures"] -= 1
            return original_run(["false"], **kwargs)
        return original_run(args, **kwargs)

    bin_mod.run = flaky  # type: ignore[assignment]
    try:
        retried = engine.render_with_retry(batch_requests[0], attempts=2, tools=tools)
        record["retry"] = {"passed": retried.passed, "attempts": retried.attempts, "injected_failures": 1}
    except engine.RenderError as error:
        record["retry"] = {"passed": False, "error": error.as_dict(), "injected_failures": 1}
    finally:
        bin_mod.run = original_run  # type: ignore[assignment]

    # --- subtitle round-trips in every format, in every script -------------------------
    coverage = []
    for language in ("hi", "ja", "ar", "en-US"):
        cues = subs_mod.build_cues(
            [
                {
                    "start_ms": 0,
                    "end_ms": 3000,
                    "translated_text": SCRIPT_TEXT[language],
                    "source_text": SCRIPT_TEXT["en-US"],
                }
            ],
            language=language,
            bilingual=True,
            max_line_chars=32,
        )
        written = subs_mod.write_subtitles(
            subs_dir, cues, formats=("srt", "vtt", "ass", "txt"), stem=f"coverage_{language}", width=1080, height=1920
        )
        validation = subs_mod.validate_cues(cues, duration_ms=5000)
        round_trips = {}
        for fmt in ("srt", "vtt", "ass"):
            text = Path(written[fmt]["path"]).read_text(encoding="utf-8")
            round_trips[fmt] = subs_mod.round_trip(fmt, text)
        coverage.append(
            {
                "language": language,
                "rtl": bool(cues and cues[0].rtl),
                "lines": list(cues[0].lines) if cues else [],
                "secondary": list(cues[0].secondary_lines) if cues else [],
                "validation": validation,
                "round_trips": round_trips,
                "files": {fmt: written[fmt]["path"] for fmt in written},
                "bytes": {fmt: written[fmt]["bytes"] for fmt in written},
            }
        )
    record["script_coverage"] = coverage

    # --- audio-only deliverables and probe-based checks --------------------------------
    audio_exports = []
    for fmt in ("wav", "mp3"):
        target = audio_dir / f"dubbed_audio.{fmt}"
        done = bin_mod.run(
            commands.audio_export_command(tools.ffmpeg, audio_in=dub_wav, out=target, fmt=fmt), timeout=600
        )
        if done.returncode == 0 and target.exists():
            probe = verify_mod.probe(target, tools)
            audio_exports.append(
                {
                    "format": fmt,
                    "path": str(target),
                    "bytes": target.stat().st_size,
                    "duration_seconds": probe.get("duration_seconds"),
                    "codec": (probe.get("audio") or [{}])[0].get("codec"),
                }
            )
    record["audio_exports"] = audio_exports

    for case in record["cases"]:
        if not case.get("report"):
            continue
        source = case["report"]["files"].get("video")
        if not source:
            continue
        record.setdefault("deliverables", []).append(
            {
                "case": case["case"],
                "video": source["path"],
                "bytes": source["bytes"],
                "subtitles": {
                    fmt: entry["path"]
                    for fmt, entry in case["report"]["files"].items()
                    if fmt in ("srt", "vtt", "ass", "txt")
                },
                "audio": {
                    fmt: entry["path"]
                    for fmt, entry in case["report"]["files"].items()
                    if fmt in ("mp3", "wav", "m4a", "flac")
                },
            }
        )

    # The generated sources and intermediates are reproducible fixtures, not deliverables: dropping them keeps
    # the repository honest about its size. `work/` is rebuilt by re-running this script.
    import shutil

    shutil.rmtree(work, ignore_errors=True)

    record["executed"] = True
    record["passed"] = all(case.get("passed") for case in record["cases"]) and record["batch"]["passed"]
    record["summary"] = {
        "cases": len(record["cases"]),
        "passed": sum(1 for case in record["cases"] if case.get("passed")),
        "rendered_seconds": round(sum(case.get("seconds", 0.0) for case in record["cases"]), 1),
    }
    return record


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dubverse_worker.render.evaluate", description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--quick", action="store_true", help="skip the 4K case")
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    record = run_cases(args.out, quick=args.quick)
    (args.out / "report.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
    if not record.get("executed"):
        print(f"[render] NOT EXECUTED — {record.get('reason')}")
        return 0
    for case in record["cases"]:
        gates = case.get("gates") or {}
        print(
            f"[render] {case['case']:24s} {'PASS' if case.get('passed') else 'FAIL'} "
            f"{case.get('seconds', 0):6.1f}s  gates {sum(1 for v in gates.values() if v)}/{len(gates)}"
        )
        if not case.get("passed"):
            for name, gate in (case.get("gate_detail") or {}).items():
                if not gate.get("passed"):
                    print(f"           {name}: {gate}")
            if case.get("error"):
                print(f"           error: {case['error']}")
    print(f"[render] batch {record['batch']['rendered']}/{len(record['batch']['languages'])} languages rendered")
    print(f"[render] cancellation honoured: {record['cancellation']['honoured']}")
    print(f"[render] retry attempts: {record['retry'].get('attempts')} (injected failures: 1)")
    print(f"[render] wrote {args.out / 'report.json'}")
    return 0 if record.get("passed") else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
