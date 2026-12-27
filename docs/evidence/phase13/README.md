# Phase 13 evidence artefacts

These files were produced by executing the production code on this host, not by describing it. Everything here is
reproducible with the command in §3; the digests below let a reader confirm that the files were not edited after
the run.

## 1. What each file is

| File | Bytes | SHA-256 | Produced by |
|---|---|---|---|
| `phase13-evidence.json` | 74,554 | `ecfc781720f08ef3f56fe6f395124c8381e63ab00928839f1f2720b3b159708b` | `python -m dubverse_worker.evidence --skip-asr` — the full record: environment, capability matrix, eight synthesis takes, warm-up timings, render result and all eleven gates |
| `tts-en-US.wav` | 307,244 | `a949364b9b1676d337b4b7beb04a636cc86cbfe1d17c7966a8aefa3d371b518c` | Kokoro `af_heart`, RTF 0.936, peak 0.8837 |
| `tts-en-GB.wav` | 308,268 | `1e652bff1f53030d5b8f334768509efb41b217db23098d0dc6155d6fa6e4421d` | Kokoro `bf_alice`, RTF 0.823, peak 0.7608 |
| `tts-ja.wav` | 287,788 | `4bf6bfb5bf732a05d1bc353d0c6374703e73fec8f1c340290440721f2c16e356` | Kokoro `jf_alpha`, RTF 0.914, peak 0.5034 |
| `tts-hi.wav` | 235,564 | `804bcb473b3280b095ddb33164921d17ed71afa1ffbf0d2c539bed75475d318d` | Kokoro `hf_alpha`, RTF 0.889, peak 1.0557 limited by −0.56 dB |
| `tts-es.wav` | 186,412 | `091744398c51fd4fe1adeb3ade24ea8ed26175a9003359b432e5210398439e7b` | Kokoro `ef_dora`, RTF 0.851, peak 0.6667 |
| `tts-fr.wav` | 181,292 | `1a6fbf91437f7c0c3696ab2cb6d929bf01a97b6bd2d68bddc7c14cef6db4c581` | Kokoro `ff_siwis`, RTF 0.953 — this call **raised** before the espeak-tag fix |
| `tts-it.wav` | 193,580 | `eb7cc061cd48e1cabe6cee5135bddc59ea11f08f93b945419f56a6381dde6912` | Kokoro `if_sara`, RTF 1.007, peak 1.0434 limited by −0.46 dB |
| `tts-pt.wav` | 177,196 | `48206bdcf6e288c6ac0c29dfaf41a2af3f936296da31f71e740e115fb72265a9` | Kokoro `pf_dora`, RTF 0.921, peak 0.6956 — Brazilian phonemes, not European |
| `source-testsrc2.mp4` | 496,405 | `311049f8ebb12418ed15d1cb1b49240edc8e2f107af6e5072ab8bf576b71f51d` | the 7.00 s 640×360 synthetic source the renderer was given (FFmpeg `testsrc2` + the en-US take) |
| `render/phase13_evidence_dubbed.mp4` | 498,317 | `73e8d3c9871553401b25be4118a8cad16fe613623b51f51e627a901a039df9f2` | `render.engine.render` — h264 640×360 yuv420p 25 fps + aac 24 kHz mono + 2 mov_text subtitle tracks |
| `render/phase13_evidence_audio.mp3` | 129,644 | `ac7959e56d4616d6430dd91f67d24eaf2db0d785afeef294a81e070a37b8adfe` | the dubbed audio-only deliverable |
| `render/phase13_evidence_subtitles.srt` | 236 | `9dc21dcacbd7dc5a7d49fc298366fdb4dec7d6faa7c5f285bbd44f1f65073ebe` | the subtitle deliverables (also `.vtt`, `.ass`, `.txt`) |
| `render/phase13_evidence_subtitles.vtt` | 350 | `3c32c47690d7ceb36a08e23fe753de9ea217abb5a7b9ba170bbe7d735fa79fee` | |
| `render/phase13_evidence_subtitles.ass` | 900 | `6b34bdc88d4051583e2466b6d470ed8ded37771527b99f2529d041c52a509bc2` | |
| `render/phase13_evidence_subtitles.txt` | 193 | `552712c6dcff07eb85e3b7ebb2c03f3c75e15c0a13c5c4757d00aa323b5a09c9` | |
| `tts_probe.json` | – | `ce574f0ed1df074ea5152d531f0c920a4b45185893f46c885648cdc157dfe04b` | the first multilingual Kokoro probe (8/8 languages, q8 ONNX, 24 kHz) including the pre-fix peaks |
| `lang_probe.json` | – | `7a079b518e6af58eba8e16a29154f61ff5522b6afb8ccee7ce572ee55d9681ec` | the espeak tag matrix — which tags espeak accepts (`en-us`, `fr-fr`, `pt-br` …) and which it rejects (`fr`, `es-es`, `hi-in`) |

The eight takes are 24 kHz mono WAV. Two of them are *audibly* the point of §2.5 of the report: `tts-hi.wav` and
`tts-it.wav` are the voices that exceeded full scale, delivered with a reported −0.56 / −0.46 dB limit rather than
silent clipping.

## 2. Environment the evidence was produced in

```
Linux 6.1.158 (x86_64, glibc 2.36) · 2 vCPU · no GPU · Python 3.11.2
kokoro-onnx 0.7.0 · onnxruntime 1.32.0 · misaki 0.9.4 · espeakng-loader 0.2.4
faster-whisper 1.2.1 · CTranslate2 4.9.5 · av 18.1.1 · numpy 2.4.6 · fastapi 0.168.5
ffmpeg n9.0.2 (imageio-ffmpeg build; no ffprobe binary here, so probing used the PyAV fallback)
```

Recognition did **not** run here (`--skip-asr`): this sandbox has no `huggingface.co` egress, so the Whisper
checkpoint could not be downloaded. It ran inside the CPU image instead — run
[52137836943](https://github.com/ay23-byte/dubbing-ai/actions/runs/52137836943), all jobs green, 12/12 gates,
synthesis RTF 0.324–0.402 with peaks identical to this directory's takes, and read-back WER of 0.0588 (en), 0.0625
(ja), 0.0833 (es), 0.2500 (fr) and 1.0000 (hi). Those numbers are in the job's notices and in
`docs/PHASE_13_REPORT.md` §4.1.

## 3. Reproducing it

```bash
python3.11 -m venv /tmp/stack
/tmp/stack/bin/pip install -r worker/requirements.runtime.lock.txt \
                        -r worker/requirements.asr.lock.txt \
                        -r worker/requirements.tts.lock.txt
/tmp/stack/bin/python -m dubverse_worker.tts.fetch_models --download --root /tmp/kokoro   # verifies both digests
TTS_KOKORO_MODEL=/tmp/kokoro/kokoro-v1.0-q8.onnx \
TTS_KOKORO_VOICES=/tmp/kokoro/voices-v1.0.npz \
  /tmp/stack/bin/python -m dubverse_worker.evidence --skip-asr --out /tmp/evidence
```

The command exits non-zero if any gate fails, so "it produced files" is never mistaken for "it passed".
