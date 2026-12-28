# Phase 16 acceptance artefacts

Everything in this directory is written by `worker/dubverse_worker/qa/phase16.py`; nothing here was typed by hand.
The media those records describe (source WAVs, masters, rendered MP4s, extracted subtitle streams) is **not committed**:
three passes of a two-minute cell is ~200 MB of audio and video, which does not belong in a repository. The case files
carry the sha256 of every artefact they produced, so a reader can verify a copy of the media against the record even
though the media itself lives outside the tree.

| File | What it is |
|---|---|
| `PREFLIGHT.json` | what this host could do, measured before any case ran: adapters, recogniser languages, translation pairs, voice bank rows, CPU, memory, disk |
| `MATRIX.json` | all 25 cells with source language, target language, duration, status and — where applicable — the exact reason it could not run |
| `pass-1/…`, `pass-2/…`, `pass-3/…` | one record per pass. `PASS.json` summarises the pass; the other files are the individual case records with stage outcomes, measurements, verdicts, fixture digests and the thresholds digest |
| `fixtures/*.json` | the fixture manifests: continuous narration for the matrix cells, and the rate-shifted and music-bed variants the scenarios use. Sentence timeline, reference transcript, measured words-per-minute, bed-to-speech ratio, sha256 of the rendered WAV |
| `SCENARIOS.json` | the 25 scenarios: probe, evidence level, command, quoted output tail and result |
| `SCORECARD.json` | the machine-readable scorecard: per-cell status and verdicts, the seven run-level gates with their measured values, stability, resources and a manifest of every artefact with its sha256 |

## The three passes

| Pass | Cell | Status | Case wall time | Peak RSS | Record |
|---|---|---|---|---|---|
| pass-1 | `english-30s` | COMPLETE / FAIL | 48.78 s | 991.8 MB | `pass-1/enus-30s.json` |
| pass-1 | `english-120s` | COMPLETE / FAIL | 198.51 s | 2218.0 MB | `pass-1/enus-120s.json` |
| pass-2 | `english-30s` | COMPLETE / FAIL | 48.93 s | 998.1 MB | `pass-2/enus-30s.json` |
| pass-2 | `english-120s` | COMPLETE / FAIL | 190.57 s | 2232.8 MB | `pass-2/enus-120s.json` |
| pass-3 | `english-30s` | COMPLETE / FAIL | 49.08 s | 998.1 MB | `pass-3/enus-30s.json` |
| pass-3 | `english-120s` | COMPLETE / FAIL | 189.93 s | 2233.5 MB | `pass-3/enus-120s.json` |

All three passes ran against commit `567047f6`, the same fixture digests, and the same
registered thresholds (sha256 `235a1edbb95e3ad5…`). Every quality measurement is identical
across the passes; only the wall times and the memory high-water move.

## The 25 scenarios

**21 passed, 4 failed, 0 blocked.**

Failed: 16.02 (multi-speaker dialogue), 16.05 (fast speech), 16.06 (slow speech), 16.08 (background music under the dialogue).
Nothing is blocked: every scenario now has evidence.

## The run-level gates

| Gate | Measured | Verdict |
|---|---|---|
| peak_rss_mb | 2233.5 | PASS |
| processing_seconds_per_audio_minute | 78.24 | PASS |
| subtitle_cue_timing_error_ms | 36.0 | PASS |
| evidence_complete | 1.0 | PASS |
| stability_across_passes | 1.0 | PASS |
| mt_chrf | — | BLOCKED |
| recovery_success | 1.0 | PASS |

## What is not here

- **Media** (see above).
- **The 20 cross-language cells and 3 long English cells**: no translation provider, no recogniser for hi/hi-Latn/ja/es,
  no authorised long-form recording, and not enough disk or memory for 900/1800-second cells on this host. Each reason
  is written per cell in `MATRIX.json`.
- **Human review**: nobody reviewed this output. It is recorded as outstanding in the ledger (ACC-023) and in the
  report.
