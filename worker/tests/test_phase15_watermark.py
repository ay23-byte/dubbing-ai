"""Phase 15.23: the watermark has to survive a codec, and stay quiet on unmarked audio.

Both claims are measured here rather than asserted: a round trip through the same AAC encoder the export uses,
and a false-positive check on the source recording that carries no mark.
"""

from __future__ import annotations

import numpy as np
import pytest

from dubverse_worker.audio import master as mastering
from dubverse_worker.audio import watermark as marking

RATE = 16000
PAYLOAD = 0x5EED1234


def _speech_like(seconds: float = 20.0, seed: int = 3) -> np.ndarray:
    """A deterministic stand-in for speech: modulated formants plus noise, in the right level range."""
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * RATE)) / RATE
    voiced = 0.2 * np.sin(2 * np.pi * 180 * t) + 0.1 * np.sin(2 * np.pi * 540 * t + 0.7)
    envelope = 0.5 + 0.5 * np.sin(2 * np.pi * 2.5 * t)
    noise = 0.02 * rng.standard_normal(t.size)
    return ((voiced * envelope) + noise).astype(np.float64)


def test_payload_bits_round_trip() -> None:
    bits = marking.payload_bits(PAYLOAD)
    assert bits.size == marking.PAYLOAD_BITS
    recovered = int("".join(str(int(bit)) for bit in bits), 2)
    assert recovered == PAYLOAD


def test_the_mark_is_read_back_from_the_file_it_was_written_into() -> None:
    audio = _speech_like()
    marked, report = marking.embed(audio, RATE, PAYLOAD)
    assert report.embedded is True

    found = marking.detect(marked, RATE)
    assert marking.compare(PAYLOAD, found)["payload_match"] is True
    assert found.offset_samples == 0


def test_unmarked_audio_is_not_reported_as_watermarked() -> None:
    found = marking.detect(_speech_like(), RATE)
    assert found.detected is False


def test_the_mark_survives_an_aac_encode(tmp_path) -> None:
    audio = _speech_like()
    marked, _ = marking.embed(audio, RATE, PAYLOAD)
    encoded = tmp_path / "marked.m4a"
    mastering.export(marked, encoded, RATE, fmt="m4a", bit_rate=128_000)

    import av

    with av.open(str(encoded)) as container:
        stream = container.streams.audio[0]
        decoded = np.concatenate([frame.to_ndarray().reshape(-1) for frame in container.decode(stream)])

    found = marking.detect(decoded.astype(np.float64), RATE)
    comparison = marking.compare(PAYLOAD, found)

    # The encoder inserts delay; the detector searches for it, and the offset it found is part of the evidence.
    assert found.offset_samples != 0
    assert comparison["bit_accuracy"] >= 0.9, comparison


@pytest.mark.parametrize("seconds", [2.0])
def test_a_short_clip_says_so_instead_of_embedding_half_a_payload(seconds: float) -> None:
    audio = _speech_like(seconds)
    marked, report = marking.embed(audio, RATE, PAYLOAD)
    assert report.embedded is False
    assert "needed" in report.note
    assert np.allclose(marked, audio)
