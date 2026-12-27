"""Media ingestion: signatures, probing, limits and extraction, exercised on real bytes.

Every fixture here is a real container produced by a real encoder (LibriVox WAV, whisper's FLAC) or a
deliberately hostile byte string. The point is that the failure codes are asserted, not the wording:
`MEDIA_MIME_MISMATCH` means the pipeline rejected a lying Content-Type, and a deployment can act on it.
"""

from __future__ import annotations

import struct
from pathlib import Path

import numpy as np
import pytest
from dubverse_worker.errors import MediaError
from dubverse_worker.media import (
    DEFAULT_LIMITS,
    MediaLimits,
    check_limits,
    detect_container,
    extract_audio,
    ingest_media,
    probe_media,
    verify_signature,
)
from dubverse_worker.media.extract import read_wav, write_wav

FIXTURES = Path(__file__).parent / "fixtures" / "audio"
LIBRIVOX = FIXTURES / "librivox-austen-0880.wav"
JFK = FIXTURES / "jfk-inaugural.flac"


# ---------------------------------------------------------------- signatures


def test_wav_and_flac_are_identified_from_bytes() -> None:
    assert detect_container(LIBRIVOX).container == "wav"
    assert detect_container(JFK).container == "flac"


def test_a_renamed_zip_is_not_a_video(tmp_path: Path) -> None:
    disguised = tmp_path / "innocent.mp4"
    disguised.write_bytes(b"PK\x03\x04" + b"\x00" * 64)

    with pytest.raises(MediaError) as caught:
        verify_signature(disguised, declared_mime="video/mp4")

    assert caught.value.details["code"] == "MEDIA_UNSUPPORTED_CONTAINER"


def test_a_content_type_that_contradicts_the_bytes_is_rejected() -> None:
    with pytest.raises(MediaError) as caught:
        verify_signature(LIBRIVOX, declared_mime="video/mp4")

    assert caught.value.details["code"] == "MEDIA_MIME_MISMATCH"
    assert caught.value.details["detected_container"] == "wav"


def test_iso_bmff_brands_are_distinguished(tmp_path: Path) -> None:
    def make(brand: bytes) -> Path:
        payload = struct.pack(">I", 24) + b"ftyp" + brand + b"\x00\x00\x00\x00" + b"isomiso2" + b"\x00" * 8
        path = tmp_path / f"sample-{brand.decode()}.bin"
        path.write_bytes(payload)
        return path

    assert detect_container(make(b"isom")).container == "mp4"
    assert detect_container(make(b"M4A ")).container == "m4a"
    assert detect_container(make(b"qt  ")).container == "mov"


def test_an_unknown_brand_is_unsupported(tmp_path: Path) -> None:
    payload = struct.pack(">I", 24) + b"ftyp" + b"zzzz" + b"\x00\x00\x00\x00" + b"\x00" * 12
    path = tmp_path / "mystery.mp4"
    path.write_bytes(payload)

    with pytest.raises(MediaError) as caught:
        detect_container(path)

    assert caught.value.details["code"] == "MEDIA_UNSUPPORTED_BRAND"


def test_a_declared_size_that_does_not_match_is_rejected() -> None:
    with pytest.raises(MediaError) as caught:
        verify_signature(
            LIBRIVOX,
            declared_bytes=LIBRIVOX.stat().st_size + 1024,
            actual_bytes=LIBRIVOX.stat().st_size,
        )

    assert caught.value.details["code"] == "MEDIA_SIZE_MISMATCH"


# ---------------------------------------------------------------- probing


def test_probe_reports_measured_metadata() -> None:
    probe = probe_media(LIBRIVOX)

    assert probe.has_audio is True
    assert probe.has_video is False
    assert probe.audio_codec == "pcm_s16le"
    assert probe.sample_rate == 16_000
    assert probe.channels == 1
    assert 2.9 < probe.duration_seconds < 3.1
    assert probe.backend in {"ffprobe", "pyav"}


def test_probing_an_undecodable_file_raises_rather_than_guessing(tmp_path: Path) -> None:
    broken = tmp_path / "broken.wav"
    broken.write_bytes(b"RIFF" + struct.pack("<I", 4096) + b"WAVEfmt " + b"\x10\x00\x00\x00" + b"\x00" * 32)

    with pytest.raises(MediaError) as caught:
        probe_media(broken, prefer="pyav")

    assert caught.value.details["code"] == "MEDIA_UNDECODABLE"


def test_an_empty_file_is_rejected_before_probing(tmp_path: Path) -> None:
    empty = tmp_path / "empty.wav"
    empty.write_bytes(b"")

    with pytest.raises(MediaError) as caught:
        probe_media(empty)

    assert caught.value.details["code"] == "MEDIA_EMPTY"


# ---------------------------------------------------------------- limits


def test_duration_ceiling_is_enforced_with_the_offending_value() -> None:
    probe = probe_media(LIBRIVOX)
    limits = MediaLimits(max_duration_seconds=2)

    with pytest.raises(MediaError) as caught:
        check_limits(probe, limits=limits)

    assert caught.value.details["code"] == "MEDIA_TOO_LONG"
    assert caught.value.details["max_duration_seconds"] == 2


def test_the_product_ceiling_cannot_be_configured_beyond_sixty_minutes() -> None:
    with pytest.raises(ValueError):
        MediaLimits(max_duration_seconds=61 * 60)

    assert MediaLimits.from_config(max_duration_minutes=120).max_duration_seconds == 60 * 60
    assert MediaLimits.from_config(max_duration_minutes=15).max_duration_seconds == 15 * 60


def test_a_size_limit_is_enforced() -> None:
    probe = probe_media(LIBRIVOX)

    with pytest.raises(MediaError) as caught:
        check_limits(probe, size_bytes=10 * 1024 * 1024, limits=MediaLimits(max_bytes=1024 * 1024))

    assert caught.value.details["code"] == "MEDIA_TOO_LARGE"


def test_default_limits_run_to_sixty_minutes() -> None:
    assert DEFAULT_LIMITS.max_duration_seconds == 3600


# ---------------------------------------------------------------- extraction


def test_extraction_produces_sixteen_kilohertz_mono_and_normalises(tmp_path: Path) -> None:
    extracted = extract_audio(JFK, tmp_path / "jfk.16k.wav")

    assert extracted.sample_rate == 16_000
    assert extracted.channels == 1
    # Which of the two extractors ran depends on whether the ffmpeg binary exists (CI installs it, the sandbox
    # that wrote this test did not), and that is not what the test is about: the produced audio is.
    assert extracted.backend in {"pyav", "ffmpeg"}
    assert extracted.normalization == "rms-peak"
    assert -22.0 < extracted.rms_dbfs < -18.0
    assert extracted.peak_dbfs <= -0.9
    assert extracted.is_silent is False
    assert 10.8 < extracted.duration_seconds < 11.2


def test_digital_silence_is_detected_not_transcribed(tmp_path: Path) -> None:
    silent = write_wav(tmp_path / "silence.wav", np.zeros(16_000 * 2, dtype=np.float32))
    extracted = extract_audio(silent, tmp_path / "silence.16k.wav")

    assert extracted.is_silent is True
    assert extracted.silent_ratio == pytest.approx(1.0)


def test_read_wav_returns_expected_shape(tmp_path: Path) -> None:
    samples = np.full(1600, 0.5, dtype=np.float32)
    path = write_wav(tmp_path / "tone.wav", samples)

    read_back, rate = read_wav(path)

    assert rate == 16_000
    assert read_back.shape == (1600,)
    assert float(read_back.mean()) == pytest.approx(0.5, abs=0.01)


# ---------------------------------------------------------------- end to end


def test_ingest_accepts_a_real_recording(tmp_path: Path) -> None:
    ingested = ingest_media(JFK, destination=tmp_path / "out.wav")

    assert ingested.signature.container == "flac"
    assert ingested.probe.audio_codec == "flac"
    assert ingested.extraction.sample_rate == 16_000
    assert abs(ingested.extraction.duration_seconds - ingested.probe.duration_seconds) < 1.5


def test_ingest_rejects_a_file_with_no_audio_stream(tmp_path: Path) -> None:
    # A RIFF/WAVE header that declares no data chunk: decodable container, zero samples.
    stub = tmp_path / "stub.wav"
    stub.write_bytes(b"RIFF" + struct.pack("<I", 36) + b"WAVEfmt " + struct.pack("<I", 16)
                     + struct.pack("<HHIIHH", 1, 1, 16000, 32000, 2, 16) + b"data" + struct.pack("<I", 0))

    with pytest.raises(MediaError) as caught:
        ingest_media(stub, destination=tmp_path / "out.wav")

    assert caught.value.details["code"] in {"MEDIA_UNDECODABLE", "MEDIA_TOO_SHORT", "MEDIA_DURATION_UNKNOWN"}


def test_ingest_rejects_a_size_mismatch_before_decoding(tmp_path: Path) -> None:
    with pytest.raises(MediaError) as caught:
        ingest_media(JFK, destination=tmp_path / "out.wav", declared_size=1)

    assert caught.value.details["code"] == "MEDIA_SIZE_MISMATCH"
