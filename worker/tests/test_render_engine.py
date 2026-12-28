"""Phase 07 tests: rendering, verifying and the promises that must not be faked.

The tests are ordered by what breaks worst if it is wrong:

1. **subtitles** — bytes on disk that a player must read: formats, timings, bidi, scripts, reading speed.
2. **plans** — copy-versus-encode decisions and resolution maths; a wrong decision is silent quality loss.
3. **commands** — argv correctness including `:`/`'` in paths, ISO 639-2 tags, filter-graph escaping.
4. **verification** — the gates must *fail* on bad files; a verifier that always passes is worse than none.
5. **engine** — a real render, cancellation, retry, batch, and refusals when the toolchain cannot comply.
6. **lip-sync** — the feature is off, and says exactly why; it cannot be switched on by accident.
"""

from __future__ import annotations

import itertools
import json
from pathlib import Path

import numpy as np
import pytest
from dubverse_worker.render import bin as bin_mod
from dubverse_worker.render import commands, engine, lipsync, plan, verify
from dubverse_worker.render import subtitles as subs

TOOLS = bin_mod.resolve()
#: The burn-in gate's brightness floor, mirrored here so the test asserts the same number the verifier uses.
subs_bright_threshold = verify.BURN_BRIGHT_SHARE
needs_ffmpeg = pytest.mark.skipif(not TOOLS.available, reason="no ffmpeg binary available in this environment")

SEGMENTS = [
    {
        "start_ms": 200,
        "end_ms": 1800,
        "translated_text": "Good morning, this is Priya from Aurora Support.",
        "source_text": "Good morning, this is Priya from Aurora Support.",
    },
    {
        "start_ms": 1150,
        "end_ms": 1950,
        "translated_text": "धन्यवाद, कृपया रसीद ईमेल करें।",
        "source_text": "Thank you, please email the receipt.",
    },
]


# ------------------------------------------------------------------ subtitles


def test_srt_and_vtt_timestamps_and_ordering() -> None:
    cues = subs.build_cues(SEGMENTS, language="hi", bilingual=True)
    srt = subs.to_srt(cues)
    assert "00:00:00,200 --> 00:00:01,800" in srt
    assert srt.count("-->") == len(cues)
    vtt = subs.to_vtt(cues)
    assert vtt.startswith("WEBVTT")
    assert "00:00:00.200 --> 00:00:01.800" in vtt
    parsed = subs.parse_srt(srt)
    assert [cue["index"] for cue in parsed] == list(range(1, len(cues) + 1))
    assert all(cue["end_ms"] > cue["start_ms"] for cue in parsed)


def test_ass_header_carries_playres_style_and_hundredths() -> None:
    cues = subs.build_cues(SEGMENTS, language="hi")
    text = subs.to_ass(cues, width=1080, height=1920, style=subs.SubtitleStyle(position="top", font="DejaVu Sans"))
    assert "PlayResX: 1080" in text and "PlayResY: 1920" in text
    assert "Style: Primary,DejaVu Sans" in text
    assert "Alignment,8" in text or ",8," in text  # top-centre anchor
    # ASS uses hundredths: 1.8 s is 0:00:01.80, not 0:00:180.00.
    assert "0:00:00.20,0:00:01.80" in text
    parsed = subs.parse_ass(text)
    assert parsed and parsed[0]["end_ms"] == 1800


def test_timestamp_parsing_respects_the_digit_count_of_the_fraction() -> None:
    assert subs._parse_time("00:00:01,800") == 1800  # SRT/VTT: thousandths
    assert subs._parse_time("0:00:01.80") == 1800  # ASS: hundredths, not 80 ms
    assert subs._parse_time("1:02:05.43") == 3_725_430
    assert subs._parse_time("00:00:00,050") == 50


def test_ass_colour_conversion() -> None:
    assert subs.ass_colour("#FF0000") == "&H000000FF"
    assert subs.ass_colour("#00FF00") == "&H0000FF00"
    assert subs.ass_colour("#123456", alpha=0x80) == "&H80563412"
    with pytest.raises(ValueError):
        subs.ass_colour("red")


def test_rtl_text_is_detected_and_isolated_in_plain_formats() -> None:
    arabic = "شكرا لك، يرجى إرسال الإيصال"
    assert subs.is_rtl(arabic) is True
    assert subs.is_rtl("Thank you") is False
    cues = subs.build_cues(
        [{"start_ms": 0, "end_ms": 2000, "translated_text": arabic, "source_text": "Thank you"}],
        language="ar",
        bilingual=True,
    )
    assert cues[0].rtl is True
    srt = subs.to_srt(cues)
    assert subs.FSI in srt and subs.PDI in srt  # isolated, so trailing digits are not reordered
    ass = subs.to_ass(cues, width=1080, height=1920)
    assert subs.FSI not in ass  # libass does the bidi itself; isolating again would double-apply


def test_wrapping_respects_the_writing_system() -> None:
    japanese = "ありがとうございます。領収書をメールでお送りください。本日はありがとうございました。"
    cues = subs.build_cues(
        [{"start_ms": 0, "end_ms": 4000, "translated_text": japanese, "source_text": ""}],
        language="ja",
        max_line_chars=12,
    )
    assert all(len(line) <= 24 for line in cues[0].lines)
    devanagari = "धन्यवाद, कृपया रसीद ईमेल करें। क्रमांक 48213 अंकित है।"
    cues = subs.build_cues(
        [{"start_ms": 0, "end_ms": 4000, "translated_text": devanagari, "source_text": ""}],
        language="hi",
        max_line_chars=18,
    )
    joined = " ".join(cues[0].lines)
    # Wrapping only ever breaks at whitespace, so no grapheme cluster is split.
    assert " ".join(joined.split()) == " ".join(devanagari.split())


def test_reading_speed_splits_dense_text_without_losing_a_word() -> None:
    long_text = "This sentence is deliberately far too long to be read in two seconds by anybody at all."
    # Dense text: more characters than two lines can carry at this budget. The split must tile the span, keep
    # every word, and leave the impossible reading speed to the validator rather than hiding it.
    cues = subs.build_cues(
        [{"start_ms": 0, "end_ms": 2000, "translated_text": long_text, "source_text": ""}],
        language="en-US",
        max_cps=12.0,
    )
    assert len(cues) > 1
    assert cues[0].start_ms == 0 and cues[-1].end_ms == 2000  # never spills into the next shot
    assert all(first.end_ms <= second.start_ms for first, second in itertools.pairwise(cues))
    assert " ".join(" ".join(cue.lines) for cue in cues).split() == long_text.split()
    verdict = subs.validate_cues(cues, duration_ms=2000)
    assert verdict["passed"] is False
    assert any(problem["problem"] == "reading_speed" for problem in verdict["problems"])

    # Text that already fits in two lines is never split, however much time it has.
    roomy = subs.build_cues(
        [{"start_ms": 0, "end_ms": 9000, "translated_text": long_text, "source_text": ""}],
        language="en-US",
        max_cps=12.0,
    )
    assert len(roomy) == 1 and roomy[0].cps <= 12.0
    assert subs.validate_cues(roomy, duration_ms=9000)["passed"] is True


def test_clamping_to_the_media_never_overlaps_or_outlives_the_picture() -> None:
    # The second shot is clipped by the end of a 2 s media, which used to push its cue past 2 s and, once
    # corrected backwards, drag it over the first cue. Both are subtitle defects a player renders literally.
    cues = subs.build_cues(SEGMENTS, language="hi", duration_ms=2000)
    assert cues[-1].end_ms <= 2000
    assert all(a.end_ms <= b.start_ms for a, b in itertools.pairwise(cues))
    # A shot entirely after the end of the media produces no cue at all.
    late = subs.build_cues(
        [{"start_ms": 5000, "end_ms": 6500, "translated_text": "Never shown.", "source_text": ""}],
        language="en-US",
        duration_ms=2000,
    )
    assert late == []


def test_text_and_bilingual_output() -> None:
    cues = subs.build_cues(SEGMENTS, language="hi", bilingual=True)
    assert all(cue.secondary_lines for cue in cues)
    txt = subs.to_txt(cues)
    assert "[" in txt and len(txt.splitlines()) == len(cues)


def test_validation_catches_overlap_and_overrun() -> None:
    roomy = subs.build_cues(
        [
            {"start_ms": 0, "end_ms": 3000, "translated_text": "Good morning, this is Priya.", "source_text": ""},
            {"start_ms": 3100, "end_ms": 6000, "translated_text": "धन्यवाद, कृपया रसीद ईमेल करें।", "source_text": ""},
        ],
        language="hi",
    )
    assert subs.validate_cues(roomy, duration_ms=6000)["passed"] is True
    bad = [
        subs.Cue(index=1, start_ms=0, end_ms=3000, lines=("a",), chars=1, cps=0.3),
        subs.Cue(index=2, start_ms=2000, end_ms=9000, lines=("b",), chars=1, cps=0.1),
    ]
    result = subs.validate_cues(bad, duration_ms=4000)
    assert result["passed"] is False
    problems = {problem["problem"] for problem in result["problems"]}
    assert "overlaps_previous" in problems
    assert "past_end" in problems


def test_round_trip_parses_every_written_format(tmp_path: Path) -> None:
    cues = subs.build_cues(SEGMENTS, language="hi", bilingual=True)
    written = subs.write_subtitles(tmp_path, cues, formats=("srt", "vtt", "ass", "txt"), stem="captions")
    for fmt in ("srt", "vtt", "ass"):
        text = Path(written[fmt]["path"]).read_text(encoding="utf-8")
        parsed = subs.round_trip(fmt, text)
        assert parsed["parsed"] is True and parsed["cues"] == len(cues)
    assert written["ass"]["bytes"] > 200


# ------------------------------------------------------------------ plans


def test_resolution_profiles_keep_the_aspect_and_never_upscale_by_default() -> None:
    assert plan.target_size(1920, 1080, "720p") == (1280, 720, "downscale")
    assert plan.target_size(1280, 720, "1080p")[2] == "kept"  # no upscaling unless asked
    assert plan.target_size(1280, 720, "1080p", allow_upscale=True) == (1920, 1080, "upscale")
    assert plan.target_size(720, 1280, "vertical_720p") == (720, 1280, "kept")  # already the box size
    assert plan.target_size(1440, 2560, "vertical_720p")[0:2] == (720, 1280)  # downscaled to the box
    assert plan.target_size(1080, 1080, "square_1080p")[2] == "kept"
    assert plan.target_size(1080, 1920, "vertical_1080p")[2] == "kept"
    width, height, _ = plan.target_size(1000, 1001, "720p")
    assert width % 2 == 0 and height % 2 == 0  # H.264 4:2:0 cannot encode an odd dimension


def test_orientation_and_aspect_labels() -> None:
    assert plan.orientation(1920, 1080) == "horizontal"
    assert plan.orientation(720, 1280) == "vertical"
    assert plan.orientation(1080, 1080) == "square"
    assert plan.aspect_ratio(1920, 1080) == "16:9"
    assert plan.aspect_ratio(720, 1280) == "9:16"
    assert plan.aspect_ratio(1080, 1080) == "1:1"


def _source(width=1280, height=720, fps=25.0, codec="h264"):
    return plan.SourceMedia(
        path="in.mp4",
        width=width,
        height=height,
        fps=fps,
        video_codec=codec,
        audio_codec="aac",
        duration_seconds=10.0,
    )


def test_stream_copy_when_nothing_changes_and_encode_when_something_does() -> None:
    spec = plan.RenderSpec(profile="source", subtitle_mode="soft")
    decision = plan.decide_video(_source(), spec)
    assert decision["mode"] == "copy"
    assert decision["scale"] is None

    cases = (
        (_source(), {"subtitle_mode": "burn"}, "burning subtitles"),
        (_source(width=1920, height=1080), {"profile": "720p"}, "scaling"),
        (_source(), {"fps": 30.0}, "frame rate"),
        (_source(codec="prores"), {"container": "mp4"}, "not allowed"),
    )
    for source, overrides, needle in cases:
        spec = plan.RenderSpec(**{"profile": "source", "subtitle_mode": "soft", **overrides})
        decision = plan.decide_video(source, spec)
        assert decision["mode"] == "encode"
        assert any(needle in reason for reason in decision["reasons"]), decision["reasons"]


def test_capability_plan_records_a_downgrade_when_libass_is_missing() -> None:
    bare = bin_mod.Toolchain(
        ffmpeg="/usr/bin/ffmpeg",
        ffprobe=None,
        ffmpeg_version="ffmpeg 7",
        ffprobe_version=None,
        source="path",
        encoders=("libx264", "aac", "mov_text"),
        filters=("scale",),
    )
    spec = plan.RenderSpec(subtitle_mode="both", audio_exports=("mp3", "wav"))
    result = plan.capability_plan(bare, spec)
    assert result["ok"] is True
    assert result["effective_subtitle_mode"] == "soft"
    assert any("libass" in downgrade for downgrade in result["downgrades"])
    assert "mp3" not in result["audio_exports"]
    refuse = plan.capability_plan(
        bin_mod.Toolchain(
            ffmpeg="/usr/bin/ffmpeg",
            ffprobe=None,
            ffmpeg_version="ffmpeg 7",
            ffprobe_version=None,
            source="path",
            encoders=("aac",),
            filters=(),
        ),
        plan.RenderSpec(subtitle_mode="soft"),
    )
    assert refuse["ok"] is False and any("libx264" in item for item in refuse["refusals"])


# ------------------------------------------------------------------ commands


def test_filter_escaping_survives_hostile_paths() -> None:
    escaped = commands.escape_filter_value("/tmp/it's my dub: v2/captions.ass")
    assert escaped.startswith("'") and escaped.endswith("'")
    assert "\\'" in escaped and "\\:" in escaped
    assert commands.escape_filter_value("/plain/path.ass") == "'/plain/path.ass'"


def test_iso639_tagging_and_matching() -> None:
    assert commands.iso639_2("hi") == "hin"
    assert commands.iso639_2("en-US") == "eng"
    assert commands.iso639_2("hi-Latn") == "hin"
    assert commands.iso639_2("xx") == "und"
    assert commands.language_matches("hin", "hi") is True
    assert commands.language_matches("hi", "hin") is True
    assert commands.language_matches("jpn", "hi") is False


def test_mux_command_maps_the_dub_first_and_tags_it() -> None:
    args = commands.mux_command(
        "/usr/bin/ffmpeg",
        video_in="/in.mp4",
        audio_tracks=[
            commands.AudioTrack(path="/dub.wav", language="hi", title="Dubbed (hi)"),
            commands.AudioTrack(path="/orig.wav", language="en-US", title="Original (en-US)"),
        ],
        out="/out.mp4",
        video="copy",
        subtitle_tracks=[commands.SubtitleTrack(path="/subs.srt", language="hi", title="Subtitles (hi)")],
        duration_seconds=12.5,
    )
    assert args[args.index("-map") :][:8] == [
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-map",
        "2:a:0",
        "-map",
        "3:s:0",
    ]
    assert "-c:v" in args and "copy" in args
    assert args.count("language=hin") >= 1 and args.count("language=eng") >= 1
    assert args[args.index("-disposition:a:0") + 1] == "default"
    assert args[args.index("-disposition:a:1") + 1] == "0"
    assert args[args.index("-t") + 1] == "12.500"
    assert "-movflags" in args


def test_mux_embeds_the_synthetic_disclosure_in_the_container() -> None:
    """Every rendered file must say what it is, in the file, after it leaves the product (P12)."""
    args = commands.mux_command(
        "/usr/bin/ffmpeg",
        video_in="/in.mp4",
        audio_tracks=[commands.AudioTrack(path="/dub.wav", language="hi", title="dub")],
        out="/out.mp4",
        video="copy",
        disclosure="This audio was generated by a synthetic voice.",
    )
    assert "-metadata" in args
    assert "comment=This audio was generated by a synthetic voice." in args
    # A vehicle without the flag stays clean, so a test fixture is not silently relabelled.
    plain = commands.mux_command(
        "/usr/bin/ffmpeg",
        video_in="/in.mp4",
        audio_tracks=[commands.AudioTrack(path="/dub.wav", language="hi", title="dub")],
        out="/out.mp4",
        video="copy",
    )
    assert not any(str(arg).startswith("comment=") for arg in plain)


def test_burning_captions_cannot_be_stream_copied() -> None:
    with pytest.raises(ValueError, match="cannot be stream-copied"):
        commands.mux_command(
            "/usr/bin/ffmpeg",
            video_in="/in.mp4",
            audio_tracks=[commands.AudioTrack(path="/dub.wav", language="hi", title="dub")],
            out="/out.mp4",
            video="copy",
            burn="/captions.ass",
        )
    with pytest.raises(ValueError, match="audio track"):
        commands.mux_command(
            "/usr/bin/ffmpeg", video_in="/in.mp4", audio_tracks=[], out="/out.mp4"
        )


def test_burn_filter_uses_the_escaped_path_and_fonts_dir() -> None:
    args = commands.mux_command(
        "/usr/bin/ffmpeg",
        video_in="/in.mp4",
        audio_tracks=[commands.AudioTrack(path="/dub.wav", language="hi", title="dub")],
        out="/out.mp4",
        video="encode",
        burn="/tmp/my dub/captions.ass",
        fonts_dir="/usr/share/fonts",
        scale=commands.ScaleSpec(1280, 720),
    )
    graph = args[args.index("-vf") + 1]
    assert graph.startswith("scale=1280:720")
    assert "subtitles=filename=" in graph and "fontsdir=" in graph
    assert "color=" in graph  # the pad option FFmpeg 9 actually accepts


def test_audio_export_command_formats() -> None:
    wav = commands.audio_export_command("/usr/bin/ffmpeg", audio_in="/d.wav", out="/o.wav", fmt="wav")
    assert "pcm_s16le" in wav and "-vn" in wav
    mp3 = commands.audio_export_command("/usr/bin/ffmpeg", audio_in="/d.wav", out="/o.mp3", fmt="mp3")
    assert "libmp3lame" in mp3 and "192k" in mp3
    with pytest.raises(ValueError):
        commands.audio_export_command("/usr/bin/ffmpeg", audio_in="/d.wav", out="/o.ogg", fmt="ogg")


# ------------------------------------------------------------------ verification


def test_first_onset_finds_speech_and_reports_silence() -> None:
    rate = 16000
    silence = np.zeros(rate)
    assert verify.first_onset_seconds(silence, rate) is None
    burst = np.concatenate([np.zeros(rate // 2), 0.4 * np.sin(np.linspace(0, 40, rate // 2))])
    onset = verify.first_onset_seconds(burst, rate)
    assert onset is not None and 0.45 <= onset <= 0.60


@needs_ffmpeg
def test_verification_fails_a_file_that_is_wrong(tmp_path: Path) -> None:
    source = tmp_path / "clip.mp4"
    bin_mod.run(
        commands.synthetic_video_command(
            TOOLS.ffmpeg, out=source, width=320, height=180, fps=10, seconds=1.0
        ),
        timeout=300,
    )
    # Wrong resolution: the gate must say so rather than round it away.
    wrong = verify.verify(
        source,
        verify.Expectation(duration_seconds=1.0, width=1920, height=1080, fps=10.0, audio_channels=1),
        tools=TOOLS,
        workdir=tmp_path / "verify",
    )
    assert wrong["passed"] is False
    assert wrong["gates"]["codec_and_resolution"]["passed"] is False
    assert any("width" in problem for problem in wrong["gates"]["codec_and_resolution"]["problems"])
    # Wrong audio layout on an otherwise correct file: caught by the same gate.
    layout = verify.verify(
        source,
        verify.Expectation(duration_seconds=1.0, width=320, height=180, fps=10.0, audio_channels=2),
        tools=TOOLS,
        workdir=tmp_path / "verify-layout",
    )
    assert layout["passed"] is False
    assert any("channels" in problem for problem in layout["gates"]["codec_and_resolution"]["problems"])
    good = verify.verify(
        source,
        verify.Expectation(duration_seconds=1.0, width=320, height=180, fps=10.0, audio_channels=1),
        tools=TOOLS,
        workdir=tmp_path / "verify2",
    )
    assert good["passed"] is True, json.dumps({k: v for k, v in good["gates"].items() if not v["passed"]})
    assert good["gates"]["decode_clean"]["passed"] is True


@needs_ffmpeg
def test_missing_file_fails_integrity(tmp_path: Path) -> None:
    result = verify.verify(tmp_path / "nope.mp4", verify.Expectation(), tools=TOOLS, workdir=tmp_path)
    assert result["passed"] is False
    assert result["gates"]["file_integrity"]["passed"] is False


# ------------------------------------------------------------------ engine


@pytest.fixture(scope="module")
def fixture_clip(tmp_path_factory) -> Path:
    if not TOOLS.available:
        pytest.skip("no ffmpeg binary available")
    directory = tmp_path_factory.mktemp("render-fixture")
    source = directory / "source.mp4"
    bin_mod.run(
        commands.synthetic_video_command(
            TOOLS.ffmpeg, out=source, width=320, height=180, fps=12, seconds=2.0
        ),
        timeout=300,
    )
    return source


def _dub(tmp_path: Path, seconds: float = 2.0) -> Path:
    import wave

    rate = 48000
    n = int(seconds * rate)
    track = np.zeros(n)
    # Burst 1 starts at 0.25 s: the sync gate is measured against this.
    start = int(0.25 * rate)
    track[start : start + int(0.4 * rate)] = 0.5 * np.sin(2 * np.pi * 220 * np.arange(int(0.4 * rate)) / rate)
    path = tmp_path / "dub.wav"
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes((np.clip(track, -1, 1) * 32767).astype("<i2").tobytes())
    return path


def _inputs(clip: Path, dub: Path, tmp_path: Path, **overrides) -> engine.RenderInputs:
    spec = overrides.pop("spec", plan.RenderSpec(profile="source", subtitle_mode="soft", audio_exports=("mp3",)))
    return engine.RenderInputs(
        project_id=1,
        source=clip,
        dubbed_audio=dub,
        segments=overrides.pop("segments", SEGMENTS),
        language=overrides.pop("language", "hi"),
        spec=spec,
        output_dir=tmp_path / "out",
        first_speech_seconds=0.25,
        duration_seconds=2.0,
        **overrides,
    )


@needs_ffmpeg
def test_render_produces_a_verified_export_with_all_formats(fixture_clip: Path, tmp_path: Path) -> None:
    dub = _dub(tmp_path)
    outcome = engine.render(_inputs(fixture_clip, dub, tmp_path))
    assert outcome.passed is True, json.dumps(outcome.verification["gates"], default=str)[:800]
    assert set(outcome.files) >= {"video", "srt", "vtt", "ass", "txt", "mp3"}
    assert outcome.report["decision"]["mode"] == "copy"  # soft captions do not touch the picture
    assert outcome.report["subtitles"]["mode"] == "soft"
    assert outcome.report["subtitles"]["soft_tracks"] == 2  # translation + bilingual
    probe = outcome.verification["probe"]
    assert probe["video"]["codec"] == "h264" and probe["video"]["width"] == 320
    assert outcome.verification["gates"]["audio_synchronisation"]["offset_ms"] is not None


@needs_ffmpeg
def test_burn_in_is_visible_in_the_rendered_pixels(tmp_path: Path) -> None:
    source = tmp_path / "big.mp4"
    bin_mod.run(
        commands.synthetic_video_command(TOOLS.ffmpeg, out=source, width=1280, height=720, fps=12, seconds=1.5),
        timeout=300,
    )
    spec = plan.RenderSpec(
        profile="source",
        subtitle_mode="both",
        audio_exports=(),
        crf=28,
        style=subs.SubtitleStyle(font="DejaVu Sans"),
    )
    inputs = engine.RenderInputs(
        project_id=1,
        source=source,
        dubbed_audio=_dub(tmp_path, 1.5),
        segments=[
            {
                "start_ms": 100,
                "end_ms": 1400,
                "translated_text": "Captions you can see.",
                "source_text": "Source.",
            }
        ],
        language="hi",
        spec=spec,
        output_dir=tmp_path / "out",
        first_speech_seconds=0.25,
        duration_seconds=1.5,
    )
    outcome = engine.render(inputs)
    assert outcome.report["decision"]["mode"] == "encode"
    gate = outcome.verification["gates"]["burned_in_visible"]
    assert gate["passed"] is True, gate
    assert gate["bright_share"] > subs_bright_threshold


@needs_ffmpeg
def test_copy_mode_does_not_re_encode(fixture_clip: Path, tmp_path: Path) -> None:
    dub = _dub(tmp_path)
    spec = plan.RenderSpec(profile="source", subtitle_mode="soft", audio_exports=())
    outcome = engine.render(_inputs(fixture_clip, dub, tmp_path, spec=spec))
    assert outcome.report["decision"]["mode"] == "copy"
    assert outcome.passed is True


@needs_ffmpeg
def test_render_detects_a_dub_that_is_out_of_sync(fixture_clip: Path, tmp_path: Path) -> None:
    rate = 48000
    late = np.zeros(rate * 2)
    start = int(0.9 * rate)  # 650 ms later than the plan says
    late[start : start + int(0.4 * rate)] = 0.5 * np.sin(2 * np.pi * 220 * np.arange(int(0.4 * rate)) / rate)
    import wave

    path = tmp_path / "late.wav"
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes((late * 32767).astype("<i2").tobytes())
    spec = plan.RenderSpec(profile="source", subtitle_mode="soft", audio_exports=())
    outcome = engine.render(_inputs(fixture_clip, path, tmp_path, spec=spec))
    gate = outcome.verification["gates"]["audio_synchronisation"]
    assert gate["passed"] is False
    assert gate["offset_ms"] > verify.SYNC_TOLERANCE_MS
    assert outcome.passed is False


def test_render_refuses_without_a_toolchain(tmp_path: Path) -> None:
    empty = bin_mod.Toolchain(
        ffmpeg=None, ffprobe=None, ffmpeg_version=None, ffprobe_version=None, source="none"
    )
    with pytest.raises(engine.RenderError) as caught:
        engine.render(
            engine.RenderInputs(
                project_id=1,
                source=tmp_path / "x.mp4",
                dubbed_audio=tmp_path / "d.wav",
                segments=SEGMENTS,
                language="hi",
                output_dir=tmp_path / "out",
            ),
            tools=empty,
        )
    assert caught.value.code == engine.TOOLCHAIN_MISSING
    assert "ffmpeg binary" in " ".join(caught.value.details["refusals"])


@needs_ffmpeg
def test_render_refuses_when_the_toolchain_lacks_libass(fixture_clip: Path, tmp_path: Path) -> None:
    bare = bin_mod.Toolchain(
        ffmpeg=TOOLS.ffmpeg,
        ffprobe=TOOLS.ffprobe,
        ffmpeg_version=TOOLS.ffmpeg_version,
        ffprobe_version=TOOLS.ffprobe_version,
        source="test",
        encoders=("libx264", "aac"),
        filters=(),
    )
    dub = _dub(tmp_path)
    with pytest.raises(engine.RenderError) as caught:
        engine.render(
            _inputs(fixture_clip, dub, tmp_path, spec=plan.RenderSpec(subtitle_mode="burn")), tools=bare
        )
    assert caught.value.code == engine.TOOLCHAIN_MISSING
    assert any("libass" in item for item in caught.value.details["refusals"])


@needs_ffmpeg
def test_cancellation_stops_before_rendering(fixture_clip: Path, tmp_path: Path) -> None:
    token = engine.CancellationToken()
    token.cancel()
    with pytest.raises(engine.RenderCancelled):
        engine.render(_inputs(fixture_clip, _dub(tmp_path), tmp_path), token=token)
    batch = engine.render_batch([_inputs(fixture_clip, _dub(tmp_path), tmp_path)], token=token)
    assert batch["cancelled"] is True and batch["rendered"] == 0
    assert batch["outcomes"][0]["error"]["code"] == engine.CANCELLED


@needs_ffmpeg
def test_retry_recovers_from_one_transient_failure(fixture_clip: Path, tmp_path: Path) -> None:
    original = bin_mod.run
    state = {"failed": False}

    def flaky(args, **kwargs):
        if not state["failed"] and "/out/" in " ".join(str(part) for part in args):
            state["failed"] = True
            return original(["false"], **kwargs)
        return original(args, **kwargs)

    bin_mod.run = flaky  # type: ignore[assignment]
    try:
        outcome = engine.render_with_retry(_inputs(fixture_clip, _dub(tmp_path), tmp_path), attempts=2)
        assert outcome.passed is True
        assert outcome.attempts == 2
    finally:
        bin_mod.run = original  # type: ignore[assignment]


@needs_ffmpeg
def test_batch_renders_every_language_and_reports_each(fixture_clip: Path, tmp_path: Path) -> None:
    dub = _dub(tmp_path)
    requests = [
        _inputs(
            fixture_clip,
            dub,
            tmp_path,
            language=language,
            spec=plan.RenderSpec(profile="source", subtitle_mode="soft", audio_exports=()),
        )
        for language in ("hi", "ja")
    ]
    batch = engine.render_batch(requests)
    assert batch["passed"] is True
    assert batch["rendered"] == 2
    assert {outcome["language"] for outcome in batch["outcomes"]} == {"hi", "ja"}
    assert all(outcome["gates"]["decode_clean"] for outcome in batch["outcomes"])


def test_empty_segments_are_refused_rather_than_written_as_an_empty_track(
    fixture_clip: Path, tmp_path: Path
) -> None:
    if not TOOLS.available:
        pytest.skip("no ffmpeg binary available")
    with pytest.raises(engine.RenderError, match="no subtitle cues"):
        engine.render(_inputs(fixture_clip, _dub(tmp_path), tmp_path, segments=[]))


# ------------------------------------------------------------------ lip sync


def test_lip_sync_is_disabled_with_every_reason_stated() -> None:
    policy = lipsync.status(hardware={"cuda": False, "devices": 0, "reason": "no CUDA device"})
    assert policy.enabled is False
    assert policy.model is None
    assert policy.disclosure_required is True
    payload = policy.as_dict()
    assert payload["claim"] == "audio_synchronisation_only"
    assert len(policy.reasons) == 4  # licence, consent, hardware, quality
    assert any("weights licence" in reason for reason in policy.reasons)
    assert "not visual lip" in payload["note"]


def test_lip_sync_stays_disabled_even_with_a_gpu() -> None:
    policy = lipsync.status(hardware={"cuda": True, "devices": 1, "device_name": "fake"})
    assert policy.enabled is False
    assert policy.checks["hardware_capable"] is True
    assert policy.checks["licence_verified"] is False


def test_lip_sync_can_only_be_enabled_when_all_four_checks_pass() -> None:
    policy = lipsync.status(
        model="wav2lip",
        licence_verified=True,
        consent_recorded=True,
        quality_measured=True,
        hardware={"cuda": True, "devices": 1},
    )
    # The model card says `unverified_here`, so a caller's `licence_verified=True` is not enough on its own.
    assert policy.checks["licence_verified"] is False
    assert policy.enabled is False


@needs_ffmpeg
def test_a_delivery_without_a_disclosure_fails_its_own_gate(tmp_path: Path) -> None:
    """Phase 15.24: the gate reads the container, so a file that carries no disclosure cannot pass it.

    The positive side is covered by the render tests above, which now verify a real muxed file with
    `require_disclosure=True`; this is the negative control that keeps the gate from being a rubber stamp.
    """
    source = tmp_path / "clip.mp4"
    bin_mod.run(
        commands.synthetic_video_command(TOOLS.ffmpeg, out=source, width=320, height=180, fps=10, seconds=1.0),
        timeout=300,
    )
    result = verify.verify(
        source,
        verify.Expectation(
            duration_seconds=1.0, width=320, height=180, fps=10.0, audio_channels=1, require_disclosure=True
        ),
        tools=TOOLS,
        workdir=tmp_path / "verify-disclosure",
    )
    gate = result["gates"]["synthetic_disclosure"]
    assert gate["required"] is True
    assert gate["passed"] is False
    assert gate["problems"]
