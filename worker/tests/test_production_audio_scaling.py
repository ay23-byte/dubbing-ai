"""Regression tests for bounded audio working sets (no provider or media fixtures)."""
import numpy as np
from dubverse_worker.audio import loudness, master, spectral


def test_batched_stft_matches_direct_transform():
    x = np.random.default_rng(8).normal(0, 0.1, 200_000)
    fft, hop = 1024, 256
    padded = np.concatenate([x[:fft // 2][::-1], x, x[-fft // 2:][::-1]])
    frames = np.lib.stride_tricks.sliding_window_view(padded, fft)[::hop]
    reference = np.fft.rfft(frames * spectral.hann(fft), axis=1)
    actual = spectral.stft(x, n_fft=fft, hop=hop)
    np.testing.assert_allclose(actual, reference, atol=1e-12)
    np.testing.assert_allclose(spectral.istft(actual, n_fft=fft, hop=hop, length=len(x)), x, atol=1e-9)


def test_batched_loudness_blocks_match_direct_energy():
    x = np.random.default_rng(9).normal(0, 0.1, (2, 100_000))
    block, hop, rate = 1200, 300, 16000
    expected = sum(
        np.mean(np.lib.stride_tricks.sliding_window_view(loudness.k_weight(ch, rate), block)[::hop] ** 2, axis=1)
        for ch in x
    )
    np.testing.assert_allclose(loudness._channel_energies(x, rate, block, hop), expected, atol=1e-14)


def test_noise_reduction_bounds_analysis_window(monkeypatch):
    rate = 16000
    x = np.random.default_rng(10).normal(0, 0.05, rate * 20 + 13)
    calls = []
    original = master.stft

    def spy(signal, **kwargs):
        calls.append(len(signal))
        return original(signal, **kwargs)

    monkeypatch.setattr(master, 'stft', spy)
    out, report = master.noise_reduce(x, rate, 0.25)
    assert len(calls) >= 3
    assert max(calls) <= rate * 8
    assert out.shape == x.shape
    assert np.isfinite(out).all()
    assert report['applied']
    assert report['energy_change_db'] <= 0.0


def test_ducking_short_and_partial_frames():
    for size in (20, 161, 321):
        gain, report = master.duck_gain(np.full(size, 0.3), 16000, depth_db=-9, attack_ms=60, release_ms=320)
        assert len(gain) == size
        assert np.isfinite(gain).all()
        assert (gain < 1.0).all()
        assert report['ducking']
