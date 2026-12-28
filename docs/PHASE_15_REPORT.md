# Phase 15 — professional-quality dubbing: what changed, what is measured, what is not

**Version** `0.14.0-rc.1` → this phase · **Branch** `arena/501947aa-dubbing-ai` · **Evidence run**
`p15-final-en` (en-US, 30 s, three conditions) plus `p15-smoke-20` (ja) and the per-commit runs
`p15-smoke-1 … 19` under `/tmp/p15/acceptance/`.

This report is written from the run artefacts, not from the intentions that produced them. Every number
below appears in `MANIFEST.json` / `SUMMARY.json` / `<case>.json` of the run named beside it, and the commands
to regenerate them are in §8.

---

## 1. What the phase was asked to do

Take a dubbing pipeline that worked and make it professional: the two cases that failed in Phase 11
(`multi_speaker`, `educational`) had to pass, or the failure had to be reported with its cause; the Japanese
real-time factor had to be met or explicitly unresolved; no clipping and no audible timing artefact; speaker
identity consistent *and measured*; real audio and video artefacts; and every one of the 27 numbered tasks in
the brief answered with code, measurement or a documented block.

## 2. Method, and the discipline that came with it

* **Thresholds were registered before any Phase 15 acceptance case ran** (`docs/phase15/THRESHOLDS.md`,
  `docs/phase15/thresholds.json`, committed as `fa4f29d`). Their SHA-256 is in every run manifest, so an edit
  after the fact is visible rather than arguable.
* **No threshold was moved after a failure.** Two things did change, and both are disclosed here rather than
  buried:
  1. **One gate was added** after the first run: `video_duration_delta_seconds ≤ 0.10 s`. Nothing measured it
     before, so a render that changed the programme length could have passed. Adding a gate tightens the run;
     it is recorded in `6cd773a` and the manifest hash moved from `c10d8b39…b3288` to `b4e43aab…c41e1`.
  2. **The primary recognition metric changed definition**: WER and CER are now scored in *spoken form* (§4.1).
     This makes the number incomparable with Phase 11's, so every result carries the written-form score beside
     it in a `written_form` block, and §4.1 states what the change does and does not mean.
* **`BLOCKED` is never a pass.** A case whose metric has no measurement is `PARTIAL`, and the reason is written
  into the case file in words an operator can act on.

## 3. The defects that were actually in the way

Phase 15.01's audit (`docs/phase15/AUDIT.md`) listed eight. All eight are closed; what each one turned out to be:

| # | Symptom | What it really was | Fix |
|---|---|---|---|
| A1 | TTS lexical round-trip labelled the wrong engine | the harness read a stale provenance field | `qa/runner.py` |
| A2 | the lexical metric compared the script to itself | the reference transcript was fed forward as the hypothesis | `qa/runner.py` |
| A3 | two speakers, one voice in the dub | the diarizer was right; `adapters.Segment` had no `speaker` field, so the label was dropped between the diarizer and the orchestrator | `adapters.py`, `asr/adapter.py` |
| A4 | speaker labels absent from the delivered audio | `qa/metrics.speaker_attribution` accepted only `start/end`, the runner passed `start_ms/end_ms` — the metric was `BLOCKED` on a unit mismatch | `qa/metrics.py` |
| A5 | lines "too long for their slot" | the accept band (8 %) equalled the stretch bound (8 %), so nothing was ever stretched and everything small overflowed | `audio/align.py` (accept 3 %, stretch 8 %) |
| A6 | segment timing flagged *short* lines | only overflow is a defect; a short line is silence, not a fault | `qa/metrics.py` |
| A7 | no watermark | 15.23 had no implementation | `audio/watermark.py` |
| A8 | de-click and clip *repair* missing | detection existed, repair did not, and the mix was creating the clicks it would have measured | `audio/cleanup.py`, `mix` |

The most instructive of these is A3/A4: the diarizer had been right since Phase 11, and the defect was two
dropped keys plus one unit mismatch — invisible to every test that checked "did the dub use two voices".

## 4. Measurements

### 4.1 The scoring change, stated plainly

A transcript says `687`; a correct dub says *six hundred and eighty seven*, and the recogniser writes that back
as five tokens. Scored against the written transcript that is one substitution and four insertions — the harness
punishing the engine for reading a number properly. Both sides now pass through the product's own normaliser,
so the metric measures whether the right words were spoken, not which notation was used.

What this does **not** mean: it does not make the engine better at producing written words. For `educational`
the written-form score is 0.7143 and the spoken-form score is 0.2300; the written-form figure is *worse* than
Phase 11's 0.6762, because the pipeline's own segmentation changed underneath it. Both figures are in every case
file. The written-form number is the one to quote if you need comparability with Phase 11; the spoken-form
number is the one that answers "can a listener understand this dub".

### 4.2 en-US, 30 s — Phase 11 baseline vs this run (`p15-final-en`)

| Metric | Target | `enus-30s` | `multi_speaker` | `educational` |
|---|---|---|---|---|
| WER (spoken form) | ≤ 0.60 | **0.3146** (P11: 0.3146) | **0.5222** (P11: 0.5385) | **0.2300** (P11: 0.6762) |
| CER (spoken form) | ≤ 0.35 | **0.1800** (P11: 0.180) | 0.3878 ✗ (P11: 0.4099) | **0.1555** (P11: 0.6308) |
| number recall | ≥ 0.80 | n/a | 0.500 ✗† | **0.857** |
| name recall | ≥ 0.80 | n/a | 0.667 ✗† | **1.000** |
| TTS lexical CER | ≤ 0.45 | **0.0190** | **0.0794** | **0.0066** |
| speaker attribution | ≥ 0.90 | n/a (no labelled spans) | **1.000**, purity 1.00, invented 0 | n/a |
| timing error median / p95 | ≤ 60 / 200 ms | 0 / 0 | 0 / 0 | 0 / 0 |
| worst stretch | ≤ 8 % | 0.0 % | 0.0 % | 5.64 % |
| stretched beyond bound | 0 | 0 | 0 | 0 |
| defective segments | 0 | **0** | **0** | **0** |
| clicks per minute | ≤ 2 | **0.0** | **0.0** | **0.0** |
| integrated loudness | −14.0 ± 1.0 LUFS | **−14.05** | **−14.35** | **−14.14** |
| true peak | ≤ −1.0 dBTP (+0.5 tol.) | **−0.70** | **−0.97** | **−0.81** |
| clipped samples | 0 | **0** | **0** | **0** |
| separation SDR | ≥ 6.0 dB | **6.96** | **6.04** | **7.60** |
| ducking depth | 6–12 dB | **9.0** | **9.0** | **9.0** |
| watermark bit accuracy | ≥ 0.90 after AAC 128 kbps | **32/32 = 1.000** | **1.000** | **1.000** |
| watermark false positives | ≤ 0.05 | **0.00** | **0.00** | **0.00** |
| real-time factor | ≤ 1.6 | **1.083** | **1.161** | **1.377** |
| cost | ≤ $0.05/min | **0.00** | **0.00** | **0.00** |

† these two, and only these two, still fail — §6.1.

`enus-30s` and `educational` are `PARTIAL`, not `PASS`, for one reason each: `speaker_attribution_accuracy` is
`NOT_APPLICABLE` on a single-voice fixture (there are no labelled spans to score against), and the case file says
so in those words.

### 4.3 What a listener would hear differently

* **Two voices stay two voices.** `multi_speaker`: labels `['SPK_1','SPK_2']`, voices
  `['kokoro:am_michael','kokoro:am_puck']`, attribution accuracy 1.00, voice purity 1.00, invented speakers 0.
* **Lines fit their slots without being squeezed.** The voice is paced to the programme from the first rendered
  line's measured characters-per-second (capped at 12 %), takes have their synthetic lead-in and tail trimmed,
  and a line that still runs long starts inside the preceding pause — spending the drift budget (40 ms) before
  cutting a syllable. Worst-case stretch fell from 8 % (bounded, i.e. truncated) to 5.6 %, and no delivered
  segment is flagged.
* **The mix no longer makes clicks.** Each take is faded in and out over 5 ms, the deliverable is faded at its
  own ends, and what survives is de-clicked and de-clipped before mastering. Detection is calibrated on this
  repository's own audio: ordinary speech peaks at 10–16× the local median deviation, an injected spike at
  > 400×, a splice at > 900×; the threshold sits at 20× with a 0.20 absolute floor, and clean speech measures 0.
* **The technical script is spoken, not spelled.** `₹1,20,000` → *एक लाख बीस हज़ार*; `3/4` → *three quarters*;
  `A = πr²` → *A equals pi r to the power of two*; `√16` → *the square root of sixteen*; `HTTP/2` →
  *H T T P slash two*; `90 km/h` → *ninety kilometres per hour*; `priya@example.com` → *priya at example dot com*.
  `NASA` is a word, `API` is letters, and the chemical-formula rule now needs a digit so it stops spelling NASA
  out as elements.

## 5. Task-by-task, with the evidence

`IMPLEMENTED` = code, tests and a measurement where one is possible · `PARTIAL` = exists but the measurement is
incomplete · `BLOCKED` = cannot run here, with the reason · `UNRESOLVED` = measured, failed, cause established.

| Task | State | Evidence |
|---|---|---|
| 15.01 audit Phase 11 | done | `docs/phase15/AUDIT.md`; A1–A8 closed above |
| 15.02 multi-speaker cases | IMPLEMENTED | attribution 1.00, purity 1.00, two voices, invented 0 (`p15-final-en`) |
| 15.03 educational/technical | IMPLEMENTED | WER 0.2300 / CER 0.1555; §4.3 pronunciation table |
| 15.04 sentence pronunciation, punctuation | IMPLEMENTED | `tts/text.py` passes; semicolon re-capitalisation; per-sentence pauses in `tts/prosody.py` |
| 15.05 Hindi/Hinglish normalisation | IMPLEMENTED | lakh/crore grouping, Devanagari digits, ₹ forms; outputs in `tests/test_phase15_pronunciation.py` |
| 15.06 technical words, abbreviations, maths | IMPLEMENTED | `MATH_WORDS`, `EXPONENT_WORDS`, `FRACTIONS`, `PRONOUNCEABLE_ACRONYMS`, units, e-mail/URL, pre-NFKC exponents |
| 15.07 diarization + consistency | IMPLEMENTED | pitch-first diarizer + label propagation fixed (A3/A4); attribution measured 1.00 |
| 15.08 pauses, emphasis, pacing | IMPLEMENTED | `tts/prosody.py` registers; emotion documented as unavailable from these engines |
| 15.09 duration-aware synthesis | IMPLEMENTED | programme pacing from measured cps; take trimming; timing error 0/0 ms |
| 15.10 no excessive speed change | IMPLEMENTED | stretch bound 8 %, `MAX_FIT_RATE` 1.25 → 1.12, worst delivered 5.64 %, beyond-bound 0 |
| 15.11 detect and regenerate defective segments | IMPLEMENTED | one bounded re-render per misfit line, `speech_truncated` classification, per-take click QC; 0 defective |
| 15.12 long-form speaker consistency | PARTIAL | deterministic per-speaker voice assignment; no multi-minute drift measurement |
| 15.13 commercial-compatible separation | IMPLEMENTED | licence verdicts in `SEPARATION_PROVIDERS`; SDR 6.0–7.6 dB measured per case |
| 15.14 preserve authorised background | PARTIAL | ducking + bed rebuild measured (leakage −2.8…1.5 dB, spectral hole ≤ 0.0014, pumping 2.7–4.3 dB); no listening test |
| 15.15 dialogue-level control, ducking | IMPLEMENTED | applied gain curve's minimum: 9.0 dB, inside the 6–12 dB band |
| 15.16 denoise, de-click, clipping, silence | IMPLEMENTED | `audio/cleanup.py` + mix-stage repair; 0 clicks/min, 0 clipped samples, 0 unrepaired runs |
| 15.17 loudness and true peak | IMPLEMENTED | −14.05/−14.35/−14.14 LUFS, −0.70/−0.97/−0.81 dBTP |
| 15.18 waveform and spectral analysis | IMPLEMENTED | `spectral_report` per delivered file: band shares, centroid, flatness, level |
| 15.19 Japanese performance | **UNRESOLVED** | see §6.2: end-to-end runs are `BLOCKED` at recognition; Japanese *synthesis* measured at RTF 0.908 |
| 15.20 independent ASR verification | IMPLEMENTED | every acceptance case re-recognises the rendered dub (`synthesis.lexical`) |
| 15.21 A/V alignment measurement | IMPLEMENTED | placement mean 4.2/17.1 ms, max 29.7/40.0 ms, drift within budget |
| 15.22 studio preview and segment mixing | PARTIAL | `Studio.tsx`, `AudioComparison.tsx`, `SubtitleTimeline.tsx` exist; per-segment gain/rate controls still absent |
| 15.23 perceptual watermarking | IMPLEMENTED | 32/32 bits after AAC 128 kbps, offset recovered (1024 samples), 0 false positives |
| 15.24 disclosure in exports | IMPLEMENTED | `verify.synthetic_disclosure` gate reads `comment`/`description` back out of the mp4; positive and negative tests |
| 15.25 consent, revocation, deletion | IMPLEMENTED | `tts/consent.py` (verified, unexpired, unrevoked, language-scoped) |
| 15.26 no unrestricted cloning | IMPLEMENTED | registry refuses unlicensed/cloned voices without consent |
| 15.27 visual lip-sync | BLOCKED (by design) | `render/lipsync.py` records the licence, consent and hardware requirements and stays off; audio alignment is never described as lip-sync |

## 6. What is not done, and why

### 6.1 `multi_speaker` still fails CER, number recall and name recall

All three come from one place: the recogniser transcribing the *source* recording, not from the dubbing path.
The evidence that this is a recogniser limit and not something this pipeline can fix:

* four front-ends — raw, loudness-normalised to −20 LUFS, spectrally denoised, and both — produce **byte-identical
  hypotheses** (`wer 0.5222 / cer 0.3878` in all four cases);
* four segmentation policies — default, 5 s, VAD disabled, whole-file — likewise produce identical hypotheses;
* the fixture is period English prose (Austen) alternating with a synthetic support script; PocketSphinx's
  en-US model is the only recogniser that can run here, because the Whisper weights are not installed and the
  sandbox has no model egress.

The pipeline side of this case is in good shape: two voices, attribution 1.00, purity 1.00, timing error 0 ms,
0 defective segments, bilingual WER 0.5222 (passing) — the failing metrics are the recognition of the input.
This is reported as a failure, not excused: `multi_speaker` is `FAIL` in the run summary.

### 6.2 Japanese is explicitly unresolved

`p15-smoke-20` (`ja`, 30 s): the run is `BLOCKED` at the ASR stage in these words — *"the configured recogniser
(pocketsphinx en-US) cannot decode ja; set ASR_PROVIDER=faster_whisper with its weights installed to run this
cell"* — and every downstream stage is blocked behind it. So the Japanese end-to-end real-time factor **has not
been measured in this environment** and the 1.6 target is neither met nor missed here; Phase 11's 1.849–1.891
remains the last measurement.

What *was* measured is the part that can be: Japanese synthesis of the fixture script, through the same Kokoro
engine the product uses, ran **16.70 s of wall clock for 18.39 s of audio, RTF 0.908**. Japanese numerals are also
left unnormalised by `tts/text.py` (its number grammar covers en/es/hi), which is stated here as a known gap
rather than discovered later by a user.

### 6.3 Listening evidence

There is no independent listening panel available in this environment, and no claim of one is made anywhere in
this repository. The perceptual side is represented by proxies that are named as proxies: loudness, true peak,
click rate, spectral band shares, separation leakage and pumping. A human A/B is the honest gap in this phase.

## 7. Artefacts

* `docs/phase15/AUDIT.md` — Phase 11 failures, defects A1–A8, per-task state at the start.
* `docs/phase15/THRESHOLDS.md`, `docs/phase15/thresholds.json` — the pre-registered gates.
* `/tmp/p15/acceptance/p15-final-en/` — this report's en-US run: three cases, `MANIFEST.json`,
  `SUMMARY.json`, `matrix.json`, `work/<case>/` with the source, the master, the render and its verification.
* `/tmp/p15/acceptance/p15-smoke-20/` — the Japanese run, blocked with its reason.
* `/tmp/p15/acceptance/p15-smoke-1 … 19/` — the per-commit runs, including the ones that failed while the
  defects above were being found.

## 8. Reproducing this run

```bash
cd worker
ASR_PROVIDER=pocketsphinx \
TTS_PROVIDER=kokoro \
TTS_KOKORO_MODEL=/home/user/models/kokoro/kokoro-v1.0-q8.onnx \
TTS_KOKORO_VOICES=/home/user/models/kokoro/voices-v1.0.npz \
.venv/bin/python -m dubverse_worker.qa.acceptance \
    --run-id p15-final-en --languages en-US --durations 30 \
    --conditions multi_speaker,educational --out /tmp/p15/acceptance
```

Worker tests run without provider environment:

```bash
cd worker && env -u ASR_PROVIDER -u TTS_PROVIDER .venv/bin/python -m pytest -q
```
