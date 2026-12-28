# Phase 16 — independent acceptance thresholds, registered before execution

**Registered 2026-12-26, before any Phase 16 case was run.** The machine-readable copy is
`docs/phase16/thresholds.json` (SHA-256 `235a1edbb95e3ad55fd52c7baa48d32d533be87f2c2542e2d10136c706be28d0`);
its digest goes into every Phase 16 run manifest, so an edit after this commit is visible.

## The rules this file is bound by

* **No quality threshold is weakened.** Every quality gate below is the Phase 15 value, copied unchanged, and the
  digest of that file is recorded inside this one (`inherited_from`). Phase 16 adds gates; it relaxes none.
* **A metric that cannot be measured is `BLOCKED`, never `PASS`.**
* **A metric that misses its threshold is `FAIL`, and the failure is published.**
* **A required capability that is absent is a blocker with a reason and a preserved incomplete status**, not a
  skipped test. The matrix stays complete even when the execution cannot be.

## Quality gates (inherited, unchanged from Phase 15)

| Metric | Gate | Why |
|---|---|---|
| WER | ≤ 0.60 en · 0.65 es · 0.75 hi · 0.80 hi-Latn · 0.85 ja | language-appropriate ceilings chosen by policy, not by measurement |
| CER | ≤ 0.35 en · 0.40 es · 0.55 hi · 0.60 hi-Latn · 0.60 ja | same reasoning; CER is the tie-breaker |
| TTS lexical CER | ≤ 0.45 en · 0.50 es · 0.60 hi · 0.55 hi-Latn · 0.70 ja | round-trip through an independent recogniser |
| number recall, name recall | ≥ 0.80 | a dub that changes an order number is worse than no dub |
| speaker attribution | ≥ 0.90 | 15.07: measured against labelled spans, not against its own output |
| invented speakers | 0 | a dub must not invent a participant |
| voice purity | 1.00 | one speaker, one voice |
| placement error, drift | ≤ 120 ms, ≤ 40 ms | audio alignment is not lip-sync; these are the budgets it must hold |
| segment duration error | median ≤ 60 ms, p95 ≤ 200 ms | timing correction |
| worst stretch, beyond bound | ≤ 8 %, 0 | 15.10: no audible speed artefact |
| integrated loudness, true peak | −14.0 LUFS ± 1.0, ≤ −1.0 dBTP (+0.5 tol.) | delivery profile |
| clipped samples, clicks/min, defective segments | 0, ≤ 2, 0 | audible defects |
| separation SDR, ducking depth | ≥ 6 dB, 6–12 dB | 15.13/15.15 |
| watermark bit accuracy, false positives | ≥ 0.90 after AAC 128 kbps, ≤ 0.05 | 15.23 |
| real-time factor, cost | ≤ 1.6, ≤ $0.05/min | a dub that cannot beat real time on CPU is not shippable |
| video duration delta | ≤ 0.10 s | a dub may not change the programme length |

## Gates this phase adds

| Metric | Gate | Why |
|---|---|---|
| peak RSS | ≤ 3072 MB | the reference worker has 3.9 GB; a dub that needs more is not deployable |
| processing seconds per audio minute | ≤ 96 s | the RTF gate on a per-minute axis, so long cells are compared like short ones |
| evidence completeness | = 1.0 | an executed cell must leave its case record, digests, rendered media and manifest |
| stability across passes | = 1.0 | every cell must reach the same verdict in all three consecutive passes |
| subtitle cue timing error | ≤ 200 ms | 16.23 |
| translation chrF | ≥ 0.60 | only where a translation provider actually ran; never substituted |
| recovery success | = 1.0 | 16.20: a failed job is recovered or reported, never lost |

## What this file does **not** do

It does not assert that the matrix can be executed here. Whether a cell can run depends on the models, media and
hardware actually present, and that is established separately, before execution, by the capability preflight in
`worker/dubverse_worker/qa/phase16.py` — whose findings are published in `docs/PHASE_16_REPORT.md` §2 whether or
not they are convenient.
