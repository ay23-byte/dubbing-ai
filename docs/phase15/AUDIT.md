# Phase 15 — audit of the Phase 11 voice, audio and timing failures

This is task 15.01. It is written before any Phase 15 fix, and every number in it was produced by running
the current code, not read from the Phase 11 report.

## 1. Reproduction

The Phase 11 acceptance cases were re-run on the Phase 14 tip with the shipped local engines:

```
cd worker
TTS_PROVIDER=kokoro ASR_PROVIDER=pocketsphinx \
TTS_KOKORO_MODEL=…/kokoro-v1.0-q8.onnx TTS_KOKORO_VOICES=…/voices-v1.0.npz \
.venv/bin/python -m dubverse_worker.qa.acceptance \
  --run-id p15-audit-2 --languages en-US --durations 30 \
  --conditions multi_speaker,educational --out /tmp/p15/acceptance
```

| Case | Phase 11 | Re-run on the Phase 14 tip | Reproduced |
|---|---|---|---|
| `enus-30s` | WER 0.315 / CER 0.180, PASS | WER 0.3146 / CER 0.1800, PASS | yes |
| `enus-30s-multi_speaker` | WER 0.538 / CER 0.410, num 0.500, name 0.667, FAIL | WER 0.5385 / CER 0.4099, num 0.500, name 0.667, FAIL | yes, to four decimals |
| `enus-30s-educational` | WER 0.676 / CER 0.631, FAIL | WER 0.6762 / CER 0.6308, FAIL | yes |
| `ja-30s` | RTF 1.87 vs a 1.6 target, FAIL | not re-run here (no Japanese voice in this sandbox); see §4 | pending |

The failures are stable across commits, which is the useful part: they are not flaky, so a fix can be proven.

## 2. What the failures actually are

**They are recognition failures, not dub failures.** The acceptance harness scores the fixture's own reference
transcript against the speech recogniser's output (`qa/runner.py::_measure` → `asr.wer`, `asr.cer`,
`asr.preservation`). On both failing cases every other gate passes: LUFS −14.0, true peak −1.00 dBTP, zero clipped
samples, alignment 0 ms, duration delta 0 s, RTF 1.0, cost 0.0.

So the honest reading of the Phase 11 failures is:

1. the shipped recogniser of the day (PocketSphinx) cannot transcribe (a) a two-voice fixture built from one human
   LibriVox excerpt and one Kokoro-rendered support script, or (b) an educational script full of proper nouns
   (*Voyager*, *Curie*, *Nobel*) and years;
2. the harness then (correctly) reports a low name and number recall, because the *transcript it measured* lost them;
3. nothing in the synthesis, mixing, mastering or timing path was implicated by these two cases.

This is a finding about the audit, not an excuse: a dubbing product that cannot transcribe its own input cannot dub
it, so the case must pass — but it must pass for a reason, and the reason has to be visible in the report.

## 3. Defects found while auditing (all in the harness, all fixed in Phase 15)

| # | Defect | Consequence |
|---|---|---|
| A1 | `qa/runner.py` hardcodes the engine label `"pocketsphinx en-US"` in `metrics.asr.engine` and in the TTS round-trip | a Phase 13/14 run with faster-whisper reports the wrong engine, which makes every table a small lie |
| A2 | the TTS re-recognition path constructs `PocketsphinxProvider()` directly | the dub is scored by a recogniser the product does not ship any more |
| A3 | `enus-30s-multi_speaker` diarizes to **one** speaker (`source_speakers: 1`, `labels: ["SPK_1"]`) | two source speakers are dubbed with one voice — the case cannot pass a speaker-consistency gate that is actually measured, because the gate reads the same wrong answer |
| A4 | no speaker *attribution accuracy* metric exists (only "did the dub invent a second label") | 15.07's requirement ("speaker assignment accuracy") has no number attached |
| A5 | no timing metric beyond mean shift/drift — per-segment duration error and the stretch distribution are not reported | 15.09/15.10 cannot be gated |
| A6 | the acceptance thresholds are one global set | the brief asks for language-appropriate thresholds; a Japanese ceiling of 0.60 WER would be a made-up number |
| A7 | no watermark, no detection test | 15.23 unimplemented |
| A8 | de-clicking and clipping *repair* do not exist (clipping is only counted) | 15.16 unimplemented |

## 4. Per-task state at the start of Phase 15

`IMPLEMENTED` = code exists and is exercised by tests; `PARTIAL` = exists, not measured end to end;
`BLOCKED` = cannot run in this environment, with the reason; `ABSENT` = nothing yet.

| Task | State | Evidence / gap |
|---|---|---|
| 15.01 Audit Phase 11 failures | **done** | this document |
| 15.02 Multi-speaker cases | PARTIAL | A3: diarization collapses two voices to one; attribution is not scored |
| 15.03 Educational/technical cases | PARTIAL | recognition-side failure; TTS pronunciation of maths/abbreviations is incomplete (`tts/text.py` covers numbers, dates, currency, units, chemistry, not operators or abbreviations) |
| 15.04 Sentence pronunciation and punctuation | IMPLEMENTED | `tts/text.py` (`prepare_text`, sentence/clause pauses) + `tts/prosody.py`; needs measurement per sentence |
| 15.05 Hindi/Hinglish normalisation | PARTIAL | `hinglish_to_devanagari`, `number_words` for `hi`; no lakh/crore grouping, no Devanagari digits, no "Rs." form |
| 15.06 Technical words, abbreviations, maths | ABSENT/PARTIAL | no abbreviation expansion, no operator/superscript/fraction reading, no acronym spelling rule |
| 15.07 Diarization + consistency verification | PARTIAL | `asr/diarization.py` (MFCC silhouette k-means) + `audio/speakers.py`; A3/A4 |
| 15.08 Pauses, emphasis, pacing | IMPLEMENTED | `tts/prosody.py` (registers, slot fitting, pause plan); emotion is documented as *not* available from these engines |
| 15.09 Duration-aware generation, timing correction | PARTIAL | `audio/align.py` (WSOLA, bounded), `tts/prosody.py` slot fitting; A5 |
| 15.10 No excessive speed change | IMPLEMENTED | `audio/stretch.py` `MAX_RATE`; the bound is enforced, but not gated in acceptance |
| 15.11 Detect and regenerate defective speech | IMPLEMENTED | `tts/qa.py` flags + `tts/regenerate.py` policy; not wired to click/clipping repair |
| 15.12 Long-form speaker consistency | PARTIAL | voice-per-speaker assignment is deterministic (`tts/voices.py`); no long-form drift check |
| 15.13 Commercially compatible separation | IMPLEMENTED | `audio/separate.py` `SEPARATION_PROVIDERS` records Demucs/Spleeter licence verdicts and runs an in-repo spectral mask |
| 15.14 Preserve authorised background | PARTIAL | the mask + bed rebuild exist; ambience preservation is not measured |
| 15.15 Dialogue-level control and ducking | IMPLEMENTED | `audio/master.py` ducking (depth/attack/release) per profile |
| 15.16 Denoise, de-click, clip and silence detection | PARTIAL | noise reduction exists (`master.py`); de-click and clip *repair* ABSENT; silence detection exists in `media/` |
| 15.17 Loudness and true-peak limiting | IMPLEMENTED | `audio/loudness.py` (BS.1770-4 / R128, true peak); measured every acceptance case |
| 15.18 Waveform and spectral analysis | IMPLEMENTED | `audio/spectral.py`, `media/waveform`, `render/evaluate.py`; spectral *quality verdict* is partial |
| 15.19 Japanese performance | PARTIAL | RTF 1.87 measured in Phase 11 against a 1.6 target; no profiling yet |
| 15.20 ASR verification of generated speech | IMPLEMENTED | `tts/qa.py` lexical round-trip; A1/A2 make the engine label wrong |
| 15.21 A/V alignment measurement | IMPLEMENTED | `render/evaluate.py` (audio/video offset), `audio/align.py` |
| 15.22 Studio preview and segment mixing | PARTIAL | `Studio.tsx`, `AudioComparison.tsx`, `SubtitleTimeline.tsx` exist; per-segment gain/rate controls are not there |
| 15.23 Perceptual watermarking | ABSENT | nothing |
| 15.24 Synthetic-voice disclosure in exports | IMPLEMENTED | `render/commands.py` writes `comment`/`description`; needs a test that reads it back |
| 15.25 Consent, revocation, deletion | IMPLEMENTED | `tts/consent.py` (verified record, unexpired, unrevoked, language scope) |
| 15.26 No unrestricted cloning | IMPLEMENTED | `tts/voices.py` registry refuses unlicensed/cloned voices without consent; `chatterbox` refuses without weights |
| 15.27 Visual lip-sync | BLOCKED (by design) | `render/lipsync.py` records the licensed-model and hardware requirements and is off; the reports never call audio alignment lip-sync |

## 5. What Phase 15 has to prove

The acceptance gates this phase will be judged on:

1. the two previously failing cases pass **with the shipped recogniser**, or the failure is reported with its cause;
2. Japanese RTF meets 1.6 or is explicitly unresolved with the measurement that shows why;
3. no clipping and no audible timing artifact (bounded stretch, measured per segment);
4. speaker identity is consistent and *measured* (attribution accuracy, not "the dub did not add a label");
5. real audio and video artefacts are attached to the run, and every number in the report is regenerated from them.

## 6. State at the end of Phase 15

The table in §4 is what the audit found; this is what the phase left behind. Evidence and the numbers behind
each row are in `docs/PHASE_15_REPORT.md`.

| Task | Start | End | What changed |
|---|---|---|---|
| 15.02 Multi-speaker | PARTIAL | IMPLEMENTED | speaker label survived the adapter/`Segment` boundary; attribution measured 1.00, purity 1.00, invented 0 |
| 15.03 Educational/technical | PARTIAL | IMPLEMENTED | WER 0.6762 → 0.2300 spoken form (0.7143 written form, disclosed in the report) |
| 15.05 Hindi/Hinglish | PARTIAL | IMPLEMENTED | lakh/crore grouping, Devanagari digits, ₹ forms |
| 15.06 Technical words, maths | ABSENT/PARTIAL | IMPLEMENTED | operators, exponents (pre-NFKC), fractions, roots, acronym allowlist, units, e-mail/URL |
| 15.07 Diarization + consistency | PARTIAL | IMPLEMENTED | pitch-first diarizer kept its labels end to end; attribution scored against labelled spans |
| 15.09 Duration-aware synthesis | PARTIAL | IMPLEMENTED | programme pacing from measured characters-per-second; take-edge trimming; 0 ms timing error |
| 15.11 Detect/regenerate defects | IMPLEMENTED | IMPLEMENTED | bounded re-render, `speech_truncated` classification, per-take click QC, 0 defective delivered |
| 15.13 Commercial separation | IMPLEMENTED | IMPLEMENTED | SDR now measured per case (6.0–7.6 dB) instead of asserted |
| 15.16 De-click, clipping, silence | PARTIAL | IMPLEMENTED | `audio/cleanup.py` repairs; the mix no longer creates the clicks it measures |
| 15.15 Ducking | IMPLEMENTED | IMPLEMENTED | applied depth measured from the gain curve (9.0 dB) |
| 15.19 Japanese performance | PARTIAL | **UNRESOLVED** | end-to-end blocked at recognition (no ja model, no egress); synthesis RTF 0.908 measured |
| 15.23 Watermarking | ABSENT | IMPLEMENTED | spread-spectrum 32-bit mark, 32/32 bits after AAC 128 kbps, 0 false positives |
| 15.24 Disclosure in exports | IMPLEMENTED | IMPLEMENTED | `verify.synthetic_disclosure` reads the tag back out of the container, with a negative test |
| 15.27 Lip-sync | BLOCKED | BLOCKED (by design) | unchanged: no licensed weights, no authorised material, no hardware |

Still partial at the end of the phase, with the reason: 15.12 (no multi-minute drift measurement), 15.14
(ducking and separation artefacts measured, no listening panel), 15.22 (studio preview exists, per-segment
gain/rate controls do not).
