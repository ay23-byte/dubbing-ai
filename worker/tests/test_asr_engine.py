"""Speech recognition: metrics, VAD, chunking, segmentation, diarization and a real engine run.

The last group executes PocketSphinx on the LibriVox fixture and asserts against the reference
transcript that ships with it. That is the only engine whose model is present in this environment, and
the assertions are deliberately about *measured* behaviour (monotonic timings, inside the duration, WER
below the honest ceiling) rather than about exact words, which depend on the acoustic model.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from dubverse_worker.asr.chunking import Chunk, enforce_monotonic, plan_chunks, reconcile_chunks
from dubverse_worker.asr.diarization import diarize_segments, mfcc
from dubverse_worker.asr.metrics import (
    align,
    hinglish_note,
    primary_metric,
    score_transcript,
    units,
)
from dubverse_worker.asr.providers.audio_io import duration_seconds, write_slice
from dubverse_worker.asr.segmenter import SegmentPolicy, segment_words
from dubverse_worker.asr.transcribe import transcribe_file, verify_timings
from dubverse_worker.asr.types import AsrError, AsrResult, AsrSegment, AsrWord
from dubverse_worker.asr.vad import detect_speech_regions, noise_floor_db
from dubverse_worker.media.extract import extract_audio, write_wav

FIXTURES = Path(__file__).parent / "fixtures" / "audio"
LIBRIVOX = FIXTURES / "librivox-austen-0880.wav"
JFK = FIXTURES / "jfk-inaugural.flac"


@pytest.fixture(scope="module")
def libri_audio(tmp_path_factory) -> Path:
    """16 kHz mono copy of the LibriVox excerpt (the pipeline's real input format)."""
    destination = tmp_path_factory.mktemp("asr") / "libri.16k.wav"
    return extract_audio(LIBRIVOX, destination).path


def _tone(frequency: float, seconds: float, sample_rate: int = 16_000, amplitude: float = 0.2) -> np.ndarray:
    """A tone amplitude-modulated at 4 Hz.

    Real speech has an envelope; a constant-amplitude tone has a flat RMS and is (correctly) rejected by
    an energy VAD whose threshold sits above the file's own noise floor. Modulation is what makes this
    fixture behave like speech for the purposes of the detector.
    """
    times = np.arange(int(seconds * sample_rate)) / sample_rate
    envelope = 0.55 + 0.45 * np.sin(2 * np.pi * 4.0 * times)
    return (amplitude * np.sin(2 * np.pi * frequency * times) * envelope).astype(np.float32)


# ---------------------------------------------------------------- metrics


def test_a_perfect_transcript_scores_zero() -> None:
    score = score_transcript("he was not an ill disposed young man", "He was not an ill-disposed young man.")

    assert score.wer == 0.0
    assert score.cer == 0.0
    assert score.word_counts.edits == 0


def test_substitutions_deletions_and_insertions_are_counted_separately() -> None:
    score = score_transcript("a b c d", "a x c d e")

    assert score.word_counts.substitutions == 1
    assert score.word_counts.insertions == 1
    assert score.word_counts.deletions == 0
    assert score.wer == pytest.approx(0.5)


def test_wer_is_normalised_over_the_reference_length() -> None:
    counts = align(["a", "b", "c", "d"], ["a", "b"])
    assert counts.deletions == 2
    assert counts.error_rate == pytest.approx(0.5)


def test_japanese_is_measured_in_characters() -> None:
    assert units("こんにちは。", language="ja") == ["こ", "ん", "に", "ち", "は"]
    score = score_transcript("こんにちは", "こんばんは", language="ja")
    assert primary_metric("ja") == "cer"
    assert score.cer == pytest.approx(2 / 5)


def test_hinglish_carries_an_explicit_caveat() -> None:
    note = hinglish_note("hinglish")
    assert note and "orthography" in note
    assert hinglish_note("en") is None


# ---------------------------------------------------------------- VAD


def test_speech_regions_survive_padding_and_gaps() -> None:
    samples = np.concatenate(
        [
            np.zeros(8_000, dtype=np.float32),  # 0.5 s silence
            _tone(220, 1.0),
            np.zeros(8_000, dtype=np.float32),  # 0.5 s silence
            _tone(330, 1.0),
            np.zeros(8_000, dtype=np.float32),
        ]
    )

    regions = detect_speech_regions(samples, 16_000)

    assert len(regions) == 2
    assert regions[0].start < 0.55 < regions[0].end
    assert regions[0].end <= regions[1].start
    assert regions[1].end <= 3.5


def test_digital_silence_has_no_regions() -> None:
    assert detect_speech_regions(np.zeros(32_000, dtype=np.float32), 16_000) == []


def test_the_noise_floor_is_derived_from_the_audio() -> None:
    quiet = np.array([-70.0, -69.0, -71.0, -70.5])
    loud = np.array([-20.0, -18.0, -30.0, -25.0])

    assert noise_floor_db(quiet) < noise_floor_db(loud)
    assert noise_floor_db(np.zeros(0)) <= -55.0


# ---------------------------------------------------------------- chunking


def test_chunks_never_cut_through_speech() -> None:
    from dubverse_worker.asr.vad import SpeechRegion

    regions = [SpeechRegion(index * 12.0, index * 12.0 + 10.0) for index in range(5)]
    chunks = plan_chunks(regions, total_duration=60.0, max_chunk_seconds=15.0)

    assert len(chunks) >= 4
    for chunk in chunks:
        for region in regions:
            overlaps = chunk.start < region.end and region.start < chunk.end
            assert not overlaps or (chunk.start <= region.start and region.end <= chunk.end)


def test_reconciliation_shifts_and_deduplicates_seam_words() -> None:
    first = Chunk(index=0, start=0.0, end=5.0)
    second = Chunk(index=1, start=4.8, end=10.0)

    def segment(index: int, start: float, end: float, text: str) -> AsrSegment:
        return AsrSegment(
            index=index,
            start=start,
            end=end,
            text=text,
            words=(AsrWord(text=text, start=start, end=end),),
        )

    merged = reconcile_chunks(
        [
            (first, [segment(0, 0.0, 2.0, "hello"), segment(1, 3.9, 4.95, "overlap")]),
            (second, [segment(0, 0.0, 0.15, "lap"), segment(1, 0.3, 3.0, "again")]),
        ],
        total_duration=10.0,
    )

    texts = [item.text for item in merged]
    assert "again" in texts
    assert len(texts) == len(set(texts))
    for item in merged:
        assert 0.0 <= item.start <= item.end <= 10.0
    assert [item.start for item in merged] == sorted(item.start for item in merged)


def test_enforce_monotonic_clamps_a_provider_that_reports_impossible_times() -> None:
    segments = [
        AsrSegment(index=0, start=5.0, end=6.0, text="second"),
        AsrSegment(index=1, start=-1.0, end=7.0, text="first"),
        AsrSegment(index=2, start=9.0, end=11.0, text="beyond"),
    ]

    fixed = enforce_monotonic(segments, total_duration=10.0)

    # "first" covers -1..7 once clamped, so "second" (5..6) is wholly inside it and redundant:
    # keeping it would make the transcript overlap itself. "beyond" is trimmed to the audio end.
    assert [item.text for item in fixed] == ["first", "beyond"]
    assert fixed[0].start == 0.0
    assert fixed[-1].end == 10.0
    assert all(item.end > item.start for item in fixed)


# ---------------------------------------------------------------- segmentation


def test_pauses_split_segments() -> None:
    words = [
        AsrWord("hello", 0.0, 0.4),
        AsrWord("there", 0.4, 0.8),
        AsrWord("again", 1.5, 1.9),
    ]

    segments = segment_words(words)

    assert [item.text for item in segments] == ["hello there", "again"]


def test_sentence_punctuation_splits_and_long_segments_break() -> None:
    words = [AsrWord("stop.", 0.0, 0.3), AsrWord("go", 0.35, 0.6)] + [
        AsrWord(f"w{index}", 0.6 + index * 0.2, 0.8 + index * 0.2) for index in range(30)
    ]

    segments = segment_words(words, policy=SegmentPolicy(max_seconds=2.0, max_chars=60))

    assert segments[0].text == "stop."
    assert all(len(item.text) <= 60 for item in segments)
    assert all(item.end - item.start <= 20.0 for item in segments)


def test_japanese_segments_are_joined_without_spaces() -> None:
    words = [AsrWord("こん", 0.0, 0.3), AsrWord("にちは", 0.3, 0.9)]

    segments = segment_words(words, language="ja")

    assert segments[0].text == "こんにちは"


# ---------------------------------------------------------------- diarization


def test_mfcc_has_the_expected_shape() -> None:
    frames = mfcc(_tone(200, 1.0), 16_000)
    assert frames.shape[1] == 13
    assert frames.shape[0] > 50


def test_two_different_voices_are_separated_by_clustering() -> None:
    segments = []
    samples = []
    cursor = 0.0
    # Two "voices": different formant structure (different tone mixes) in alternating segments.
    for index in range(12):
        voice_a = index % 2 == 0
        tone = _tone(180 if voice_a else 420, 1.0)
        tone = tone + _tone(700 if voice_a else 1400, 1.0)
        samples.append(tone.astype(np.float32))
        segments.append(AsrSegment(index=index, start=cursor, end=cursor + 1.0, text=f"part {index}"))
        cursor += 1.0

    audio = np.concatenate(samples)
    result = diarize_segments(segments, audio, 16_000, max_speakers=2, known_speakers=2)

    assert result.speakers == 2
    labels = [segment.speaker for segment in result.segments]
    assert set(labels) == {"SPK_1", "SPK_2"}
    # Alternating by construction: consecutive segments must differ.
    assert all(labels[index] != labels[index + 1] for index in range(len(labels) - 1))


def test_too_little_audio_yields_one_speaker_rather_than_a_guess() -> None:
    segments = [AsrSegment(index=0, start=0.0, end=0.2, text="short")]

    result = diarize_segments(segments, _tone(220, 0.2), 16_000)

    assert result.speakers == 1
    assert result.method == "passthrough"


# ---------------------------------------------------------------- real engine


@pytest.fixture(scope="module")
def pocketsphinx_provider():
    from dubverse_worker.asr.providers.pocketsphinx_provider import PocketsphinxProvider

    try:
        return PocketsphinxProvider()
    except Exception as error:  # pragma: no cover - only if the wheel is absent
        pytest.skip(f"pocketsphinx model unavailable: {error}")


def test_real_transcription_of_an_authorised_recording(libri_audio: Path, pocketsphinx_provider) -> None:
    report = transcribe_file(libri_audio, pocketsphinx_provider, language="en")
    result = report.result

    assert result.provider == "pocketsphinx"
    assert result.language == "en"
    assert len(result.segments) >= 1
    assert result.text.strip() != ""

    # The words that come back must be *from the reference*, not invented boilerplate.
    reference = (FIXTURES / "librivox-austen-0880.txt").read_text().strip().lower().split()
    overlap = set(result.text.lower().split()) & set(reference)
    assert overlap, f"no recognised word appears in the reference: {result.text!r}"

    timings = verify_timings(result.segments, result.duration_seconds)
    assert timings["monotonic"] is True
    assert timings["within_duration"] is True
    assert timings["problems"] == []


def test_measured_word_error_rate_is_reported_honestly(libri_audio: Path, pocketsphinx_provider) -> None:
    result = transcribe_file(libri_audio, pocketsphinx_provider).result
    reference = (FIXTURES / "librivox-austen-0880.txt").read_text().strip()

    score = score_transcript(reference, result.text, language="en")

    # A generic en-US language model on a 19th-century sentence does not reach 0 WER; if it ever
    # "does", something upstream is fabricating text and this test should fail loudly.
    assert 0.0 < score.wer < 0.9
    assert score.cer < score.wer or score.wer < 0.2


def test_chunked_transcription_keeps_timestamps_monotonic(libri_audio: Path, pocketsphinx_provider) -> None:
    report = transcribe_file(libri_audio, pocketsphinx_provider, chunk_seconds=1.0)

    assert report.result.chunks >= 2
    assert report.result.chunked is True
    timings = verify_timings(report.result.segments, report.result.duration_seconds)
    assert timings["monotonic"] is True
    assert timings["within_duration"] is True


def test_silence_produces_no_segments_and_no_model_call(tmp_path: Path) -> None:
    class Exploding:
        name = "exploding"
        model = "exploding/0"

        def transcribe(self, *_args, **_kwargs):  # pragma: no cover - must never run
            raise AssertionError("the model must not be called on silence")

    silent = write_wav(tmp_path / "silence.wav", np.zeros(16_000 * 2, dtype=np.float32))
    report = transcribe_file(silent, Exploding())

    assert report.result.segments == ()
    assert report.result.chunks == 0
    assert report.result.metadata["speech_detected"] is False


def test_an_english_only_engine_refuses_another_language(libri_audio: Path, pocketsphinx_provider) -> None:
    with pytest.raises(AsrError) as caught:
        pocketsphinx_provider.transcribe(libri_audio, language="hi")

    assert caught.value.details["code"] == "ASR_LANGUAGE_UNSUPPORTED"


def test_faster_whisper_reports_why_it_cannot_run_here() -> None:
    from dubverse_worker.asr.providers.faster_whisper_provider import FasterWhisperProvider

    available, reason = FasterWhisperProvider().available()
    if available:  # pragma: no cover - depends on the environment
        pytest.skip("faster-whisper is installed here")
    assert "not installed" in reason


def test_hosted_provider_fails_closed_without_a_cap() -> None:
    from dubverse_worker.asr.providers.hosted_whisper_provider import (
        HostedAsrNotConfigured,
        HostedWhisperProvider,
    )

    with pytest.raises(HostedAsrNotConfigured) as caught:
        HostedWhisperProvider(base_url="https://api.openai.com/v1", api_key="k", spend_cap_usd=0)

    assert caught.value.details["code"] == "SPEND_CAP_REQUIRED"


def test_hosted_provider_rejects_a_host_outside_the_allow_list() -> None:
    from dubverse_worker.asr.providers.hosted_whisper_provider import (
        HostedAsrNotConfigured,
        HostedWhisperProvider,
    )

    with pytest.raises(HostedAsrNotConfigured) as caught:
        HostedWhisperProvider(
            base_url="https://attacker.example/v1",
            api_key="k",
            spend_cap_usd=5,
            allowed_hosts=("api.openai.com",),
        )

    assert caught.value.details["code"] == "PROVIDER_HOST_NOT_ALLOWED"


def test_hosted_provider_requires_https() -> None:
    from dubverse_worker.asr.providers.hosted_whisper_provider import (
        HostedAsrNotConfigured,
        HostedWhisperProvider,
    )

    with pytest.raises(HostedAsrNotConfigured) as caught:
        HostedWhisperProvider(base_url="http://api.openai.com/v1", api_key="k", spend_cap_usd=5)

    assert caught.value.details["code"] == "PROVIDER_URL_INSECURE"


def test_write_slice_carries_the_right_duration(tmp_path: Path, libri_audio: Path) -> None:
    sliced = write_slice(libri_audio, tmp_path / "slice.wav", 0.5, 1.5)

    assert duration_seconds(sliced) == pytest.approx(1.0, abs=0.01)


def test_registry_reports_an_unknown_provider_rather_than_guessing() -> None:
    import dataclasses

    from dubverse_worker.asr.registry import asr_capability, create_asr_provider
    from dubverse_worker.config import load_config
    from dubverse_worker.errors import ProviderNotConfigured

    base = load_config({})
    config = dataclasses.replace(base, providers={**base.providers, "asr": "imaginary_engine"})

    with pytest.raises(ProviderNotConfigured) as caught:
        create_asr_provider(config)

    assert "imaginary_engine" in str(caught.value)
    assert asr_capability(config).available is False


def test_a_provider_result_with_no_words_still_yields_segments(tmp_path: Path, libri_audio: Path) -> None:
    """Some servers return text without word timings; the pipeline must keep the text, not drop it."""

    class TextOnly:
        name = "text-only"
        model = "text-only/1"

        def transcribe(self, path, *, language=None, language_hint=None):
            return AsrResult(
                provider=self.name,
                model=self.model,
                language="en",
                segments=(AsrSegment(index=0, start=0.2, end=2.5, text="he was not an ill disposed young man"),),
                duration_seconds=duration_seconds(path),
            )

    report = transcribe_file(libri_audio, TextOnly(), language="en")

    assert report.result.segments[0].text.startswith("he was not")
    assert verify_timings(report.result.segments, report.result.duration_seconds)["monotonic"] is True
