# Phase 11 — evidence index

Every claim in `docs/PHASE_11_QA_REPORT.md` points at a file here or at a test. This page says where the
files are, what produced them, and what a reader can verify without re-running anything.

## Commits

| Commit | What it contains |
| --- | --- |
| `feb9ec0` | QA harness, thresholds, fixtures, metrics, runner, contract/migration/secret tests, Playwright bump |
| `57fc1af` | Python and npm advisory fixes (starlette, anyio, fastapi, pytest, pip, Playwright) |
| `c305932` | Hinglish voice fallback, zero-length subtitle cue fix, gate detail in render failures |
| `370863a` | A metric miss is a FAILED cell, not a footnote |
| `3a0c264` | Acceptance runs record the commit they belong to, and whether the tree was dirty |
| `b59e360` | **the three consecutive runs were made here**; run records now persist the delivered file's identity and the verify stage's gate results |
| (this commit) | Report, evidence index, listening/translation review protocol, selected artefacts |

## Acceptance runs

```
docs/phase11/acceptance/
  run-1/  run-2/  run-3/        3 consecutive runs at b59e360: same fixtures, 8 cases each
  extended-120/                 5 languages at 2 minutes   (made at 370863a, see PHASE_11_QA_REPORT 6.2)
  extended-300/                 en-US at 5 minutes         (made at 370863a)
    <case>.json                 one case: every stage record, every metric, every verdict
    matrix.json                 the full 5x5 grid: MEASURED / PARTIAL / BLOCKED / FAILED, with reasons
    MANIFEST.json               fixture sha256s, threshold sha256, environment, git commit, dirty flag
    SUMMARY.json                run totals and the per-case index
```

The per-case working directories (`work/`, ~90 MB per run of intermediate media) are **not** committed;
`.gitignore` excludes them. What is committed is the evidence a reviewer needs: the numbers, the digests
of the media they describe, and a representative copy of the delivered files.

## Selected artefacts (committed)

| File | What it is |
| --- | --- |
| `artifacts/enus-30s-dubbed.mp4` | the delivered English dub of the 30 s case (video + dubbed audio + subtitle tracks) |
| `artifacts/enus-30s-subtitles.srt` | the sidecar subtitles, exactly as the render wrote them |
| `artifacts/enus-30s-noisy-dubbed.mp4` | the same pipeline on 10 dB SNR pink-noise speech |
| `artifacts/enus-30s-multi_speaker-dubbed.mp4` | two alternating voices (LibriVox human + licensed Kokoro) |
| `artifacts/enus-30s-educational-dubbed.mp4` | numbers-and-names content (687, 1903, Voyager, Curie) |

Each artefact's sha256 is recorded in the case file it came from (`render.video_sha256`), so a copy can be
checked against the number that was measured.

## Reproducing a number

```bash
# pick any case file and print what it says, e.g. the loudness verdict
python - <<'PY'
import json; d = json.load(open('docs/phase11/acceptance/run-1/enus-30s.json'))
print(d['metrics']['audio']['integrated_lufs'], d['metrics']['verdicts']['integrated_lufs']['verdict'])
PY

# regenerate every table in the report from the artefacts
python docs/phase11/tables.py
```

## Test logs

The suites are run from the repository root; their output is reproducible and not committed as files:

| Command | Result at this commit |
| --- | --- |
| `npm run typecheck` | clean |
| `npm run lint:gate` | 0 errors, 0 warnings |
| `npm test` | 329 passed, 26 files |
| `cd worker && python -m pytest -q` | 495 passed, 1 skipped (needs the Kokoro weights), 496 collected |
| `cd worker && ruff check .` | all checks passed |
| `npm audit` | 0 vulnerabilities |
| `cd worker && pip-audit` | 0 vulnerabilities |
| `npm run licenses:check` | 242 npm + 32 Python packages, no denied licences |
| `npx playwright test --list` | 14 tests in 7 files collected |
| Playwright execution | **BLOCKED in this sandbox** (browsers cannot be downloaded); **green in CI** — job *Browser tests (Playwright against the real API handlers)*, workflow run `52107649353` |
| CI at this commit | typecheck/lint/tests/licences/build, worker, browser and docker jobs — all pass. Note: one browser job failed first (60 s timeout in `studio.spec.ts:17`) and passed on a re-run of the same tree; recorded as a flake in the report |
| `npm run build` | passes (part of `verify`) |

## Environment

`MANIFEST.json` in each run records it exactly; summarised:

| | |
| --- | --- |
| CPU | 2 × Intel Xeon @ 2.60 GHz |
| RAM | 3.9 GiB |
| OS | Linux 6.1.158 x86_64 (glibc 2.36) |
| Python | 3.11.2 (worker venv) |
| Node / npm | 22.22.3 / 10.9.8 |
| FFmpeg | n9.0.2-17-g2a571b6068-20260930 (vendored binary; `ffprobe` is not present in the image) |
| ASR | PocketSphinx 5.1.1, en-US only |
| TTS | Kokoro-82M v1.0 q8 ONNX, 24 kHz |
| Spend | $0.00 — no metered provider was called |

## What is deliberately absent

- **No fabricated numbers.** Where a metric could not be measured, the case says `BLOCKED` with the
  reason; there is no placeholder score anywhere in the artefacts.
- **No 15- or 30-minute runs.** They are `BLOCKED` by compute budget, and the reason is written into every
  affected cell of every matrix.
- **No human listening scores.** No reviewer was available; the protocol is in `LISTENING_REVIEW.md` and
  the gap is recorded rather than filled in.
