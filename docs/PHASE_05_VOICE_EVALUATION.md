# Phase 05 — voice engine evaluation

**Status: executed for English, Hindi, Hinglish, Japanese and Spanish on the local Kokoro-82M model.**
Every number below was produced by `worker/dubverse_worker/tts/evaluate.py` on 2026-12-26 and is stored, together
with the audio, under `docs/phase05/`. Nothing in this document is estimated, and nothing is copied from a vendor
page.

```bash
cd worker
TTS_KOKORO_MODEL=/home/user/models/kokoro/kokoro-v1.0-q8.onnx \
TTS_KOKORO_VOICES=/home/user/models/kokoro/voices-v1.0.npz \
.venv/bin/python -m dubverse_worker.tts.evaluate
# → docs/phase05/quality.json + docs/phase05/audio/**/*.wav
```

## 1. What was rendered

Five languages, three lines each, two speakers each, through the production path — voice assignment →
normalisation → prosody → provider chain → measured clip → acoustic QA → lexical QA → speaker-consistency check
→ timeline render:

| Language | Voices | Audio rendered | Wall clock | Clips ok/flagged/failed |
|---|---|---|---|---|
| `en-US` | `kokoro:af_heart`, `kokoro:am_eric` | 11.3 s | 15.2 s | 1 / 2 / 0 |
| `hi` | `kokoro:hf_alpha`, `kokoro:hm_psi` | 12.1 s | 11.6 s | 0 / 3 / 0 |
| `hi-Latn` | `kokoro:hf_alpha`, `kokoro:hm_psi` | 12.2 s | 12.1 s | 0 / 3 / 0 |
| `ja` | `kokoro:jf_alpha`, `kokoro:jm_kumo` | 12.8 s | 19.0 s | 0 / 3 / 0 |
| `es` | `kokoro:ef_dora`, `kokoro:em_alex` | 10.0 s | 8.8 s | 0 / 3 / 0 |

Fifteen clips, 58.4 s of audio, **no unresolved segment in any language** (`unresolved: []` everywhere). Files:
`docs/phase05/audio/<language>/0N.wav` per segment and `docs/phase05/audio/<language>.wav` per track.

Real-time factor is ≈1.0 on two cores: rendering is not the bottleneck, and a 10-minute video's speech is about
10 minutes of CPU on this box.

## 2. What was measured, clip by clip

`peak` and `rms` are linear full-scale; `clipping` is the share of samples at or above 0.999; `silence` is the
share below −45 dBFS; WER is the word error rate between the re-transcribed clip and the **normalised spoken
text** (the words a voice actually says, not the script's digits).

| Language | # | Voice | ms | peak | rms | clipping | silence | WER | flags |
|---|---|---|---|---|---|---|---|---|---|
| en-US | 1 | `af_heart` | 3179 | 0.416 | 0.076 | 0.00 % | 30.4 % | 0.444 | `asr_noise_floor` |
| en-US | 2 | `af_heart` | 4907 | 0.412 | 0.072 | 0.00 % | 29.8 % | 0.312 | `number_unverified` |
| en-US | 3 | `am_eric` | 3200 | 0.545 | 0.093 | 0.00 % | 18.9 % | 0.182 | — |
| hi | 1 | `hf_alpha` | 3605 | 0.980 | 0.161 | 0.00 % | 23.6 % | not measured | `level_reduced`, `asr_unavailable` |
| hi | 2 | `hf_alpha` | 4949 | 0.753 | 0.163 | 0.00 % | 27.1 % | not measured | `asr_unavailable` |
| hi | 3 | `hm_psi` | 3499 | 0.940 | 0.139 | 0.00 % | 30.2 % | not measured | `asr_unavailable` |
| hi-Latn | 1 | `hf_alpha` | 3712 | 0.859 | 0.174 | 0.00 % | 23.8 % | not measured | `transliteration_approximate`, `asr_unavailable` |
| hi-Latn | 2 | `hf_alpha` | 4736 | 0.774 | 0.169 | 0.00 % | 25.4 % | not measured | `transliteration_approximate`, `asr_unavailable` |
| hi-Latn | 3 | `hm_psi` | 3755 | 0.920 | 0.136 | 0.00 % | 31.3 % | not measured | `transliteration_approximate`, `asr_unavailable` |
| ja | 1 | `jf_alpha` | 3477 | 0.498 | 0.106 | 0.00 % | 26.6 % | not measured | `asr_unavailable` |
| ja | 2 | `jf_alpha` | 5056 | 0.499 | 0.099 | 0.00 % | 18.5 % | not measured | `asr_unavailable` |
| ja | 3 | `jm_kumo` | 4267 | 0.980 | 0.073 | 0.00 % | 30.8 % | not measured | `level_reduced`, `asr_unavailable` |
| es | 1 | `ef_dora` | 3157 | 0.708 | 0.067 | 0.00 % | 23.4 % | not measured | `asr_unavailable` |
| es | 2 | `ef_dora` | 3413 | 0.658 | 0.067 | 0.00 % | 24.9 % | not measured | `asr_unavailable` |
| es | 3 | `em_alex` | 3456 | 0.695 | 0.074 | 0.00 % | 26.2 % | not measured | `asr_unavailable` |

Three things in that table are load-bearing:

* **No clipping anywhere**, and the two hot Hindi/Japanese clips (`peak` would have been 1.0+) were scaled to
  0.980 by the engine's safety gain and flagged `level_reduced` — the engine narrows the level instead of
  shipping squared-off peaks, and it tells you it did.
* **`level_reduced`, not normalisation to full scale.** Kokoro's Hindi and Japanese voices genuinely run hotter
  than its English ones; pushing them to full scale would clip on the next gain stage. Headroom is the product
  decision.
* **`asr_unavailable` is not a pass.** For `hi`, `hi-Latn`, `ja` and `es` no recogniser in this build can check
  the words. Those cells say "not measured", and the run is `flagged` rather than `ok`.

## 3. English intelligibility — the honest number

Kokoro → PocketSphinx round trip, compared against the normalised spoken text:

| Line | Heard | WER |
|---|---|---|
| "Good morning, this is Priya calling from Aurora Support." | "good morning this is pre yet calling from our our support" | 0.444 |
| "Your order 48213 was shipped on 12 March and arrives on Tuesday." | "your order for eight to one three we stepped on twelve march and arrived on tuesday" | 0.312 |
| "Thank you. Please send the receipt to priya@example.com." | "thank you please send the receipt to korea example com" | 0.182 |

Mean WER **0.313**, CER below it. Read those numbers with the reference in mind: PocketSphinx is a 1990s
small-vocabulary recogniser driving a language model trained on read speech, and it mis-hears proper nouns that
are plainly intelligible in the audio (`Priya` → "pre yet", `Aurora` → "our our", `priya@` → "korea"). The
engine's lexical threshold is therefore calibrated as a *noise floor*, not a proof of correctness:

* `ASR_FLOOR_EN = 0.35` — above this the clip is flagged `asr_noise_floor` for review;
* `LEXICAL_FAIL_WER = 0.75` — above this the clip is treated as defective and re-rendered;
* digits are checked separately and reported as `number_unverified` when the recogniser cannot confirm them,
  because "48213" read as "forty eight thousand, two hundred and thirteen" is correct speech that a
  digit-comparing metric would call an error.

The honest conclusion: **English is intelligible and measured**; the measurement instrument is weak, and the
report says so instead of quoting a flattering WER from a recogniser that was never trained for this. A stronger
recogniser (Whisper-family, or a hosted ASR) would sharpen these numbers and is the obvious next step; it is not
available in this build, so no number is invented in its place.

## 4. Speaker consistency

Each clip is embedded (13 MFCC means) and compared with every other clip in the run. The threshold is *not* a
constant: it is the midpoint between the same-speaker similarity and the different-speaker similarity measured
in that run, so it adapts to the voice and the language.

| Language | Same-speaker mean | Different-speaker mean | Threshold | Drifted clips |
|---|---|---|---|---|
| en-US | 0.997 | 0.888 | 0.942 | 0 |
| hi | 0.995 | 0.905 | 0.950 | 0 |
| hi-Latn | 0.991 | 0.905 | 0.948 | 0 |
| ja | 0.991 | 0.785 | 0.888 | 0 |
| es | 0.995 | 0.977 | fallback | 0 |

Spanish is the interesting row: `ef_dora` (feminine) and `em_alex` (masculine) sit only 0.018 apart on MFCC
means in this short script, so the calibration could not separate them and the check reports
`consistency_uncalibrated` rather than pretending a 0.9 threshold means something. Consistency across a long
recording is *structurally* guaranteed (voice is assigned per speaker, deterministically, before any synthesis —
see `tts/voices.py`); this check is the belt to that braces, and when it cannot calibrate it says so.

## 5. What was *not* executed

| Provider | Verdict | Reason (recorded, not scored) |
|---|---|---|
| Piper | `not_executable` | Voices live on Hugging Face (unreachable here) and the adapter refuses without a `*.json` model card because the licence must be readable |
| Chatterbox | `not_executable` | Weights unreachable; consent is checked before any load, so cloning is refused rather than approximated |
| Google Cloud TTS, Azure, ElevenLabs, OpenAI | `not_executable` | No `PROVIDER_API_KEY_TTS` and no `MONTHLY_SPEND_CAP_USD` in this deployment; the API answers `503` and queues nothing |

Rerun command for any of them is in `docs/phase05/quality.json` under `not_executable`, and in the module's
docstring.

## 6. Naturalness — proxies, not a MOS score

No MOS model is available offline, so no MOS number appears here. What is measured and reported per clip
(`naturalness` in `quality.json`): characters per second of audio (plausibility band 8–22), silence share
(18–31 % across these clips — normal for sentence-final pauses), clipping ratio (0.00 %), and level. Those are
the properties a listener would notice first if they were wrong; they are not a substitute for listening, and the
audio in `docs/phase05/audio/` exists so a person can listen.

## 7. Acceptance checkpoints

| Requirement | Where it is demonstrated |
|---|---|
| Genuine synthesis in English, Hindi, Hinglish, Japanese, Spanish | 15 real WAVs in `docs/phase05/audio/`, digests in `quality.json` |
| Naturalness | Measured proxies + rendered audio for listening; **no MOS claimed** |
| Lexical accuracy | WER 0.31 mean for English via PocketSphinx; **not executable** for the other four, reported as such |
| Speaker consistency | Calibrated per run, zero drift in four languages, calibrated-unsupported in Spanish (reported) |
| Do not mark unsupported languages verified | No file in this phase contains a "verified language" list; `asr_unavailable` flags carry the gap into the UI |
| Consent-based cloning | Refused (`no_provider`) with consent scope, revocation and disclosure logic implemented and tested |
| Independent audio QA + bounded regeneration | `tts/qa.py`, `tts/regenerate.py`; tests in `worker/tests/test_tts_engine.py` |
