# AI provider configuration

Every stage of the pipeline is a provider choice. This document is the deployment-side reference: what can
be configured, what it costs, what it needs, and how to tell whether it is ready. The measured quality of
each engine is in `docs/phase05/` … `docs/phase10/` and summarised in `docs/PHASE_11_QA_REPORT.md`.

## The four stages

| Stage | Variable | What it does | Local option | Hosted option |
|---|---|---|---|---|
| Transcription | `ASR_PROVIDER` | source audio → timed transcript | `pocketsphinx` (en-US only), `faster_whisper` (multilingual) | `hosted_whisper` |
| Translation | `MT_PROVIDER` | transcript → target language | `local_nllb` (13 languages) | hosted MT adapter |
| Voice | `TTS_PROVIDER` | translated text → speech | `kokoro` (9 languages/accents), `piper`, `espeak` | hosted TTS adapter |
| Separation | `SEPARATION_PROVIDER` | optional music/voice split | — | adapter |

A job is accepted only when every stage it needs has a provider (`DUB-012`, rule R3). A worker whose
readiness check fails claims nothing and says which stage is missing.

## Local engines (default, $0 per minute)

### Speech recognition

| Provider | Languages | Model | Notes |
|---|---|---|---|
| `pocketsphinx` | English (en-US) | bundled acoustic model | fast, no GPU, weakest accuracy; used by the Phase 11 acceptance runs because it is deterministic |
| `faster_whisper` | 99, auto-detect | CTranslate2 model directory | the multilingual default; CPU int8 is usable, GPU is much faster |
| `hosted_whisper` | provider-dependent | — | needs `PROVIDER_API_KEY_ASR` |

```bash
export ASR_PROVIDER=faster_whisper
export ASR_MODEL_DIR=/models/faster-whisper-small
```

### Translation

`local_nllb` translates 13 languages: `en, hi, hi-Latn, ja, es, fr, de, ko, ar, pt, bn, ta, te`. The
capability file that ships (`server/translation-capabilities.json`) is generated from the engine's own
registry, and a test fails if the two drift.

Quality, measured: chrF and entity recall per pair in `docs/phase07/`. Numbers worth knowing before a
customer demo: Hindi and Spanish are solid; Japanese sentence-final particles and honorifics are the weakest
area (chrF in the low 20s), which is why Japanese is marked *not release quality* in
`docs/SUPPORTED_LANGUAGES.md`.

### Voice

`kokoro` speaks 9 language/accents: `en-US`, `en-GB`, `es`, `hi`, `hi-Latn`, `ja`, `fr`, `it`, `pt`.
`hi-Latn` (Hinglish) is transliterated to Devanagari and spoken by a Hindi voice — it is honest about being
a transliteration, and the output is labelled that way in the UI.

```bash
export TTS_PROVIDER=kokoro
export TTS_KOKORO_MODEL=/models/kokoro/kokoro-v1.0-q8.onnx
export TTS_KOKORO_VOICES=/models/kokoro/voices-v1.0.npz
```

Prosody is per-sentence and deterministic for a fixed seed; the same text and voice produce the same audio
bytes, which is what makes the Phase 11 render comparisons reproducible.

### Separating a mix

`SEPARATION_PROVIDER` is optional. When it is unset, a job that asks for separation stays queued with the
reason `provider_separation unavailable` rather than silently dubbing over the music. That is deliberate:
a mixed-down dub that drops the background music sounds broken, and the customer paid for the music.

## Hosted providers

Adapters live behind the same interface as the local engines; enabling one is an environment change, not a
code change. Before you enable one:

1. **Set the spend cap.** `MONTHLY_SPEND_CAP_USD=0` means no cap; the console shows which is in force.
2. **Set the key** (`PROVIDER_API_KEY_ASR`, `_MT`, `_TTS`). Keys are read at job time and never written to
   the database or the logs.
3. **Check readiness** — `GET /ready` on a worker reports the provider name and model; a rejected key fails
   the check rather than failing the job.
4. **Watch the cost monitor** for a day (`/api/admin/usage`). A hosted TTS call is billed per character;
   a long video is thousands of characters.

Cost assumptions are in `docs/PRICING_MODEL.md`, which separates measured local costs from *published list
prices* for hosted engines — the latter are not verified against an invoice in this repository, and say so.

## Determinism and reproducibility

| Provider | Deterministic | Why it matters |
|---|---|---|
| `pocketsphinx` | yes | the Phase 11 acceptance numbers are reproducible to the digit |
| `faster_whisper` | yes for a fixed model and beam size | a model upgrade changes WER; pin the model directory |
| `local_nllb` | yes for greedy decoding | sampling would make the acceptance suite meaningless |
| `kokoro` | yes for a fixed seed | render comparisons hash the output |
| hosted | provider-dependent | a provider that changes its model at will breaks reproducibility; the job records the provider and model in `metrics` |

## Failure behaviour

| Failure | What happens | What it looks like |
|---|---|---|
| provider unreachable | retryable error, exponential backoff, then dead letter | `PROVIDER_UNAVAILABLE`, `dubverse_readiness{check="provider_*"} 0` |
| quota exceeded | permanent for that attempt, retry after backoff | `PROVIDER_QUOTA` |
| key rejected | readiness fails; no jobs claimed | `/ready` detail names the provider |
| model file missing | readiness fails | `/ready` detail names the path |
| model file truncated | readiness fails with expected byte count | `/ready` detail |
| output fails the render gate | job fails, never "succeeds with a warning" | `RENDER_GATE_FAILED` plus which gate |

There is no code path that substitutes silence, a placeholder voice or a passthrough for a missing provider.
That is rule R1, and it is enforced by the readiness gate rather than by discipline.
