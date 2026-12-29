# AI provider configuration

Every stage of the pipeline is a provider choice. This document is the deployment-side reference: what can
be configured, what it costs, what it needs, and how to tell whether it is ready. The measured quality of
each engine is in `docs/phase05/` … `docs/phase10/` and summarised in `docs/PHASE_11_QA_REPORT.md`.

## The four stages

| Stage | Variable | What it does | Local option | Hosted option |
|---|---|---|---|---|
| Transcription | `ASR_PROVIDER` | source audio → timed transcript | `pocketsphinx` (en-US only), `faster_whisper` (multilingual) | `hosted_whisper` |
| Translation | `MT_PROVIDER` | transcript → target language | `nmt` (provisioned local NMT pairs) | hosted MT adapter |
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
export FASTER_WHISPER_MODEL=base
export FASTER_WHISPER_MODEL_PATH=/models/whisper
```

### Translation

The commercial local provider is `nmt` (Spanish OPUS-MT, CC-BY-4.0 with attribution; Hindi/Japanese M2M100, MIT), with six provisionable directions between English and Hindi, Spanish or Japanese. NLLB non-commercial weights are not enabled. When upgrading legacy OPUS-MT installations, provision a fresh model directory before switching the mount; old checkpoints are not silently relabelled. The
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
| `nmt` | yes for greedy decoding | sampling would make the acceptance suite meaningless |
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


## Production model verification

The production Compose template selects Faster-Whisper, local NMT and Kokoro with a zero hosted-provider
spend cap. Populate the read-only model mount before starting. The second-pass lexical gate requires
a *different* local Faster-Whisper checkpoint (default small versus base). Use the existing fetcher with
a reviewed immutable revision, on a machine that can reach the model host:

```bash
# Replace REVIEWED_COMMIT_SHA with the actual reviewed 40-character model revision.
python -m dubverse_worker.models --fetch-asr small --revision REVIEWED_COMMIT_SHA --destination /models/qa-whisper
```

`QA_ASR_REQUIRED=true`, `QA_ASR_MODEL=small` and `QA_ASR_MODEL_PATH=/models/qa-whisper` activate
the verification gate in production Compose. The worker checks the fetcher's pin record and local file
digests before claiming work. It decodes each synthesized clip and compares the recognized words to
the intended normalized translation. An empty hypothesis or an existing hard lexical failure prevents
export. Results are stored with the verify checkpoint. This is a second model checkpoint within the
Whisper family, **not** an algorithmically independent recognizer, and is not a guarantee of accuracy.
The muxed file is also checked by the existing FFmpeg verification stage. Local development may leave
QA disabled, in which case the stage explicitly records it as unexecuted.

Pyannote remains optional and gated. Chatterbox cloning remains consent-gated; neither is a mandatory
dependency for the stock-voice product. Spleeter, WhisperX and ECAPA-TDNN have not been integrated or
live-tested by this change. The spectral separator and Whisper timestamps remain the working alternatives.
GPU inference, the additional models, and end-to-end multilingual production acceptance are still pending.

### One-command local model provisioning

Run on a provisioning host with the repository's locked ASR, MT conversion and TTS dependencies
installed, network access to the public model repositories and enough storage for both Whisper
checkpoints and all chosen translation pairs:

```bash
cd worker
python -m dubverse_worker.provision_models --root /srv/dubverse/models --download
python -m dubverse_worker.provision_models --root /srv/dubverse/models
```

The first command resolves immutable revisions, downloads or converts the two Whisper checkpoints
and the registered local NMT pairs, and installs the pinned Kokoro assets. The second only verifies local
files, never downloads them. Mount that directory read-only as /models for production Compose.
Primary ASR pin verification is mandatory by default in that deployment. Model integrity checks
do not constitute successful inference; perform the real acceptance matrix before offering the service.

The production mix now honors the operator's chosen separation provider and applies the planner's
actual bounded timing fit. The local spectral-mask model-free separator is enabled in the production
example; this is not a neural Spleeter model and cannot guarantee clean dialogue removal, particularly
on mono material. When a clip needs a shorter translation beyond the approved stretch bound, the
worker fails with ALIGNMENT_REGENERATION_REQUIRED instead of chopping words off.
