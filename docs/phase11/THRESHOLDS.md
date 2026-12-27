# Phase 11 — quality thresholds, registered before the acceptance run

**These thresholds were written and committed before any Phase 11 acceptance case was executed.**
They are reproduced machine-readably in `docs/phase11/thresholds.json`, whose SHA-256 is recorded in
every run manifest, so a later edit is visible as a different digest.

The rule the QA phase follows: a metric that cannot be measured is `BLOCKED`, never `PASS`; a metric
that misses its threshold is `FAIL`, and the failure is reported rather than explained away by moving
the line.

## Why these numbers

| Metric | Threshold | Justified by |
| --- | --- | --- |
| ASR word error rate | ≤ 0.60 | Phase 03 measured 0.21–0.50 for PocketSphinx on the two vendored LibriVox excerpts. The acceptance corpus tiles those excerpts, so the recogniser sees the same acoustics; 0.60 leaves room for tile joints without accepting a recogniser twice as bad as the shipped one. |
| ASR character error rate | ≤ 0.35 | Same corpus; CER is the tie-breaker because word tokenisation inflates English WER. |
| Number preservation | ≥ 0.80 recall | Numbers are what a viewer checks; the en-US language model covers the fixture digits. |
| Name preservation | ≥ 0.80 recall | Same reasoning: proper nouns survive only if audio and model agree. |
| Synthesised speech lexical CER | ≤ 0.45 | The dub is re-recognised with the same 0.21–0.50-WER engine, so the round trip cannot be cleaner than recognition. This is a comprehension floor, not a target. |
| Audio alignment error (mean) | ≤ 120 ms | `audio.align.AlignOptions.max_shift_ms` is 120 ms — the planner may not move a line further than that. |
| Cumulative drift | ≤ 40 ms | `AlignOptions.drift_budget_ms`; beyond it the planner anchors instead of drifting. |
| Integrated loudness | −14.0 LUFS ±1.0 | `MasteringProfile("youtube")`, the pipeline default; YouTube normalisation. |
| True peak | ≤ −1.0 dBTP (+0.5 dB measurement tolerance) | Same profile. |
| Clipped samples | 0 | The limiter exists to prevent clipping; one sample at full scale is a defect. |
| Video duration error | ≤ 0.10 s | One frame at 12 fps is 83 ms; 100 ms is the smallest bound that still fails a wrong-length render. |
| Processing real-time factor | ≤ 1.6 | Measured engine costs here: Kokoro ONNX RTF 0.92, PocketSphinx RTF 0.23, plus alignment and FFmpeg. 1.6 is their sum with 20% headroom. |
| Cost per dubbed minute | ≤ $0.05 | Rule R7: no metered provider runs without budget authorisation. Local engines cost 0.00 marginal; the ceiling is the cheapest hosted TTS per minute if one were enabled. |

## Metrics the matrix records but cannot threshold here

| Metric | Why there is no numeric threshold |
| --- | --- |
| Translation semantic accuracy | No authorised MT provider is configured (rule R7). The executed cases are monolingual and name their translation mode; a semantic score would have to come from a human reviewer. |
| Speaker consistency | The fixtures are single-speaker. The matrix records whether the dub invented a second speaker (it must not) and marks multi-speaker consistency `BLOCKED` until a multi-speaker fixture exists. |
| Human listening / translation review | Requires a reviewer. The matrix stores the artefacts a reviewer needs (dubbed audio, video, transcripts, script) and the report states the review is outstanding. |
| Resource consumption | Recorded (peak RSS, wall time) against no threshold: no budget number for RSS exists in this repository, and inventing one would be theatre. |

## What would make a threshold move

Only a measurement from a *different* environment (a GPU worker, a Whisper-class recogniser) or a
change of product requirement. A run that fails is evidence about the pipeline, not a reason to edit
this file; if the thresholds change, the change and its justification appear here and the digest in
the run manifests changes with it.
