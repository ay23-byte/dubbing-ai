# Phase 16 — how the acceptance harness is run

Phase 16 is judged on a 25-cell language × duration matrix, 25 additional scenarios, and **three consecutive
complete passes** over unchanged code and unchanged fixtures. This file records the exact commands, so a reader can
reproduce a pass or see how a cell was declared blocked.

## Registered before execution

| File | What it is |
|---|---|
| `docs/phase16/thresholds.json` | 34 gates, registered before any case ran; inherits every Phase 15 gate unchanged and records that file's sha256 |
| `docs/phase16/THRESHOLDS.md` | the same registration in prose, including the rules about not weakening a gate and not turning a failure into a skip |

## Harness

`worker/dubverse_worker/qa/phase16.py` — capability preflight, feasibility per cell, the three passes, the 25
scenarios, and the scorecard. `worker/dubverse_worker/qa/continuous.py` — continuous (never tiled) long-form
fixtures, because a 15-minute cell built by looping a 30-second excerpt measures those thirty seconds.

```bash
cd worker
export TTS_KOKORO_MODEL=/home/user/models/kokoro/kokoro-v1.0-q8.onnx
export TTS_KOKORO_VOICES=/home/user/models/kokoro/voices-v1.0.npz
export ASR_PROVIDER=pocketsphinx TTS_PROVIDER=kokoro

python -m dubverse_worker.qa.phase16 preflight --out docs/phase16/acceptance   # what the host can do
python -m dubverse_worker.qa.phase16 matrix    --out docs/phase16/acceptance   # 25 cells, each with a reason
python -m dubverse_worker.qa.phase16 run       --out docs/phase16/acceptance --passes 3 --seconds 30,120
python -m dubverse_worker.qa.phase16 scenarios --out docs/phase16/acceptance
python -m dubverse_worker.qa.phase16 scorecard --out docs/phase16/acceptance
```

Every command writes its own artefacts: `PREFLIGHT.json`, `MATRIX.json`, `pass-N/PASS.json`, `pass-N/work/<case>.json`,
`SCENARIOS.json`, `SCORECARD.json` and an evidence manifest with a digest per file.

## Fixture parameters

`qa/continuous.build_continuous_audio` takes two parameters that turn a scenario from "blocked for want of material"
into a test:

| Parameter | What it does | Used by |
|---|---|---|
| `rate=1.30` / `rate=0.85` | re-synthesises the same script faster or slower; the rate and the measured words-per-minute are written into the manifest | 16.05 fast speech (184 wpm), 16.06 slow speech (152 wpm) |
| `music_db=-15.0` | mixes a bed generated in this repository (four chords, plucked envelopes) that many dB under the narration's own RMS, recording the measured ratio | 16.08 music bed |

Nothing here is a licensed third-party asset, and every manifest says so. The point is that the pipeline is exercised
on fast delivery, slow delivery and a bed under the voice instead of those scenarios being excused.

## Probe kinds

| Kind | What it proves |
|---|---|
| `acceptance` | the whole production pipeline produced a verified export |
| `pytest` / `vitest` | production code exercised through its own suite |
| `rlimit` | the pipeline run under an imposed address-space cap fails reportably and recovers when the cap is lifted |
| `blocked` | a capability is missing; the reason is written down and the gate stays BLOCKED |

## Cell status vocabulary

| Status | Meaning |
|---|---|
| `RUNNABLE` / `NOT_EXECUTED` | the host could run it, but this invocation did not; **not coverage** |
| `BLOCKED` | a measured capability is missing, with the exact reason in `reason` |
| `COMPLETE`, `PARTIAL`, `FAILED`, `ERROR` | the case ran; its verdicts live in the case record |

A blocked cell is never counted as a pass, and a cell that is executable but unrun is never reported as coverage.

## Why the passes were run with `MALLOC_ARENA_MAX=1`

A 120-second case reaches a 2.25 GB resident peak in the mix stage and was OOM-killed on this 3.9 GB host while
glibc held freed arenas. With `MALLOC_ARENA_MAX=1` and explicit trim thresholds the same case completes. The
environment is identical across the three passes, and the setting is recorded here because a reader comparing these
numbers with a run made without it should expect the difference.

## Resource measurement

Peak resident memory is taken per stage (`ru_maxrss` after each production stage) and per case, so a report can say
*where* the memory goes rather than only how much. `processing_seconds_per_audio_minute` is wall time divided by
minutes of programme, which is the real-time factor on the same axis as the registered gate.
