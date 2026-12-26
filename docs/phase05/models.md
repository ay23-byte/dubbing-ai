# Phase 05 — models, licences and how the weights got here

Every model behind the voice engine is recorded here with its digest, licence and the route it was obtained by.
The engine refuses to run on a model it cannot identify: `python -m dubverse_worker.tts.fetch_models --check`
recomputes the SHA-256 of each file and fails loudly when it does not match the recorded provenance.

## What runs

| Component | Version | Licence | Verdict | Notes |
|---|---|---|---|---|
| Kokoro-82M (hexgrad) | v1.0, q8 ONNX | Apache-2.0 | **allowed** | 82M parameters, 24 kHz output, CPU RTF ≈1.0 on two cores |
| Kokoro voice bank | v1.0, 54 tensors → 45 product voices | Apache-2.0 | **allowed** | `zf_*`/`zm_*` (Chinese) excluded: no verified phonemiser for them here |
| espeak-ng (via `espeakng-loader`) | 1.5.x wheel data | GPL-3.0 | **phonemiser only** | Turns text into phonemes for en/hi/es/fr/it/pt. Never shipped inside audio, never linked into the product binary; output is audio, not derived source |
| misaki-ja + pyopenjtalk-plus + unidic-lite | 0.9.4 / 0.4.1 / 1.0 | MIT / MIT / MIT-like | **allowed** | Japanese phonemisation. espeak-ng is *never* used for Japanese |
| num2words | 0.5.14 | LGPL-2.1 | **allowed, recorded** | Digits → words in en/es/fr/it/pt/ja. Imported unmodified, no static linkage, and it is in the audited lock (`licenses:check` shows the rationale) rather than hidden in an optional file |

## What does not run, and why (reported as `not_executable`, never scored)

| Component | Licence | Verdict | Why it is not executed |
|---|---|---|---|
| Piper voices | per-voice, mixed | `requires_review` | Voices are published on Hugging Face, which this build environment cannot reach; `piper-tts` ships no voices. The adapter also **refuses to run without the `*.json` model card**, because the licence cannot be read from the ONNX alone |
| Chatterbox | MIT | **blocked, not refused** | Weights are unreachable here. Consent is checked before any model load (`tts/providers/chatterbox.py`), so a clone can never be produced without a live record |
| Google Cloud TTS / Azure / ElevenLabs / OpenAI | commercial terms | key + spend-cap gated | No `PROVIDER_API_KEY_TTS`, no `MONTHLY_SPEND_CAP_USD`. They appear in `server/tts-capabilities.json` as `configured: false` with the reason |
| XTTS / Tortoise / Bark / VITS-MMS | CPML / Apache-with-restrictions / MIT-but-weights-non-commercial / CC-BY-NC | **forbidden** | Recorded in `tts/capabilities.py: FORBIDDEN_PROVIDERS` with the reason. Non-commercial weights cannot back a paid dubbing product |

## How the weights were actually obtained

Hugging Face and GitHub release assets are unreachable from this environment; the npm registry is reachable. Both
Kokoro files therefore came from npm packages that mirror the upstream artefacts, and the provenance file records
that fact rather than implying a direct download:

```
npm pack kokoro-q8-shards@1.0.0     # six parts → cat parts 0..5 > kokoro-v1.0-q8.onnx   (92,361,116 B)
npm pack kokoro-js@1.2.1            # package/voices/*.bin → voices-v1.0.npz            (28,214,398 B)
python -m dubverse_worker.tts.fetch_models --record   # writes PROVENANCE.json with SHA-256s
python -m dubverse_worker.tts.fetch_models --check    # verifies; exit 1 on any mismatch
```

`tts/fetch_models.py` documents the same recipe (`--plan` prints it), so a reviewer can reproduce the artefacts
or, on a machine with normal access, substitute the upstream download and re-record the digests. Recorded
digests:

| File | SHA-256 | Bytes |
|---|---|---|
| `kokoro-v1.0-q8.onnx` | `fbae9257e1e05ffc727e951ef9b9c98418e6d79f1c9b6b13bd59f5c9028a1478` | 92,361,116 |
| `voices-v1.0.npz` | `774702d974ab0e2fda871948a17baa8f8b2e348e77e436c122b1be95c168e865` | 28,214,398 |

Weights are **not committed**: they live outside the repository (`/home/user/models/kokoro` by default,
`TTS_MODEL_DIR` to move them) and the container mounts them read-only.

## Python extras

`worker/requirements.lock.txt` grew by exactly two entries for this phase — `num2words==0.5.14` and the
`docopt==0.6.2` it declares (MIT, only used by its CLI) — because number normalisation runs inside the worker
whether or not synthesis is configured. Everything else stays optional (see below). The
audio extras are pinned separately in `worker/requirements-tts.txt` (`kokoro-onnx==0.7.0`, `onnxruntime`,
`misaki[en]`, `pyopenjtalk-plus`, `fugashi`, `jaconv`, `mojimoji`, `unidic-lite`, `espeakng-loader`). They are
deliberately outside the audited lock, and the licence verdicts above are the audit for them. Note that
`misaki` pulls `torch` for its optional English front-end; the Kokoro path here uses espeak-ng for English, so
`torch` is not required at runtime and can be dropped from an image once the dependency is trimmed.
