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
| `fixtures/*.json` | the continuous fixture manifests: script sentences, sentence timeline, reference transcript, sha256 of the rendered WAV. Identical across the three passes (the WAVs themselves are cached and digested) |
| `SCENARIOS.json` | the 25 scenarios: probe, evidence level, command, quoted output tail and result |
| `SCORECARD.json` | the machine-readable scorecard: per-cell status and verdicts, the seven run-level gates with their measured values, stability, resources and a manifest of every artefact with its sha256 |

## The three passes

| Pass | Cell | Status | Case wall time | Peak RSS | Record |
|---|---|---|---|---|---|
| pass-1 | `english-30s` | COMPLETE / FAIL | 48.88 s | 998.7 MB | `/tmp/p16/pass-1/work/enus-30s.json` (media under `/tmp/p16/pass-1/work/`) |
| pass-1 | `english-120s` | COMPLETE / FAIL | 198.46 s | 2234.2 MB | `/tmp/p16/pass-1/work/enus-120s.json` (media under `/tmp/p16/pass-1/work/`) |
| pass-2 | `english-30s` | COMPLETE / FAIL | 48.95 s | 992.6 MB | `/tmp/p16/pass-2/work/enus-30s.json` (media under `/tmp/p16/pass-2/work/`) |
| pass-2 | `english-120s` | COMPLETE / FAIL | 200.96 s | 2234.3 MB | `/tmp/p16/pass-2/work/enus-120s.json` (media under `/tmp/p16/pass-2/work/`) |
| pass-3 | `english-30s` | COMPLETE / FAIL | 50.58 s | 990.1 MB | `/tmp/p16/pass-3/work/enus-30s.json` (media under `/tmp/p16/pass-3/work/`) |
| pass-3 | `english-120s` | COMPLETE / FAIL | 207.46 s | 2234.4 MB | `/tmp/p16/pass-3/work/enus-120s.json` (media under `/tmp/p16/pass-3/work/`) |

All three passes ran against commit `5a0a50c9` with a clean working tree
(`git_dirty: false`), the same fixture digests, and the same registered thresholds
(sha256 `235a1edbb95e3ad5…`). Every measurement is identical across the passes; the only
numbers that move are the wall times.

## What is not here

- **Media** (see above).
- **The 20 cross-language cells and 3 long English cells**: no translation provider, no recogniser for hi/hi-Latn/ja/es,
  no authorised long-form recording, and not enough disk or memory for 900/1800-second cells on this host. Each reason
  is written per cell in `MATRIX.json`.
- **Human review**: nobody reviewed this output. It is recorded as outstanding in the ledger (ACC-023) and in the
  report.
