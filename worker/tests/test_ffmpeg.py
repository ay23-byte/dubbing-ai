from __future__ import annotations

from types import SimpleNamespace

import pytest
from dubverse_worker.errors import MediaError
from dubverse_worker.ffmpeg import (
    Ffmpeg,
    extract_audio_args,
    mux_args,
    parse_probe_json,
    probe_args,
)

FFPROBE_JSON = """
{
  "streams": [
    {"codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080},
    {"codec_type": "audio", "codec_name": "aac", "duration": "12.5"}
  ],
  "format": {"duration": "12.52", "format_name": "mov,mp4,m4a,3gp,3g2,mj2"}
}
"""


def test_probe_arguments_are_structured_not_shell_spliced():
    assert probe_args("https://example.com/a.mp4") == [
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        "-i",
        "https://example.com/a.mp4",
    ]


def test_audio_is_extracted_as_mono_16khz_wav():
    args = extract_audio_args("in.mp4", "out.wav")
    assert args[args.index("-ac") + 1] == "1"
    assert args[args.index("-ar") + 1] == "16000"
    assert args[args.index("-f") + 1] == "wav"
    assert "-vn" in args


def test_mux_copies_the_video_stream_instead_of_re_encoding():
    args = mux_args("in.mp4", "dub.wav", "out.mp4")
    assert args[args.index("-c:v") + 1] == "copy"
    assert args[args.index("-c:a") + 1] == "aac"
    assert args[args.index("-map") + 1] == "0:v:0"
    assert args[args.index("-map", args.index("-map") + 1) + 1] == "1:a:0"
    assert "-shortest" in args


def test_probe_json_is_parsed_into_measured_facts():
    info = parse_probe_json(FFPROBE_JSON)
    assert info.duration_seconds == 12.52
    assert info.has_audio is True
    assert info.has_video is True
    assert (info.width, info.height) == (1920, 1080)
    assert info.video_codec == "h264"
    assert info.audio_codec == "aac"


def test_streams_missing_is_a_media_error():
    with pytest.raises(MediaError) as error:
        parse_probe_json('{"streams": [], "format": {"duration": "1"}}')
    assert "no streams" in str(error.value)


def test_undeterminable_duration_is_a_media_error():
    with pytest.raises(MediaError) as error:
        parse_probe_json('{"streams": [{"codec_type": "video", "codec_name": "h264"}], "format": {}}')
    assert "duration could not be determined" in str(error.value)


def test_zero_duration_is_a_media_error():
    with pytest.raises(MediaError):
        parse_probe_json('{"streams": [{"codec_type": "video"}], "format": {"duration": "0"}}')


def test_non_json_output_is_a_media_error():
    with pytest.raises(MediaError) as error:
        parse_probe_json("ffprobe: not found")
    assert "did not return JSON" in str(error.value)


def test_availability_fails_when_the_binary_is_absent():
    ffmpeg = Ffmpeg(ffmpeg_bin="definitely-not-ffmpeg", ffprobe_bin="definitely-not-ffprobe")
    with pytest.raises(MediaError) as error:
        ffmpeg.availability()
    assert "not installed" in str(error.value)


def test_availability_reports_the_version_line():
    ffmpeg = Ffmpeg(
        ffmpeg_bin="sh",
        ffprobe_bin="sh",
        runner=lambda *a, **k: SimpleNamespace(returncode=0, stdout="ffmpeg version 7.1 Copyright\nbuilt", stderr=""),
    )
    assert ffmpeg.availability() == "ffmpeg version 7.1 Copyright"


def test_a_failing_probe_is_reported_with_stderr():
    ffmpeg = Ffmpeg(
        ffmpeg_bin="ffmpeg",
        ffprobe_bin="ffprobe",
        runner=lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr="Invalid data found"),
    )
    with pytest.raises(MediaError) as error:
        ffmpeg.probe("https://example.com/broken.mp4")
    assert "Invalid data found" in str(error.value.details["stderr"])


def test_a_failing_mux_is_not_silently_ignored(tmp_path):
    ffmpeg = Ffmpeg(
        runner=lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr="Conversion failed"),
    )
    with pytest.raises(MediaError) as error:
        ffmpeg.mux("in.mp4", "dub.wav", str(tmp_path / "out.mp4"))
    assert "mux failed" in str(error.value)


def test_extraction_returns_the_written_path(tmp_path):
    ffmpeg = Ffmpeg(runner=lambda *a, **k: SimpleNamespace(returncode=0, stdout="", stderr=""))
    destination = tmp_path / "audio.wav"
    assert ffmpeg.extract_audio("in.mp4", str(destination)) == destination
