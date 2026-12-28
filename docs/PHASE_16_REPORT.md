# Phase 16 — independent acceptance

**Candidate: v0.15.0-rc.1 · Branch `arena/501947aa-dubbing-ai` · Thresholds registered before execution**

Phase 16 was asked to do two things at once: prove that the Phase 11 acceptance requirements are actually met, and
verify Phases 13–15 independently rather than trusting their own reports. The brief is a 25-cell matrix of genuine
cross-language dubbing, 25 further scenarios, and three consecutive complete runs against unchanged code, with every
failure recorded, every blocker named, and no threshold moved to meet a result.

This report leads with what could not be done, because that is the part a reader cannot reconstruct from green
numbers. Of the 25 matrix cells, **2 were executed** and 23 were not; of the 25 scenarios, the harness ran or mapped
every one, with 4 recorded as blocked and the rest proven through the production pipeline or its own test suite. That
is a long way from "acceptance passed", and the honest summary of Phase 16 is that it establishes a trustworthy
harness and a set of measured blockers, not a signed-off release.

## 1. What this host can do — measured, not assumed

Established by `qa/phase16.py preflight` before any case ran, and stored in `PREFLIGHT.json`:

| Capability | State on this host | Evidence |
|---|---|---|
| Translation (MT) | **absent** | `resolve_adapters` returns `mt: MissingAdapter`; `MT_NMT_MODEL_DIR` (`/models/mt`) does not exist, so there is not one checkpoint to load; no hosted provider has credentials |
| Recognition (ASR) | **en-US only** | the installed PocketSphinx acoustic model is en-US; there is no hi, es or ja recogniser on the machine |
| Synthesis (TTS) | en, es, hi, ja present | Kokoro voice bank: 28 English rows (also used for Hinglish by the product's documented fallback), 4 Hindi, 5 Japanese, 3 Spanish |
| Hardware | 2 vCPU, 3.9 GB RAM (2.8 GB available when idle), ~1 GB free disk | `nproc`, `/proc/meminfo`, `shutil.disk_usage` |
| Toolchain | ffmpeg present, ffprobe absent | `render.bin.resolve()`; the render stage uses the bundled ffmpeg |
| Human review | **no reviewer available** | no reviewer is attached to this session; nothing in this report claims one |

Two consequences follow directly, and neither can be engineered around without fabricating evidence:

1. **Genuine cross-language dubbing cannot run here at all.** Every one of the 20 non-English cells requires a
   translation stage; without a provider the stage is `BLOCKED`, and the harness refuses to substitute the fixture's
   own script for a translation (Phase 14 removed that shortcut and a test keeps it removed). Cross-language coverage
   is therefore 0 of 20, and the translation-quality gate (`mt_chrf ≥ 0.60`) is **not measured**, not passed.
2. **Non-English recognition cannot be measured even if a translator appeared.** There is no hi, hi-Latn, ja or es
   recogniser, so WER/CER on those languages has no measurement behind it — the Phase 11 `BLOCKED` verdicts for those
   languages stand, and Phase 16 did not inherit them as coverage.

## 2. The 25-cell matrix

Every cell is written down in `MATRIX.json` with its source language (the language the fixture is spoken in) and its
target language, whether or not it could run. The language pairs are genuine: the source is English in every cell and
the target is the cell's own language, so a Hindi cell means "English speech dubbed into Hindi", not "Hindi speech
dubbed into Hindi".

| Cells | Status | Why |
|---|---|---|
| `english-30s`, `english-120s` | **executed, three passes each** | the only cells this host can run end to end |
| `hindi-*`, `hinglish-*`, `japanese-*`, `spanish-*` (20) | **BLOCKED** | no translation provider is configured or installable here; the reason is written per cell in `MATRIX.json` |
| `english-300s` | **BLOCKED** | compute: three passes need ~21 min at the measured real-time factor against a 25-minute per-cell window on 2 vCPU |
| `english-900s` | **BLOCKED** | compute: three passes need ~63 min, and memory grows with programme length (see §5) |
| `english-1800s` | **BLOCKED** | disk: a 30-minute case needs ~1.1 GB of working media and ~1 GB is free on the volume |

No cell is reported as passed because it was skipped, and no cell is counted as coverage because it was run more
than once.

### Fixtures: nothing tiled

The Phase 11 harness builds long cells by tiling a 30-second excerpt, and its own record says so. A 15-minute cell
built that way is the same ninety words thirty times, so a measurement of it says nothing about long-form speech.
Phase 16 therefore builds **continuous** fixtures (`qa/continuous.py`): a deterministic script of distinct sentences,
each synthesised once by the same licensed Kokoro voice bank the product uses, concatenated with 120 ms gaps, with the
sentence timeline and an exact reference transcript recorded. Fixtures are cached next to their manifest, so the three
passes run against byte-identical audio (digests in each pass record). Nothing in this report treats a short
recording repeated as evidence about a long one.

## 3. Protocol as executed

- **Thresholds registered first.** `docs/phase16/thresholds.json` (34 gates) was committed before any case ran; it
  records the sha256 of the Phase 15 file it inherits, and a test fails if any inherited bound was weakened.
- **Three consecutive passes.** `pass-1`, `pass-2` and `pass-3` each carry their own case records, their own resource
  numbers and their own git commit. The harness compares verdicts cell by cell across the three and reports a flake as
  a failure of the stability gate even when two of the three passed.
- **The real pipeline.** Every executed case calls the production stages — upload, validate, extract, ASR, translate,
  synthesize, align, mix, render — and the render stage's seven verification gates. Nothing is re-implemented for the
  matrix; there is no mocked recogniser, no scripted translation and no probe render.
- **One process per cell.** Each cell runs in its own process so its memory is its own and a crash cannot take the
  pass with it. This was not a stylistic choice: an earlier version ran cells in one process and the OOM killer
  ended the second pass.
- **Evidence per execution.** Each case record is a separate file with the fixture digest, the thresholds digest, the
  stage outcomes, the measurements and the verdicts; the scorecard carries a manifest of every artefact with its
  sha256.

## 4. Measurement interpretation

A few numbers need their meaning stated, or they will be read as something they are not:

- **Peak RSS** is measured per cell in the cell's own process (`ru_maxrss`), and per stage within it. The stage
  figures are the interesting part: they say *where* the memory goes.
- **Processing duration** is reported on two axes: the product's own real-time factor (sum of production stage time
  over programme length, the axis the gate is registered on) and the harness's wall clock, which additionally includes
  fixture construction and the QA measurement itself. Both appear in the scorecard; the gate is applied to the
  product.
- **Subtitle cue timing** is read back out of the delivered MP4 (the soft subtitle stream is extracted and parsed) and
  compared with the fixture's spoken spans, which the alignment stage is required to preserve. A cue that lands 700 ms
  after its line is a defect a viewer sees; a cue builder that was handed the right numbers is not evidence that the
  delivered file kept them.
- **Cost** is $0.00 per dubbed minute because every engine is local; that is a property of this deployment, not a
  finding about unit economics.
