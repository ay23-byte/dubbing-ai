# Phase 15 — quality thresholds, registered before the acceptance run

**Written and committed before any Phase 15 acceptance case was executed.** The machine-readable copy is
`docs/phase15/thresholds.json`; its SHA-256 goes into every run manifest, so an edit after the fact is visible.

Two rules, unchanged from Phase 11 and from the brief:

* a metric that cannot be measured is `BLOCKED`, never `PASS`;
* a metric that misses its threshold is `FAIL`, and the failure is published. Thresholds are **not** moved after a run.

## Language-appropriate recognition ceilings

Recognition quality depends on the language, so one global ceiling would be dishonest in both directions: it would
pass a bad Japanese transcript and fail a good Hindi one. The ceilings below are **policy, chosen before the run**,
not measurements — they are set from the shipped recogniser's documented behaviour and from the script distance to
the language its acoustic model was trained on. They are deliberately loose where the engine is weak, and the report
says which ones the pipeline actually came close to.

| Language | WER ≤ | CER ≤ | Why this number |
|---|---|---|---|
| `en` | 0.60 | 0.35 | Phase 03 measured 0.21–0.50 WER for PocketSphinx on the vendored LibriVox excerpts the fixtures are built from |
| `es` | 0.65 | 0.40 | same engine family, Latin script, no accent marks in the fixture; slightly looser for diacritics-free output |
| `hi` | 0.75 | 0.55 | Devanagari output, no case or word-boundary cue; Hindi ASR of read speech is materially harder than English on the same engine |
| `hi-Latn` | 0.80 | 0.60 | Romanised Hindi is not the acoustic model's training script at all; the ceiling admits that rather than pretending otherwise |
| `ja` | 0.85 | 0.60 | no word boundaries, kanji/kana ambiguity, and the shortest fixtures; a Japanese transcript this bad is still unusable for dubbing, which is why the dub-quality metrics are measured separately |

## Preservation

| Metric | Threshold | Why |
|---|---|---|
| number recall | ≥ 0.80 | a dub that changes an order number is worse than no dub |
| name recall | ≥ 0.80 | names are the first thing a listener checks |

## Dub quality (independent of the recogniser's language coverage)

| Metric | Threshold | Why |
|---|---|---|
| `tts_lexical_cer` `en` | ≤ 0.45 | the round trip cannot be cleaner than recognition; this is the Phase 05 intelligibility band plus synthesis |
| `tts_lexical_cer` `es` | ≤ 0.50 | same, one step looser for the recogniser's Spanish |
| `tts_lexical_cer` `hi` | ≤ 0.60 | Devanagari round trip; the metric still catches dropped words |
| `tts_lexical_cer` `hi-Latn` | ≤ 0.55 | Latin script output, so the recogniser is on home ground even though the source is not |
| `tts_lexical_cer` `ja` | ≤ 0.70 | kana-only output; character error is the only comparable unit |

## Timing

| Metric | Threshold | Why |
|---|---|---|
| mean placement error | ≤ 120 ms | `AlignOptions.max_shift_ms`; the planner may not move a line further than that |
| worst cumulative drift | ≤ 40 ms | `AlignOptions.drift_budget_ms` |
| per-segment duration error, median | ≤ 60 ms | half a video frame at 12 fps is 42 ms; 60 ms is one frame of slack |
| per-segment duration error, p95 | ≤ 200 ms | two frames; beyond that a viewer sees the line start late |
| stretch ratio, worst | ≤ 8 % | the point where WSOLA starts to sound metallic on speech; above it the planner must ask for a re-translation instead |
| segments stretched beyond the bound | **0** | 15.10: excessive playback-speed manipulation is a defect, not a knob |

## Audio

| Metric | Threshold | Why |
|---|---|---|
| integrated loudness | −14.0 LUFS ± 1.0 | `MasteringProfile('youtube')`, the pipeline default |
| true peak | ≤ −1.0 dBTP (+0.5 dB measurement tolerance) | same profile |
| clipped samples | 0 | the limiter exists to prevent clipping |
| video duration error | ≤ 0.10 s | a dub may not change the programme length; one frame at 12 fps is 83 ms |
| clicks per minute (after de-click) | ≤ 2 | a click is an audible defect; 2/min is the rate at which a listener stops noticing isolated ones |
| delivered segments flagged defective | 0 | 15.11: a defective clip must be regenerated or the run must report it |
| separation SDR (repository two-stem fixture) | ≥ 6.0 dB | below ~5 dB the mask does more harm than good for a bed (documented in `audio/separate.py`) |
| ducking depth, measured | 6–12 dB under speech | the profiles ship 7–9 dB; a bed that drops more than 12 dB sounds gated |

## Speakers

| Metric | Threshold | Why |
|---|---|---|
| speaker attribution accuracy (multi-speaker fixture) | ≥ 0.90 | 15.07; measured against the fixture's own labelled spans |
| invented speakers on single-speaker fixtures | 0 | a second label in a one-voice programme is a hallucination |
| voice purity (one voice per detected speaker) | 1.00 | 15.12 long-form consistency: no speaker may change voice mid-programme |

## Synthesis performance

| Metric | Threshold | Why |
|---|---|---|
| real-time factor, all languages | ≤ 1.6 | Phase 11's registered target; the brief keeps it and requires Japanese to meet it *or* be declared unresolved |
| real-time factor, `ja` | ≤ 1.6 | same, recorded separately so the Japanese result cannot hide inside an average |
| cost per dubbed minute | ≤ $0.05 | rule R7; local engines are 0.00 marginal |

## Watermarking

| Metric | Threshold | Why |
|---|---|---|
| watermark bit accuracy after AAC 128 kbps re-encode | ≥ 0.90 | 15.23 asks for a *verified* method; a watermark that does not survive delivery is not verification |
| watermark false-positive rate on unwatermarked audio | ≤ 0.05 | a detector that fires on everything proves nothing |

## Metrics recorded without a threshold

| Metric | Why no number |
|---|---|
| human listening / MOS | requires listeners; the report ships the artefacts and says the review is outstanding |
| speaker *identity* (who the person is) | deliberately not inferred; the platform has no need and it would be a privacy liability |
| emotional accuracy | the shipped engines expose no emotion control; `tts/prosody.py` records what they can honour |
| visual lip-sync error | no licensed model and no GPU in this environment (15.27); reporting a number would imply it ran |
