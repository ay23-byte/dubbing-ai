# Phase 06 — audio timing, separation and mastering

**Status: executed on real media, end to end, with every number measured on the delivered files.**
Produced by `worker/dubverse_worker/audio/evaluate.py`; the raw evidence (including audio, waveform images and
every gate) is `docs/phase06/report.json` and `docs/phase06/audio/`.

```bash
cd worker
.venv/bin/python -m dubverse_worker.audio.evaluate            # ~4 min, writes docs/phase06/
```

## 1. What ran

| Case | Fixture | Rate | Wall | RTF | Segments | Result |
|---|---|---|---|---|---|---|
| `short` | 20 s clip, 700 ms crosstalk injected, takes +6 % | 48 kHz | 13.3 s | 0.66 | 5 | **all gates pass** |
| `long` | 240 s recording, 500 ms crosstalk, takes +10 % | 24 kHz | 120.4 s | 0.50 | 56 | **all gates pass**, 3 drift anchors |
| `long_stressed` | 120 s, one speaker everywhere, 350 ms overlaps | 24 kHz | 56.9 s | 0.47 | 31 | **drift gate fails — as designed** |

The third case exists to prove the drift gate is not vacuous: with a diarization that makes every line the
same speaker, overlapping lines must be pushed apart, error accumulates, and the gate reports **270 ms of
drift** against a 40 ms budget. A gate that has never failed has not been tested.

Fixtures: dialogue is **real Kokoro speech** from the Phase 05 renders, placed at known timestamps; music and
ambience are synthesised, so the true background is known exactly and separation can be scored. This is a
fixture, not a film — say so when quoting the SDR numbers.

## 2. Separation

Demucs is **not used**: its code is MIT but the pretrained weights are released for scientific purposes only,
and a commercial dub cannot ship output derived from them. Spleeter's weights need TensorFlow and live on
GitHub releases, which this environment cannot reach. Both verdicts (with rerun commands) are in
`SEPARATION_PROVIDERS` and in the report; asking for them reports *not executed* rather than falling back
silently.

What runs is `spectral-mask-v1`, written here: centre salience × harmonic sustain × **burstiness** (the
relative standard deviation of a bin's envelope over 1.4 s — speech is on-and-off, a pad is not), floored so
ambience survives under the voice, and blended by a strength control.

| Case | Bed SDR | Voice SDR | Bed vs. untouched mix | Leakage | Spectral holes | Pumping |
|---|---|---|---|---|---|---|
| `short` | **11.63 dB** | 9.53 dB | +11.6 dB better | 3.21 dB | 0.14 % | 4.54 dB |
| `long` | **12.01 dB** | 9.49 dB | +12.0 dB better | 3.09 dB | 0.14 % | 4.97 dB |
| `long_stressed` | 11.81 dB | 9.49 dB | +11.8 dB better | 3.01 dB | 0.14 % | 4.94 dB |

Scale-invariant SDR against the known background. No artifact flag fired (thresholds: leakage > 6 dB, holes
> 25 %, pumping > 12 dB) — near-zero spectral holes is the point of the mask floor: the bed is quieter under
the voice, not carved out. Residual dialogue/background correlation is 0.37–0.40, i.e. the mask removes most
of the voice but not all of it; the report states that rather than reporting a clean split.

## 3. Timing

| Case | Placed | Stretched | Regeneration asked | Crosstalk preserved | Overlaps prevented | Max drift | Duration preserved |
|---|---|---|---|---|---|---|---|
| `short` | 5/5 | 0 | 0 | 0 | 0 | **0.0 ms** | yes (20 000 ms) |
| `long` | 56/56 | 0 | 0 | **9** | 0 | **0.0 ms** | yes (240 000 ms) |
| `long_stressed` | 31/31 | 0 | 0 | 0 | **3** | **270 ms** | plan 120 120 ms → delivered trimmed to 120 000 ms |

* **Fit ladder**: accept (≤ 8 % mismatch) → time-stretch (bounded at 1.25×, WSOLA, pitch measured unchanged
  at 180 Hz in tests) → ask for a shorter translation with an explicit character budget. A *short* line is
  never slowed to fill its slot: the pause goes after the take instead, and the placement says
  `shorter_than_slot`.
* **Genuine crosstalk preserved**: 9 overlaps in the long case, all between different speakers that
  overlapped in the source, kept and listed. One speaker overlapping themselves is prevented (a shifted start,
  or a shortened tail) because it cannot happen in a real recording.
* **Drift**: re-anchored every 60 s against the source timeline; zero drift in the two deliverable cases
  because starts are never moved, and 270 ms in the stressed case, which is exactly what the gate is for.

## 4. Mixing and mastering

| Case | Profile | Integrated | Error | True peak | Ceiling | Clipping | Limiter | Level spread |
|---|---|---|---|---|---|---|---|---|
| `short` | `youtube` | **−14.03 LUFS** | 0.03 LU | **−1.00 dBTP** | −1.0 | 0 samples | 0.0 dB | 2.01 LU (5 segs) |
| `long` | `broadcast_ebu` | **−23.00 LUFS** | 0.00 LU | −5.81 dBTP | −1.0 | 0 samples | 0.0 dB | 2.05 LU (56 segs) |
| `long_stressed` | `podcast` | **−16.00 LUFS** | 0.00 LU | −1.83 dBTP | −1.0 | 0 samples | 0.0 dB | 4.45 LU (31 segs) |

* **Ducking** engaged in every case (−9 dB / −7 dB / −12 dB depth, 96–99.8 % of the timeline ducked against a
  soft knee), so the bed moves with the dialogue instead of competing with it.
* **Noise reduction** ran conservatively on the bed (0.20–0.30 amount) and changed its energy by only
  0.13–0.21 dB — that is the intended behaviour; the number is reported so nobody has to guess.
* **Broadcast headroom**: the `long` master sits 4.8 dB below its true-peak ceiling. That is correct for an
  EBU master driven to −23 LUFS on dialogue-heavy material — the laser is the loudness target, not the peak.
* **Level consistency** is 2.01 LU across the 5 short segments, inside the 3 LU tolerance; the stressed case
  reaches 4.45 LU and is reported as a limitation by design.
* **Loudness measurement** is BS.1770-4 with K-weighting derived from the analog prototype (a 1 kHz/−23 dBFS
  tone reads −23.004 LUFS), 4× oversampled true peak, and the limiter verified to hold −1.0 dBTP on a hostile
  signal.

## 5. Deliverables

`docs/phase06/audio/{short,long,long_stressed}/`

| File | Purpose |
|---|---|
| `dubbed_only.wav/.flac` | the new voice alone, limited to the profile ceiling |
| `background_only.wav/.flac` | the separated bed (music + ambience) after noise reduction and ducking |
| `mixed_mastered.wav/.flac/.m4a` | the deliverable: mixed, loudness-normalised to the profile, true-peak limited |
| `waveform_original/background/dubbed_only/mixed.png` | min/max envelope renderings, with the speech regions marked |

M4A (AAC) and FLAC are muxed through PyAV, which is already a worker dependency; WAV is written directly.
Long-form cases export FLAC/M4A instead of 16-bit WAV purely to keep the repository small — the samples are
identical.

## 6. Quality gates

| Gate | Measurement | short | long | long_stressed |
|---|---|---|---|---|
| `no_missing_audio` | every expected segment placed, finite, non-silent | ✅ | ✅ | ✅ |
| `no_unintended_overlap` | no overlap between speakers that did not overlap in the source | ✅ | ✅ | ✅ |
| `no_cumulative_drift` | max \|drift\| ≤ 40 ms | ✅ 0.0 ms | ✅ 0.0 ms | ❌ 270 ms *(by design)* |
| `no_clipping` | zero samples at full scale in any delivered file | ✅ | ✅ | ✅ |
| `loudness_in_profile` | integrated ±tolerance, true peak ≤ ceiling | ✅ | ✅ | ✅ |
| `duration_preserved` | delivered length equals source length | ✅ | ✅ | ✅ |

The engine also fails `no_missing_audio` when a take is absent — asserted in the test suite, not just in this
evaluation, because a silently dropped line is the defect a listener notices first.

## 7. What is not delivered, and why

* **Speech separation models**: none are executable here with a commercial licence (Demucs weights are
  research-only, Spleeter unreachable). The in-repo spectral mask is measurably useful (≈12 dB SDR against a
  known bed) and measurably not Demucs; a film mixed with a centred vocal will leak.
* **Video mux / lip-sync / background preservation at full quality**: out of scope for this phase's brief
  (audio timing, separation, mastering) and still absent from the product — a dubbed MP4 does not exist yet.
* **Recorded-corpus evaluation**: no corpus, no microphone. Every number here is from fixtures whose ground
  truth is known, which measures the algorithm but not the world.
* **HTTP surface**: Phase 06 adds no route. The engine is a worker library plus a CLI; wiring it into the
  project API is Phase 08 work, and claiming an endpoint that does not exist would be worse than saying so.
