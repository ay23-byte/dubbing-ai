# Supported languages

The honest matrix. It distinguishes four different claims that are easy to confuse:

* **catalogue** — the language appears in the product's list;
* **configured** — this deployment has translation and a voice for it;
* **verified** — Phase 11 measured it end to end and the result met the pre-registered thresholds;
* **release quality** — verified *and* good enough to put in front of a paying customer without a caveat.

Last updated at release candidate `v0.12.0-rc.2`; measurements are from
`docs/PHASE_11_QA_REPORT.md` (commit `b59e360`).

## Source language

English only (`en`, transcribed as `en-US`). The product does not claim source-language detection. A
non-English source is rejected at upload with a clear reason rather than transcribed badly.

## Target languages

| Language | Code | Catalogue | Configured (default engines) | Verified end to end | Release quality | Notes |
|---|---|---|---|---|---|---|
| English (US) | `en-US` | ✅ | ✅ | ✅ **PASS** | ✅ | WER 0.315, TTS CER 0.019, RTF 1.06–1.32, all render gates pass |
| English (UK) | `en-GB` | ✅ | ✅ | ⚠️ render + voice only | ⚠️ with caveat | separate accent with its own voices; no dedicated ASR evaluation |
| Hindi | `hi` | ✅ | ⚠️ needs multilingual ASR | ⚠️ **PARTIAL** | ⚠️ with caveat | renders and passes every audio gate, RTF 0.876–0.894; transcription/translation quality **not measured** (no MT provider in the acceptance run) |
| Hinglish | `hi-Latn` | ✅ | ⚠️ needs multilingual ASR | ⚠️ **PARTIAL** | ⚠️ with caveat | Latin-script input, Devanagari voice; renders at RTF 0.952–0.996, quality **not measured** |
| Spanish | `es` | ✅ | ⚠️ needs multilingual ASR | ⚠️ **PARTIAL** | ⚠️ with caveat | renders at RTF 1.157–1.177, audio gates pass, quality **not measured** |
| Japanese | `ja` | ✅ | ⚠️ needs multilingual ASR | ❌ **FAIL** | ❌ | renders at RTF **1.849–1.891** against a 1.6 threshold; audio gates pass, quality **not measured** |
| French | `fr` | ✅ | ⚠️ needs multilingual ASR | ⛔ not measured | ❌ | translation and voice exist; no acceptance run |
| Italian | `it` | ⚠️ voices only | ❌ no translation model | ⛔ not measured | ❌ | Italian voices exist in the library, but the translation registry has no Italian model, so Italian is **not a dubbing target**. A voice for a language the pipeline cannot translate is a library asset, not a supported outcome |
| Portuguese | `pt` | ✅ | ⚠️ needs multilingual ASR | ⛔ not measured | ❌ | as above |
| German | `de` | ✅ | ❌ no voice | ⛔ not measured | ❌ | translation only |
| Korean | `ko` | ✅ | ❌ no voice | ⛔ not measured | ❌ | translation only |
| Arabic | `ar` | ✅ | ❌ no voice | ⛔ not measured | ❌ | translation only |
| Bengali | `bn` | ✅ | ❌ no voice | ⛔ not measured | ❌ | translation only |
| Tamil | `ta` | ✅ | ❌ no voice | ⛔ not measured | ❌ | translation only |
| Telugu | `te` | ✅ | ❌ no voice | ⛔ not measured | ❌ | translation only |

Legend: ✅ yes · ⚠️ yes, with the stated caveat · ❌ no · ⛔ no measurement exists.

**Two matrices, one of them the number on the front page.** The pipeline registers **13 translation
languages** (`en, hi, hi-Latn, ja, es, fr, de, ko, ar, pt, bn, ta, te` — the codes in
`worker/dubverse_worker/mt/languages.py`, exported to `server/translation-capabilities.json`) and **9 voice
languages** (`en-US, en-GB, es, hi, hi-Latn, ja, fr, it, pt`, exported to `server/tts-capabilities.json`).
A dubbing target needs both, so the product's target list is the translation registry minus the source
language: **12 dubbing targets**. That number is computed (`TARGET_LANGUAGE_COUNT` in
`src/lib/languages.ts`) and `tests/language-metadata.test.ts` asserts the shipped catalogue equals the two
generated capability files, so this table, the landing page and the engine cannot disagree.

**What this table means for a customer.** English (US) is the release language: it passed every
pre-registered threshold across four content conditions and 120 s / 300 s durations, on three repeated runs
with identical verdicts. The other four measured languages **rendered real dubbed audio whose technical
gates all passed** (−14.0 LUFS, −1.00 dBTP, zero clipping, duration delta 0.000 s), but their *linguistic*
quality is `BLOCKED`: the acceptance harness had no translation provider configured, so no WER, CER or recall
number exists for them. Japanese additionally fails the latency threshold (RTF 1.85–1.89 vs 1.6), so it is not
offered as release quality. The remaining languages are in the catalogue because translation exists; the
picker marks them *requires configuration* and does not pretend a voice is available.

This distinction is the difference between "we shipped it" and "we measured it": a render that passes the
audio gates and a transcript nobody has scored are not the same claim.

## Content conditions

Measured on English (US), 30 s clips, thresholds pre-registered in `docs/phase11/thresholds.json`:

| Condition | Verdict | WER | CER | Notes |
|---|---|---|---|---|
| Clean single speaker | ✅ PASS | 0.315 | 0.180 | the reference condition |
| Noisy (music + background) | ✅ PASS | 0.382 | 0.243 | separation **not** used in this run |
| Multiple speakers | ❌ FAIL | 0.538 | 0.410 | threshold WER ≤ 0.60 met, but number recall 0.500 and name recall 0.667 are below 0.80 |
| Educational (dense terminology) | ❌ FAIL | 0.676 | 0.631 | name recall 1.000, number recall 0.857; WER over threshold |

Multi-speaker and educational are **known limitations**, not regressions: both are recorded in the release
report, both have a diagnosis in `docs/PHASE_11_QA_REPORT.md` §5, and neither is hidden by a default that
avoids the condition.

## Adding a language

1. Add it to the translation registry (`worker/dubverse_worker/mt/`) if the model supports it, then
   regenerate `server/translation-capabilities.json`.
2. Add a voice (`worker/dubverse_worker/tts/`) and regenerate `server/tts-capabilities.json`.
3. Add it to `LANGUAGE_META` / `BCP47` in `src/lib/languages.ts` and to the catalogue.
4. **Measure it**: add a case to `docs/phase11/thresholds.json` and run the acceptance harness. A language
   without a measurement stays ⛔ in this table; the table is generated from evidence, not intent.
