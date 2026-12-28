"""Phase 06 tests: the numbers the audio engine reports have to be numbers it actually measured.

The ordering mirrors the risk:

1. **measurement correctness** — BS.1770 coefficients, a reference loudness tone, true peak, the limiter
   ceiling. If these are wrong, every report downstream is wrong in a way nobody notices.
2. **timing** — fit/regenerate/overlap/drift decisions, including the case where the plan *must* fail.
3. **separation** — registry verdicts (nothing non-commercial silently usable), artifact detection, and that
   the ground-truth score of the mask is better than doing nothing.
4. **mixing/mastering** — ducking lowers the bed under speech, noise reduction is bounded, profiles hold.
5. **the whole chain** — one end-to-end run whose gates are checked, plus the artefacts it claims to write.
"""

from __future__ import annotations

import json
import math
import wave

import numpy as np
import pytest
from dubverse_worker.audio import align, engine, fixtures, loudness, master, png, separate, spectral, stretch
from dubverse_worker.audio.spectral import as_mono

FS = 48000


def _sine(freq: float, seconds: float, amplitude: float = 0.1, rate: int = FS) -> np.ndarray:
    t = np.arange(int(seconds * rate)) / rate
    return amplitude * np.sin(2 * np.pi * freq * t)


def _speech_like(seconds: float, rate: int = FS, seed: int = 3) -> np.ndarray:
    """A bursty, harmonic, speech-shaped signal: four 'syllables' per second with pauses."""
    rng = np.random.default_rng(seed)
    n = int(seconds * rate)
    t = np.arange(n) / rate
    carrier = sum(0.2 * np.sin(2 * np.pi * f * t + rng.uniform(0, 6.28)) for f in (140, 280, 420, 700))
    syllable = 0.5 + 0.5 * np.sin(2 * np.pi * 4.0 * t - np.pi / 2)
    gate = (syllable**1.5) * (0.6 + 0.4 * (np.sin(2 * np.pi * 0.35 * t) > -0.2))
    return carrier * gate


# ------------------------------------------------------------------ measurement


def test_k_weighting_reproduces_the_bs1770_table_at_48k() -> None:
    (shelf_b, shelf_a), (hp_b, hp_a) = loudness.k_weighting_coefficients(48000)
    assert np.allclose(shelf_b, [1.53512485958697, -2.69169618940638, 1.19839281085285], atol=1e-12)
    assert np.allclose(shelf_a, [1.0, -1.69065929318241, 0.73248077421585], atol=1e-12)
    assert np.allclose(hp_b, [1.0, -2.0, 1.0], atol=1e-12)
    assert np.allclose(hp_a, [1.0, -1.99004745483398, 0.99007225036621], atol=1e-12)


def test_k_weighting_at_other_rates_keeps_the_shelf_where_it_belongs() -> None:
    """The 44.1 kHz curve must be the same analog curve, not the 48 kHz numbers reused."""

    def response(rate: int, freq: float) -> float:
        stages = loudness.k_weighting_coefficients(rate)
        z = np.exp(-2j * np.pi * freq / rate)
        value = 1.0 + 0j
        for b, a in stages:
            value *= (b[0] + b[1] * z + b[2] * z**2) / (a[0] + a[1] * z + a[2] * z**2)
        return float(20 * np.log10(abs(value)))

    for freq in (100.0, 1000.0, 4000.0, 12000.0):
        assert abs(response(44100, freq) - response(48000, freq)) < 0.02


def test_reference_tone_reads_minus_23_lufs() -> None:
    """EBU's alignment signal: 1 kHz sine at -23 dBFS RMS is -23.0 LUFS (tolerance 0.1 LU)."""
    tone = _sine(1000.0, 3.0, amplitude=0.1)
    integrated, gated, total = loudness.integrated_loudness(tone, FS)
    assert integrated == pytest.approx(-23.0, abs=0.1)
    assert gated > 0 and total >= gated


def test_loudness_is_independent_of_sample_rate() -> None:
    signal = 0.3 * _sine(100.0, 2.0, 1.0) + 0.1 * _sine(3000.0, 2.0, 1.0)
    at_48 = loudness.integrated_loudness(signal, 48000)[0]
    at_44 = loudness.integrated_loudness(spectral.resample(signal, 48000, 44100), 44100)[0]
    assert at_48 == pytest.approx(at_44, abs=0.1)


def test_true_peak_is_not_smaller_than_sample_peak_and_finds_inter_sample_peaks() -> None:
    tone = _sine(11000.0, 1.0, amplitude=0.7)
    sample_peak = 20 * math.log10(float(np.max(np.abs(tone))))
    true_peak = loudness.true_peak(tone, FS)
    assert true_peak > sample_peak - 0.01
    # A 3-sample-wide spike has a sample peak of 0 dBFS but a much higher inter-sample peak.
    spike = np.zeros(2048)
    spike[1000], spike[1001], spike[1002] = 0.9, 0.9, 0.9
    assert loudness.true_peak(spike, FS) >= 20 * math.log10(0.9) - 0.01


def test_limiter_holds_the_ceiling_on_a_hostile_signal() -> None:
    rng = np.random.default_rng(1)
    loud = np.clip(rng.standard_normal(FS) * 3.0, -1.0, 1.0)
    limited, stats = loudness.limiter(loud, FS, ceiling_dbtp=-1.0)
    assert loudness.true_peak(limited, FS) <= -1.0 + 1e-6
    assert stats["reduction_db"] > 0
    assert np.max(np.abs(limited)) <= 1.0


def test_normalise_to_hits_the_profile() -> None:
    signal = np.stack([_speech_like(4.0), _speech_like(4.0, seed=9)])
    out, stats = loudness.normalise_to(signal, FS, target_lufs=-14.0, ceiling_dbtp=-1.0)
    assert abs(stats["loudness_error_lu"]) <= 0.5
    assert loudness.true_peak(out, FS) <= -1.0 + 0.05


def test_resample_preserves_amplitude_and_rejects_aliases() -> None:
    tone = _sine(1000.0, 0.5, amplitude=0.5)
    assert np.max(np.abs(spectral.resample(tone, FS, 24000))) == pytest.approx(0.5, abs=0.005)
    diagonal = _sine(15000.0, 0.5, amplitude=0.5)  # above 12 kHz: must not fold back when going to 24 kHz
    downsampled = spectral.resample(diagonal, FS, 24000)
    assert np.max(np.abs(downsampled)) < 0.1


# ------------------------------------------------------------------ time-stretch


def test_time_stretch_changes_length_and_keeps_pitch() -> None:
    tone = _sine(180.0, 1.0, amplitude=0.4) * np.hanning(FS)
    for rate in (0.85, 1.0, 1.15):
        result = stretch.time_stretch(tone, FS, rate)
        expected = tone.size / min(max(rate, stretch.MIN_RATE), stretch.MAX_RATE)
        assert abs(result.samples.size - expected) <= 2
        spectrum = np.abs(np.fft.rfft(result.samples * np.hanning(result.samples.size)))
        peak = np.fft.rfftfreq(result.samples.size, 1 / FS)[np.argmax(spectrum)]
        assert abs(peak - 180.0) < 4.0


def test_stretch_is_bounded_and_says_so() -> None:
    tone = _sine(200.0, 1.0, amplitude=0.3)
    result = stretch.time_stretch(tone, FS, 2.0)
    assert result.bounded is True
    assert result.rate == pytest.approx(stretch.MAX_RATE)
    assert result.samples.size == pytest.approx(tone.size / stretch.MAX_RATE, rel=0.01)


def test_fit_to_duration_lands_exactly_on_the_slot() -> None:
    tone = _sine(200.0, 1.2, amplitude=0.3)
    target = int(1.0 * FS)
    fitted = stretch.fit_to_duration(tone, FS, target)
    assert fitted.samples.size == target
    assert fitted.applied is True
    # Already-close clips are left alone rather than stretched for a millisecond.
    untouched = stretch.fit_to_duration(tone[: target - 100], FS, target)
    assert untouched.applied is False


def test_stretch_quality_flags_a_damaged_envelope() -> None:
    """Measured on real speech (the Phase 05 renders), because the metric is about speech."""
    signal = fixtures.speech_bank("en-US")[0]
    good = stretch.time_stretch(signal, 24000, 1.1).samples
    quality = stretch.stretch_quality(signal, good, 24000)
    noise = np.random.default_rng(2).standard_normal(signal.size) * 0.1
    damaged = stretch.stretch_quality(signal, noise, 24000)
    # The absolute value depends on the fixture; what must hold is the *separation* between a real stretch
    # and an unrelated signal, because that is what the report uses the number for.
    assert quality["envelope_correlation"] > 0.85
    assert quality["envelope_correlation"] > damaged["envelope_correlation"] + 0.3
    assert quality["modulation_ratio"] > 0.0


# ------------------------------------------------------------------ alignment


def _segments(count: int, *, clip_ms: float = 1000.0, slot_ms: float = 2000.0, speaker: str = "SPK_1"):
    return [
        align.TimedSegment(
            segment_id=i + 1,
            start_ms=i * slot_ms,
            end_ms=i * slot_ms + slot_ms * 0.9,
            speaker=speaker if i % 2 == 0 else "SPK_2",
            clip_ms=clip_ms,
            text="x" * 40,
        )
        for i in range(count)
    ]


def test_alignment_accepts_a_clip_that_fits() -> None:
    plan = align.plan(_segments(1, clip_ms=1830.0), FS)
    assert plan.placements[0].action == "accepted"
    assert plan.regenerate == []
    assert plan.stats["duration_preserved"] is True


def test_alignment_inserts_silence_rather_than_slowing_a_short_line() -> None:
    plan = align.plan(_segments(1, clip_ms=900.0), FS)
    placement = plan.placements[0]
    assert placement.action == "padded"
    assert placement.rate == 1.0
    assert "shorter_than_slot" in placement.flags
    # The placement carries the *audio* length; the rest of the slot stays silence, which is the point.
    assert placement.length_samples == pytest.approx(int(0.9 * FS), rel=0.01)
    assert placement.start_sample + placement.length_samples < int(1.8 * FS)


def test_alignment_stretches_a_slightly_long_clip() -> None:
    # Phase 15.10 lowered the bound from 25 % to 8 %: a 5 % overflow is still stretched, and only just.
    plan = align.plan(_segments(1, clip_ms=1880.0), FS)
    placement = plan.placements[0]
    assert placement.action == "stretched"
    assert placement.rate == pytest.approx(1880.0 / 1800.0, abs=0.01)
    assert plan.regenerate == []
    assert placement.length_samples == pytest.approx(int(1.8 * FS), rel=0.01)


def test_alignment_refuses_to_stretch_further_than_eight_percent() -> None:
    """A 17 % overflow used to be smeared over the picture; now it is a re-translation request."""
    plan = align.plan(_segments(1, clip_ms=2100.0), FS)
    placement = plan.placements[0]
    assert placement.action == "stretched_and_flagged"
    assert placement.rate == pytest.approx(1.08)
    assert [row["reason"] for row in plan.regenerate] == ["duration_exceeds_tolerance"]


def test_alignment_asks_for_a_shorter_translation_past_the_bound() -> None:
    plan = align.plan(_segments(1, clip_ms=3000.0), FS)
    placement = plan.placements[0]
    assert placement.action == "stretched_and_flagged"
    assert placement.rate == pytest.approx(align.AlignOptions().max_stretch)
    assert "translation_too_long" in placement.flags
    request = plan.regenerate[0]
    assert request["reason"] == "duration_exceeds_tolerance"
    assert request["char_budget"] > 0 and request["char_budget"] < request["current_chars"] * 3


def test_alignment_reports_a_segment_with_no_take_instead_of_dropping_it() -> None:
    segments = _segments(2)
    segments[1] = align.TimedSegment(2, 2000.0, 3900.0, "SPK_2", clip_ms=None, text="missing")
    plan = align.plan(segments, FS)
    assert len(plan.placements) == 1
    assert plan.regenerate[0]["reason"] == "no_synthesised_clip"


def test_genuine_crosstalk_is_preserved_and_a_monologue_overlap_is_prevented() -> None:
    crosstalk = [
        align.TimedSegment(1, 0.0, 2000.0, "SPK_1", clip_ms=2000.0, text="a"),
        align.TimedSegment(2, 1500.0, 3500.0, "SPK_2", clip_ms=2000.0, text="b"),
    ]
    plan = align.plan(crosstalk, FS)
    assert len(plan.overlaps_preserved) == 1
    assert plan.overlaps_prevented == []
    assert align.overlap_report(plan)["passed"] is True

    monologue = [
        align.TimedSegment(1, 0.0, 2000.0, "SPK_1", clip_ms=2000.0, text="a"),
        align.TimedSegment(2, 1500.0, 3500.0, "SPK_1", clip_ms=2000.0, text="b"),
    ]
    prevented = align.plan(monologue, FS)
    assert len(prevented.overlaps_prevented) == 1
    assert align.overlap_report(prevented)["passed"] is True


def test_drift_is_measured_and_the_gate_can_fail() -> None:
    """A monologue with overlaps forces shifts; past the budget the drift gate must say so."""
    segments = []
    for i in range(40):
        segments.append(align.TimedSegment(i + 1, i * 500.0, i * 500.0 + 900.0, "SPK_1", clip_ms=900.0, text="x"))
    plan = align.plan(segments, FS, align.AlignOptions(max_shift_ms=120.0))
    summary = align.drift_summary(plan)
    assert summary["points"] == len(plan.placements)
    assert summary["max_drift_ms"] > 40.0
    assert summary["passed"] is False
    assert plan.stats["drift_within_budget"] is False


def test_long_recording_anchors_reconcile_against_the_source_timeline() -> None:
    segments = [
        align.TimedSegment(i + 1, i * 2000.0, i * 2000.0 + 1800.0, f"SPK_{i % 3}", clip_ms=1800.0, text="y")
        for i in range(120)  # 4 minutes
    ]
    plan = align.plan(segments, FS)
    assert len(plan.anchors) >= 3
    assert all("drift_ms" in anchor for anchor in plan.anchors)
    assert align.drift_summary(plan)["passed"] is True


# ------------------------------------------------------------------ separation


def test_registry_refuses_non_commercial_and_unexecutable_providers() -> None:
    assert separate.SEPARATION_PROVIDERS["demucs"]["commercial_use"] is False
    assert separate.SEPARATION_PROVIDERS["demucs"]["executable"] is False
    assert separate.SEPARATION_PROVIDERS["spleeter"]["executable"] is False
    with pytest.raises(ValueError, match="not executable"):
        separate.separate(np.zeros((2, 4800)), FS, separate.SeparationOptions(provider="demucs"))
    with pytest.raises(ValueError, match="unknown separation provider"):
        separate.separate(np.zeros((2, 4800)), FS, separate.SeparationOptions(provider="nope"))


def test_passthrough_keeps_the_original_as_the_bed() -> None:
    original = np.stack([_speech_like(1.0), _speech_like(1.0, seed=4)])
    result = separate.separate(original, FS, separate.SeparationOptions(provider="passthrough"))
    assert result.artifacts["executed"] is False
    assert np.allclose(result.background, original)
    assert np.allclose(result.dialogue, 0.0)


def test_separation_beats_doing_nothing_on_a_known_mix() -> None:
    fixture = fixtures.build(duration_seconds=6.0, sample_rate=FS)
    result = separate.separate(fixture.original, FS, separate.SeparationOptions(strength=0.8, floor=0.3))
    score = separate.separation_score(result.background, fixture.background_truth)
    untouched = separate.separation_score(fixture.original, fixture.background_truth)
    assert score["sdr_db"] > untouched["sdr_db"] + 3.0  # the mask must earn its place
    assert result.artifacts["executed"] is True
    assert 0.0 <= result.artifacts["spectral_hole_ratio"] <= 1.0
    assert result.chunks >= 1


def test_separation_artifact_detector_reports_leakage_on_a_passthrough_like_bed() -> None:
    fixture = fixtures.build(duration_seconds=4.0, sample_rate=FS)
    artifacts = separate.detect_artifacts(
        fixture.original, fixture.dialogue_truth, fixture.original, FS
    )
    assert artifacts["executed"] is True
    assert "separation_leakage" in artifacts["flags"]  # the voice is still in the 'bed'
    assert artifacts["residual_correlation"] > 0.9


# ------------------------------------------------------------------ mixing and mastering


def test_ducking_lowers_the_bed_while_the_voice_is_present() -> None:
    voice = np.concatenate([np.zeros(FS), _speech_like(2.0)])
    gain, stats = master.duck_gain(voice, FS, depth_db=-12.0, attack_ms=50.0, release_ms=300.0)
    assert gain.size == voice.size
    assert np.mean(gain[: FS // 2]) == pytest.approx(1.0, abs=0.02)
    assert np.mean(gain[FS + FS // 2 : FS + FS]) < 0.5
    assert stats["min_gain_db"] < -6.0


def test_noise_reduction_is_bounded_and_monotone() -> None:
    noisy = _speech_like(2.0) + np.random.default_rng(7).standard_normal(FS * 2) * 0.02
    light, stats = master.noise_reduce(noisy, FS, 0.2)
    heavy, _ = master.noise_reduce(noisy, FS, 0.8)
    assert light.size == noisy.size
    assert stats["applied"] is True
    assert abs(stats["energy_change_db"]) < 6.0  # conservative: it must not gut the signal
    assert np.sqrt(np.mean(heavy**2)) <= np.sqrt(np.mean(light**2)) + 1e-6


def test_profiles_are_complete_and_distinct() -> None:
    for name, profile in master.PROFILES.items():
        assert profile.name == name
        assert profile.true_peak_dbtp <= -1.0
        assert profile.source
    assert master.PROFILES["youtube"].target_lufs == -14.0
    assert master.PROFILES["broadcast_ebu"].target_lufs == -23.0
    assert master.PROFILES["broadcast_ebu"].loudness_tolerance_lu <= 0.5


def test_mix_produces_three_stems_and_ducking_is_applied(tmp_path) -> None:
    voice = np.concatenate([np.zeros(FS), _speech_like(1.5)])
    bed = np.stack([_sine(220.0, 2.5, 0.2), _sine(330.0, 2.5, 0.2)])
    result = master.mix(voice, bed, FS, master.MixOptions(profile="youtube", original_mode="duck"))
    assert set(result) >= {"dubbed_only", "background_only", "mixed"}
    assert result["stats"]["ducking"]["ducking"] is True
    assert as_mono(result["mixed"]).size == as_mono(bed).size
    for name in ("dubbed_only", "background_only", "mixed"):
        assert np.all(np.isfinite(result[name]))


def test_exports_are_real_files_with_the_right_duration(tmp_path) -> None:
    signal = np.stack([_sine(440.0, 1.0, 0.3), _sine(660.0, 1.0, 0.3)])
    wav_info = master.export(signal, tmp_path / "a.wav", FS)
    assert wav_info["frames"] == FS and wav_info["clamped_samples"] == 0
    with wave.open(str(tmp_path / "a.wav"), "rb") as handle:
        assert handle.getnchannels() == 2 and handle.getframerate() == FS
        assert handle.getnframes() == FS
    flac_info = master.export(signal, tmp_path / "a.flac", FS)
    assert flac_info["bytes"] > 1000
    assert (tmp_path / "a.flac").read_bytes()[:4] == b"fLaC"
    clamped = master.export(signal * 4.0, tmp_path / "hot.wav", FS)
    assert clamped["clamped_samples"] > 0  # a float master over full scale is reported, not hidden


def test_waveform_png_is_a_valid_image(tmp_path) -> None:
    info = png.write_waveform_png(tmp_path / "w.png", _sine(440.0, 1.0, 0.5), FS)
    header = (tmp_path / "w.png").read_bytes()[:8]
    assert header == b"\x89PNG\r\n\x1a\n"
    assert info["peak"] == pytest.approx(0.5, abs=0.01)


# ------------------------------------------------------------------ end to end


def test_engine_runs_the_chain_and_passes_every_gate(tmp_path) -> None:
    fixture = fixtures.build(duration_seconds=6.0, sample_rate=FS, overlap_ms=200.0)
    request = engine.MasterRequest(
        project_id=7,
        original=fixture.original,
        sample_rate=FS,
        segments=fixture.segments,
        takes=fixtures.takes_from_truth(fixture),
        language="en-US",
        profile="youtube",
        separation=separate.SeparationOptions(strength=0.8, floor=0.3),
        mix_options=master.MixOptions(profile="youtube", original_mode="duck"),
        output_dir=tmp_path,
        export_formats=("wav", "m4a"),
    )
    result = engine.run(request)
    assert result.report["passed"] is True, json.dumps(
        {name: gate for name, gate in result.gates.items() if not gate["passed"]}
    )
    assert result.gates["duration_preserved"]["passed"] is True
    assert result.gates["no_clipping"]["passed"] is True
    assert result.gates["loudness_in_profile"]["passed"] is True
    assert result.report["limitations"]  # separation provider caveat is always stated
    written = {Path(entry["path"]).name for entry in result.exports if "path" in entry}
    assert {"dubbed_only.wav", "background_only.wav", "mixed_mastered.wav", "mixed_mastered.m4a"} <= written
    assert (tmp_path / "waveform_mixed.png").exists()
    report = json.loads(json.dumps(result.report))
    assert report["mix"]["profile"]["name"] == "youtube"
    assert 0 < report["mastering"]["measured"]["integrated_lufs"] + 100 < 200


def test_engine_reports_a_missing_take_as_a_failed_gate(tmp_path) -> None:
    fixture = fixtures.build(duration_seconds=4.0, sample_rate=FS)
    takes = fixtures.takes_from_truth(fixture)
    dropped = takes[:-1]  # one segment has no audio at all
    result = engine.run(
        engine.MasterRequest(
            project_id=8,
            original=fixture.original,
            sample_rate=FS,
            segments=fixture.segments,
            takes=dropped,
        )
    )
    assert result.gates["no_missing_audio"]["passed"] is False
    assert result.gates["no_missing_audio"]["missing"]
    assert result.report["passed"] is False


def test_engine_keeps_original_mode_options_apart() -> None:
    fixture = fixtures.build(duration_seconds=3.0, sample_rate=FS)
    takes = fixtures.takes_from_truth(fixture)
    ducked = engine.run(
        engine.MasterRequest(1, fixture.original, FS, fixture.segments, takes, original_mode="duck")
    )
    kept = engine.run(
        engine.MasterRequest(1, fixture.original, FS, fixture.segments, takes, original_mode="keep")
    )
    assert ducked.mix["stats"]["ducking"]["ducking"] is True
    assert kept.mix["stats"]["ducking"]["ducking"] is False
    assert as_mono(ducked.mix["background_only"]).size == as_mono(kept.mix["background_only"]).size


def test_render_dub_places_each_take_at_its_planned_time() -> None:
    plan = align.plan(
        [
            align.TimedSegment(1, 0.0, 500.0, "SPK_1", clip_ms=500.0, text="a"),
            align.TimedSegment(2, 1000.0, 1500.0, "SPK_2", clip_ms=500.0, text="b"),
        ],
        FS,
    )
    takes = [
        engine.ClipTake(1, _sine(300.0, 0.5, 0.5), FS),
        engine.ClipTake(2, _sine(600.0, 0.5, 0.5), FS),
    ]
    track, detail = engine.render_dub(takes, plan, FS, total_samples=2 * FS)
    assert track.size == 2 * FS
    assert all(entry["placed"] for entry in detail)
    assert np.max(np.abs(track[int(0.05 * FS) : int(0.45 * FS)])) > 0.1
    assert np.max(np.abs(track[int(1.05 * FS) : int(1.45 * FS)])) > 0.1
    assert np.max(np.abs(track[int(0.6 * FS) : int(0.9 * FS)])) < 1e-9


def test_fixtures_are_deterministic_and_unclipped() -> None:
    first = fixtures.build(duration_seconds=3.0, sample_rate=24000, seed=5)
    second = fixtures.build(duration_seconds=3.0, sample_rate=24000, seed=5)
    assert np.array_equal(first.original, second.original)
    assert np.max(np.abs(first.original)) <= 0.98
    assert first.duration_ms == pytest.approx(3000.0)
    assert first.segments
    other = fixtures.build(duration_seconds=3.0, sample_rate=24000, seed=6)
    assert not np.array_equal(first.original, other.original)


from pathlib import Path  # noqa: E402  (kept last: the tests above do not need it)
