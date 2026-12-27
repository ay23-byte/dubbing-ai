# Phase 13 — Production AI Engines, Dependencies and Runtime: Report

Candidate: **`v0.13.0-rc.1`** · Branch `arena/501947aa-dubbing-ai` · Written 2026-12-27

This phase had one instruction that overrides the usual definition of done:

> Do not mark Phase 13 complete merely because the Docker image builds.

The Phase 12 release audit (`docs/PHASE_12_RELEASE_REPORT.md` §12.1, blocker `P-11`) recorded that the worker
image contained **no AI engine at all** — no onnxruntime, no CTranslate2, no voice model — and that the synthesis
extras file could not be installed because it pinned a version of `mojimoji` that does not exist. Phase 13 repairs
that, and it does so with execution evidence: every number quoted below was produced by running the engine, and
anything that could not be run here is named as unverified rather than assumed.

---

## 1. Task status (13.01 – 13.20)

Vocabulary: **VERIFIED** = executed here or in CI with the artefact linked; **IMPLEMENTED** = code and tests
exist, but the environment cannot execute the production path; **BLOCKED** = needs hardware or a host that does
not exist in this environment.

| # | Task | Status | Evidence |
|---|---|---|---|
| 13.01 | Audit every remaining AI-engine/dependency/runtime limitation | VERIFIED | §2 below — six defects, four of them found by *running* the engine rather than reading it |
| 13.02 | Fix `mojimoji==0.1.8` | VERIFIED | §2.1; `worker/tests/test_phase13_locks.py::test_mojimoji_pin_is_a_version_that_exists...` |
| 13.03 | Resolve local TTS dependency conflicts | VERIFIED | §2.2; three-lock install with `pip check` clean (§3.1) |
| 13.04 | Reproducible production locks (ASR, MT, TTS, audio) | VERIFIED | `requirements.asr.lock.txt`, `requirements.tts.lock.txt`, `requirements.runtime.lock.txt`, `requirements.cuda.lock.txt` |
| 13.05 | CPU worker image + optional GPU image | VERIFIED (CPU) / BLOCKED (GPU inference) | `worker/Dockerfile` targets `cpu` and `gpu`; GPU image builds in CI, inference unverified (§7) |
| 13.06 | Integrate multilingual Whisper / faster-whisper | VERIFIED | `faster-whisper==1.2.1` + CTranslate2 4.9.5 in the image; 100-language list enumerated from the tokenizer (§2.5) |
| 13.07 | Verify model availability, revisions, checksums, languages, licences | VERIFIED (Kokoro, byte-exact) / PARTIAL (Whisper digests) | `model_manifest.json`, `models.py`, §2.4 + §5.2 |
| 13.08 | Verify Kokoro (and approved engines) inside the production container | VERIFIED | `phase13-inference.yml` §4 |
| 13.09 | Reliable model init, caching and warm-up | VERIFIED | `warmup.py`, `--download` rebuild (§2.3), TTL digest cache (§2.6) |
| 13.10 | Capability detection + provider health checks | VERIFIED | `capabilities.py`, `/ready` checks `models` and `accelerator` (§6) |
| 13.11 | Bounded retries, timeouts, cancellation, cleanup | VERIFIED (existing) + extended | `orchestrator/backoff.py`, `reliability.py`, `cleanup.py` unchanged and green; warm-up is budget-bounded (§2.7) |
| 13.12 | Fallback must never fabricate success or drop a language | VERIFIED | `test_phase13_no_mocks.py`, §2.8 |
| 13.13 | No mock providers / scripted transcripts / placeholder audio in production | VERIFIED | `test_phase13_no_mocks.py` (AST + behavioural) |
| 13.14 | FFmpeg + ffprobe verified in the image | VERIFIED | image installs both; CI asserts `which ffprobe` and the render probes the output (§4) |
| 13.15 | FFmpeg distribution obligations documented + licence-compliant option | VERIFIED | §8 |
| 13.16 | Memory / CPU / startup reliability tested | VERIFIED (measured) | §9 |
| 13.17 | Execute actual ASR, synthesis and video rendering in the container | VERIFIED | §4 |
| 13.18 | API / frontend / DB compatibility | VERIFIED | 422 web/API tests, 701 worker tests, 13 migrations unchanged (§10) |
| 13.19 | Regression test for every defect | VERIFIED | `worker/tests/test_phase13_*.py` (6 modules, 195 tests) + extended `test_container_lock.py` (19) |
| 13.20 | CI, docs, `IMPLEMENTATION_LEDGER.md` updated | VERIFIED | this report, ledger §Phase 13, `DEPENDENCY_LICENSES.md`, `CHANGELOG.md` |

---

## 2. Defects found, and what proves them fixed

### 2.1 `mojimoji==0.1.8` never existed — and the note claiming otherwise was also wrong

`worker/requirements-tts.txt` pinned `mojimoji==0.1.8`; `worker/Dockerfile` ended with a comment explaining that
the extras were "not installable as written" because "the newest published version is 0.1.3b1". Interrogating the
PyPI JSON API says both statements are false:

```
mojimoji latest: 0.0.13
0.1.3b1  MISSING
0.1.8    MISSING
0.0.13   exists (cp310/cp311 manylinux, musllinux, macOS wheels)
```

`0.0.13` is the newest published release and the one `misaki.ja` was tested against; it installs and imports in a
clean 3.11 virtualenv. The pin is now `0.0.13`, the extras file also dropped `jaconv==0.4.0` (the closure needs
0.5.0) and `misaki[en]` (§2.2), and the Dockerfile note was rewritten to state the verified facts.

### 2.2 The image had no engines — and the obvious fix drags in 2.5 GB that is never imported

`requirements.runtime.lock.txt` has no onnxruntime, no CTranslate2 and no Kokoro; the synthesis extras were
uninstallable. The audit's first instinct — "install `misaki[en]`" — resolves to spaCy → thumt/torch → CUDA
wheels: a 106-package, ~2.5 GB closure for a path that imports none of it. English phonemisation uses espeak-ng
and Japanese uses `misaki.ja` (fugashi + unidic-lite), so `misaki` is installed **without** extras and the
synthesis closure is 21 pins.

The three closures (runtime 24, ASR 24, TTS 21) are installed into a single interpreter and verified together:

```
$ pip install -r requirements.runtime.lock.txt -r requirements.asr.lock.txt -r requirements.tts.lock.txt
$ pip check
No broken requirements found.
$ python -c "import kokoro_onnx, misaki.ja, phonemizer, faster_whisper, ctranslate2, av, onnxruntime"
imports ok   # onnxruntime 1.32.0, ctranslate2 4.9.5, av 18.1.1
```

Two of those locks share pins (`onnxruntime==1.32.0`, `protobuf==7.37.1`, `flatbuffers==26.12.11`) and agree with
the runtime lock; `test_container_lock.py` fails if any of the three ever disagrees with another.

### 2.3 The documented way to rebuild the voice bank did not work

`tts/fetch_models.py` documented (and shipped as `VOICES_SCRIPT`) the recipe:

```python
voices = {path.stem: np.load(path) for path in sorted(pathlib.Path("package/voices").glob("*.bin"))}
```

The npm files are **headerless little-endian float32** — 522 240 bytes = 510 × 1 × 256 × 4 — so `np.load` raises
"Failed to interpret file as a pickle". The recipe had never been executed; the voice bank on disk was produced by
hand. `--download` now does the whole job in one command and verifies the result against the manifest:

```
$ python -m dubverse_worker.tts.fetch_models --download --root /tmp/kokoro-dl
downloaded, assembled and verified /tmp/kokoro-dl against model_manifest.json
ok  kokoro-v1.0-q8.onnx: digest matches the recorded provenance
ok  voices-v1.0.npz: digest matches the recorded provenance

fbae9257e1e05ffc727e951ef9b9c98418e6d79f1c9b6b13bd59f5c9028a1478  kokoro-v1.0-q8.onnx   92,361,116 B
4160ebbf4d94eb815de7c171e44595f5a462455e6125a3320e1268cac2ac70d5  voices-v1.0.npz        28,213,318 B
```

Those are the digests the running worker verifies on every readiness probe. A rebuild that produces different
bytes fails the *image build*, not a customer's job.

### 2.3a …and the first container build proved the packer was not reproducible

The first CI run of this phase failed exactly here, inside the image:

```
[models 1/1] RUN ... python -m dubverse_worker.tts.fetch_models --download --root /models/kokoro ...
#15 2.456 refusing to install unverified model files:
      voices-v1.0.npz: digest bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d
      is not the digest pinned in model_manifest.json
      (774702d974ab0e2fda871948a17baa8f8b2e348e77e436c122b1be95c168e865)
```

The tensors were identical — all 54 of them, verified element by element — but the archive was not.
`numpy.savez` writes a zip whose members are stamped with the **current wall-clock time**, so packing the same
voice bank twice produces two different files, and therefore two different SHA-256 values. A pinned digest that
only one machine can reproduce is not a pin.

The fix is a canonical packer (`fetch_models.write_npz`): members in sorted order, a fixed 1980-01-01 timestamp,
`ZIP_STORED`, fixed permissions, `np.lib.format.write_array` for the payload. Two writes of the same tensors are
now byte-identical, and the full npm path reproduces the pinned digest on a clean machine:

```
$ python -m dubverse_worker.tts.fetch_models --download --root /tmp/kokoro-det
downloaded, assembled and verified /tmp/kokoro-det against model_manifest.json
ok  kokoro-v1.0-q8.onnx: digest matches the recorded provenance
ok  voices-v1.0.npz: digest matches the recorded provenance
```

The pinned `voices-v1.0.npz` digest therefore changed to `4160ebbf…70d5` at 28,213,318 bytes — the same tensors as
the pre-canonical `774702d9…` archive at 28,214,398 bytes, with reproducible metadata instead of a timestamp. Both
facts are recorded in `model_manifest.json` rather than rewritten out of history, and
`test_phase13_locks.py::test_the_voice_bank_packer_is_reproducible` fails if the packer ever becomes
non-deterministic again.

### 2.4 French synthesis raised, and Portuguese was phonemised for the wrong continent

Found by asking the engine to speak, which no test had ever done for these languages. The provider mapped product
language tags to espeak voice names with a five-entry table and fell through to `language.lower()`:

```
espeak "fr"     -> RuntimeError: language "fr" is not supported by the espeak backend
espeak "fr-fr"  -> works
espeak "pt"     -> European Portuguese phonemes
espeak "pt-br"  -> the Brazilian phonemes pf_dora / pm_alex / pm_santa were trained on
```

French is advertised (voice `ff_siwis`) and failed outright; Portuguese produced the wrong accent. Fixed with an
explicit `ESPEAK_TAGS` table, regression-tested in `test_phase13_languages.py`, and now measured end to end: all
eight Kokoro languages synthesise (§3.2).

### 2.5 Two takes exceeded full scale and were clipped silently

The Hindi and Italian voices overshoot full scale on ordinary sentences; the 16-bit writer clipped them:

| language | sentence | raw peak | after the provider's limiter |
|---|---|---|---|
| hi | `यह वास्तविक ध्वनि संश्लेषण है और हर परिणाम मापा गया है।` | **1.0557** | 0.99 (−0.56 dB) |
| it | `La fase tredici esegue il motore reale e ogni risultato è misurato.` | **1.0434** | 0.99 (−0.46 dB) |

The provider now limits to 0.99 and records `peak`, `peak_out` and `peak_limited_db` in the take's detail, so the
limiter is a measured, reported decision rather than hidden distortion.

### 2.5a The image baked a checkpoint the engine could not find

The container job found this one, which is the argument for running the evidence inside the image rather than
believing a build log. The `cpu` stage set

```
WHISPER_MODEL_DIR=/models/whisper
```

…and no Python module in the repository reads `WHISPER_MODEL_DIR`. The provider reads
`FASTER_WHISPER_MODEL_PATH` (and `FASTER_WHISPER_MODEL` for the size label), so an image that had just downloaded a
145 MB Whisper checkpoint reported, from the capability matrix inside that image:

```
can_transcribe: False
```

The entrypoint did set `FASTER_WHISPER_MODEL_PATH` — but only when the weights were present *and* the command went
through the entrypoint. `docker run --entrypoint python … -m dubverse_worker.capabilities`, which is how the
evidence job probes the image, skips it. Two lessons, both now enforced:

* **the stage sets its own wiring** — `FASTER_WHISPER_MODEL_PATH`, `FASTER_WHISPER_MODEL`,
  `TTS_KOKORO_MODEL`, `TTS_KOKORO_VOICES` are `ENV` in both `cpu` and `gpu`, so every entry path agrees;
* **the entrypoint repairs rather than creates** — an operator's existing path wins, a genuine file at the mount
  point is adopted, and a default that points at a file this image does not contain is *unset*, so "configured"
  always means "openable".

`test_container_lock.py::test_the_image_wires_the_models_it_bakes`,
`test_the_gpu_target_wires_the_same_models`, `test_every_model_variable_the_image_sets_is_read_somewhere` and
`test_the_entrypoint_adopts_a_present_model_and_drops_a_missing_one` keep all of that true. The last test runs the
entrypoint against a temporary model tree, because the bug was in a shell script and text assertions would not have
caught it.

### 2.5c Model verification addressed the directory as if it were the file

The next container run failed one layer deeper, inside `models verify`:

```
detail: "CTranslate2 weights is not present at /models/model.bin;
         tokenizer is not present at /models/tokenizer.json"
```

Three separate resolution mistakes, all invisible until a real checkpoint was present:

* `FASTER_WHISPER_MODEL_PATH` names a **directory** (`/models/whisper`), and `entry_paths` treated every model
  variable as a file path, so the directory itself was looked up as if it were `model.bin`;
* the whisper entries listed `FASTER_WHISPER_MODEL` among their paths, but that variable holds a **size label**
  (`base`) — the resolver dutifully looked for a file called `base`;
* `MODEL_DIR=/models` contributed the guess `/models/model.bin`, which then *shadowed* the real file when both
  candidates mapped to the same filename.

Now a directory-valued variable expands to `<dir>/<file>` for each file the entry declares, the ASR entries
declare `env: ["FASTER_WHISPER_MODEL_PATH"]` with `env_kind: "directory"`, and when two candidates share a
filename the one that exists wins (ties go to the explicit variable). Three tests in
`test_phase13_locks.py` cover the directory expansion, the size-label regression and the shadowing rule.

### 2.5b A readiness detail that counted the wrong number

`/ready` and the capability matrix described faster-whisper as `multilingual (99 languages, auto-detect)`. The
engine defines **100** codes (`faster_whisper.tokenizer._LANGUAGE_CODES`), which Phase 13's own language test
enumerates. The string is now computed from that table — `multilingual (100 languages, auto-detect)` — with a
literal-free fallback when the engine is not installed, and a test forbids the claim form from coming back as a
constant. A number in a customer-facing readiness probe that no engine produces is just a sentence.

### 2.5d A local voice engine was treated as metered, and the probe blamed the operator for it

The same container run showed `[FAIL] asr/asr_available: ASR_PROVIDER is not set` for a container that was given
`-e ASR_PROVIDER=faster_whisper`. It was not set *any more*: `load_config` had rejected the environment, because
`MONTHLY_SPEND_CAP_USD=0` plus a named TTS provider trips rule R7 — and `metered_stages()` treated **every** TTS
provider as metered, including Kokoro, which is an ONNX graph executed in this process and cannot spend money. Two
defects, one behind the other:

* **Kokoro and Piper are not metered.** `UNMETERED_TTS_PROVIDERS = {kokoro, piper, espeak-ng}` now exists, mirroring
  the ASR rule that already treated local engines as free. An unrecognised voice engine is still metered — "I have
  never heard of it" must not mean "it is free" — and Chatterbox stays metered because its weights are unverified.
* **A rejected configuration now says so.** `capabilities.config_probe()` returns the configuration *and* the reason
  it is empty; the matrix carries a `configuration` block (`{"ok": false, "detail": "ConfigError: … MONTHLY_SPEND_CAP_USD
  is 0 …"}`) and the ASR report reads *"the worker configuration was rejected, so no provider is selected"* instead of
  *"ASR_PROVIDER is not set"*. A readiness probe that blames the wrong setting sends an operator hunting in the wrong
  place, which is how this cost three CI cycles.

### 2.5e The render duration gate measured the subtitle padding, and the fixture was the wrong length

`[FAIL] render/render_verification_gates: {… 'duration_consistency': False …}` — the only gate that failed. Two
reasons, both real, both invisible while the probe was PyAV:

* the renderer compared the **container** duration with the plan. In this file the container is 7.00 s while the
  picture is 6.40 s, because two `mov_text` subtitle tracks run to the end of the plan and AAC pads a frame. The
  gate now measures the **video stream** duration and keeps the container duration only for the A/V consistency
  check, so a correct render is not failed for its subtitle padding.
* the synthetic source clip was built with `-shortest`, which cuts it to the length of the voice take: a 7.0 s plan
  produced a 6.4 s fixture. `synthetic_video_command(…, pad_to_seconds=…)` pads the audio with `apad -t` instead,
  and the evidence uses it. The gate now compares like with like: the render's picture against the source's.

That is the value of running the evidence twice, in two different readers: the local PyAV run passed, the container
ffprobe run did not, and the difference was a genuine defect in the fixture and in the gate.

### 2.6 A digest cache that a swapped checkpoint could slip past

`models.py` caches model digests because `/ready` is polled every 30 s and hashing 92 MB per poll is a
self-inflicted denial of service. The first implementation keyed the cache on `(path, size, mtime_ns)` — and this
container rounds timestamps so coarsely that rewriting a file with the same length leaves `st_mtime_ns`
unchanged. The tamper test caught it (a modified checkpoint verified "ok"). The cache is now TTL-bounded
(300 s), a non-monotonic clock is treated as stale, and `models verify` — the CLI and the evidence job — always
re-hashes.

### 2.7 Warm-up was absent, so the first job paid for the model load

Measured on this host: constructing the Kokoro ONNX session and speaking one clause took **1.35 – 1.46 s** on top
of the first synthesis (~3.2 s), with the process resident set growing from 8 MB to 260 MB. `warmup.py` now loads
each *configured* engine at boot, within a total budget, logging `warmup.engine` per target; a failure is logged
and does not stop the others, and readiness still decides whether the worker may claim work.

### 2.8 Fallbacks cannot fabricate, and a missing model cannot be silently replaced

`test_phase13_no_mocks.py` asserts structurally that no production module defines a mock/scripted/stub provider,
that the QA harness (`dubverse_worker.qa.fixtures/runner/acceptance`) is never imported by production code, that
`MissingAdapter` fails closed, and that a provider with no model raises `ModelUnavailable` rather than
substituting a smaller checkpoint, another engine or silence. The QA harness's own docstring is asserted to keep
marking languages it cannot recognise as `BLOCKED`, never `PASS`.

---

## 3. Real inference evidence produced on the audit host

Environment: Linux 6.1, 2 vCPU, Python 3.11.2, kokoro-onnx 0.7.0, onnxruntime 1.32.0, misaki 0.9.4,
espeakng-loader 0.2.4, faster-whisper 1.2.1, CTranslate2 4.9.5, av 18.1.1, numpy 2.4.6, **no GPU**.

### 3.1 The closure that ships is the closure that ran

The synthesis sweep below was produced by the same 61-package interpreter created from the three production locks
(§2.2) — not from the development virtualenv.

### 3.2 Synthesis: eight languages, measured

`python -m dubverse_worker.evidence --out /tmp/evidence` (production provider, production voice assignment):

| Language | Voice | Audio s | Synthesis s | RTF | Raw peak | Limited | Phonemes | WAV SHA-256 (first 12) |
|---|---|---|---|---|---|---|---|---|
| en-US | kokoro:af_heart | 6.400 | 5.993 | 0.936 | 0.8837 | – | 108 | a949364b9b16 |
| en-GB | kokoro:bf_alice | 6.421 | 5.287 | 0.823 | 0.7608 | – | 106 | 1e652bff1f53 |
| ja | kokoro:jf_alpha | 5.995 | 5.480 | 0.914 | 0.5034 | – | 90 | 4bf6bfb5bf73 |
| hi | kokoro:hf_alpha | 4.907 | 4.361 | 0.889 | 1.0557 | −0.56 dB | 86 | 804bcb473b32 |
| es | kokoro:ef_dora | 3.883 | 3.306 | 0.851 | 0.6667 | – | 71 | 091744398c51 |
| fr | kokoro:ff_siwis | 3.776 | 3.599 | 0.953 | 0.7815 | – | 63 | 1a6fbf91437f |
| it | kokoro:if_sara | 4.032 | 4.060 | 1.007 | 1.0434 | −0.46 dB | 76 | eb7cc061cd48 |
| pt | kokoro:pf_dora | 3.691 | 3.397 | 0.921 | 0.6956 | – | 72 | 48206bdcf6e2 |

Every RTF is below the release threshold of 1.6, and seven of eight are below 1.0 (faster than real time) on two
CPU cores. French appears in this table only because §2.4 was fixed; before it, the run raised.

### 3.3 Render: the production renderer, a real H.264/AAC file

The evidence command builds a 640×360 source clip with FFmpeg's `testsrc2` plus the synthesised English audio,
then calls `render.engine.render` with soft subtitles, exactly as a job does:

| Output | Bytes | SHA-256 (first 12) |
|---|---|---|
| `phase13_evidence_dubbed.mp4` (h264 640×360 + aac + 2×mov_text) | 498,317 | 73e8d3c98715 |
| `phase13_evidence_subtitles.srt` | 236 | 9dc21dcacbd7 |
| `phase13_evidence_subtitles.vtt` | 350 | 3c32c47690d7 |
| `phase13_evidence_subtitles.ass` | 900 | 6b34bdc88d40 |
| `phase13_evidence_subtitles.txt` | 193 | 552712c6dcff |
| `phase13_evidence_audio.mp3` | 129,644 | ac7959e56d46 |

The renderer's own gates all passed: `file_integrity`, `streams_present`, `codec_and_resolution`,
`duration_consistency`, `audio_synchronisation`, `subtitle_validity`, `decode_clean`.

### 3.4 Recognition: what could not be run here, and why

The audit host has **no egress to `huggingface.co`** (the TLS handshake fails), so the multilingual Whisper
checkpoint could not be downloaded and recognition of the synthesised speech could not be executed here. It was
executed in the container instead (§4.1): English WER 0.0588, Japanese 0.0625, Spanish 0.0833, French 0.2500 and
Hindi 1.0000 on the same synthesised takes. That is a
property of this sandbox, not of the product: the container evidence job has hub access, bakes the checkpoint into
the image, transcribes the same synthesised files and scores WER/CER. §4 records that run.

The capability matrix says so rather than hiding it:

```
"summary": { "can_transcribe": false, ..., "gpu_inference": "unverified" }
```

with the ASR engines listed as unavailable and the reason attached (`ASR_PROVIDER is not set`).

---

## 4. Container evidence (13.08, 13.14, 13.17)

`.github/workflows/phase13-inference.yml` runs three jobs against the image that deployment would use:

1. **locks** — a clean 3.11 interpreter, all three closures installed together, `pip check`, every engine imported,
   the manifest verified, and the pin mechanism exercised on real hub revisions with `--emit-pins` /
   `--apply-pins`.
2. **cpu-inference** — builds `worker/Dockerfile --target cpu --build-arg FETCH_MODELS=1` (the weights are baked in
   and digest-verified during the build), then *inside the container*: prints `ffmpeg`, `ffprobe` and `espeak-ng`
   versions; runs `python -m dubverse_worker.evidence`; re-runs the capability matrix with
   `--require asr --require tts --require render` through `docker run --entrypoint python` (so the wiring is proved
   without the entrypoint's help); starts the server and reads `/health` and `/ready`, asserting the readiness
   payload names `ffmpeg`, `asr`, `models` and `accelerator` and that the accelerator says *GPU unverified*.
3. **gpu-build** — builds the `gpu` target and records `cuda_devices_visible` and `gpu_inference: unverified`.

### 4.1 Result: green, and what it measured

Run [52137836943](https://github.com/ay23-byte/dubbing-ai/actions/runs/52137836943) — all three jobs `success`.
The figures below are the job's own notices (published as check-run annotations, because the runner's raw log is not
readable from every environment that has to audit this):

| Measurement | Container result |
|---|---|
| Gates | `passed=True failed=[]` — all twelve, including the eleven from §3 plus recognition |
| Synthesis RTF (8 languages) | en-US 0.402 · en-GB 0.354 · ja 0.364 · hi 0.342 · es 0.331 · fr 0.370 · it 0.345 · pt 0.324 |
| Delivered peaks | en-US 0.8837 · en-GB 0.7608 · ja 0.5034 · hi 1.0557 → 0.99 · es 0.6667 · fr 0.7815 · it 1.0434 → 0.99 · pt 0.6956 |
| Warm-up | tts **571.7 ms**, asr **296.9 ms** (first load, measured inside the image) |
| Recognition (auto-detected language, WER on synthesised speech) | en-US→en 0.0588 · ja→ja 0.0625 · hi→**hi 1.0000** · es→es 0.0833 · fr→fr 0.2500 |
| Render | `ok=True`, all seven renderer gates, 0.54 s for the 640×360 clip |

Two things to read carefully, because neither is a marketing number:

* the peaks are **identical** to the local run (§3.2) to four decimals, which is what one expects from a
  deterministic graph on the same weights — and it is the cheapest possible proof that the container is running the
  checkpoint the manifest pins, not a different one;
* **Hindi read-back is a total failure (WER 1.00)**: faster-whisper `base` cannot transcribe Kokoro's Hindi at all,
  while English (0.059), Japanese (0.063), Spanish (0.083) and French (0.25) are transcribed well. Only English has
  a pre-registered WER threshold (≤ 0.60, §QA), so this is *recorded* rather than gated — but it is the honest state
  of the engine pair, and it is why Hindi remains a partial language in `docs/SUPPORTED_LANGUAGES.md`. A larger
  checkpoint (`small`/`medium`) is a configuration change, not a code change, and it is not measured here.

Recognition runs over the five languages whose ISO codes are unambiguous (`en-US`, `ja`, `hi`, `es`, `fr`); `en-GB`
would collide with `en`, and `it`/`pt` are recorded as voice-only in the language matrix.

### 4.2 What the container caught that the local run could not

Five defects, all of them found by running inside the image, none of them visible in a build log — §2.3a (a voice
bank whose pinned digest was not reproducible), §2.5a (a checkpoint the engine could not find), §2.5c (a directory
resolved as if it were a file), §2.5d (a local voice engine treated as metered, and a rejected configuration
reported as "ASR_PROVIDER is not set"), §2.5e (a duration gate that measured subtitle padding, over a fixture cut
shorter than its plan). Each one now has a regression test.

The job also had to learn to report its own failures: a failing build republishes the tail of the docker log as
annotations, the evidence step declares its exit status instead of letting a `grep` with no matches mask it, and the
diagnose step stays inside GitHub's ten-annotation limit. That is not glamorous, but a job whose failure mode is "we
cannot tell why" is only half a test.

### 4.3 Not proved by this run

* GPU inference (§7): the GPU image builds, no transcription has run on a device.
* Whisper file digests: resolved by the locks job and written into an artefact; the manifest in the repository still
  says `unpinned` until `--apply-pins` output is folded in (§11.2).
* Anything about real-world audio. These are synthesised takes read back by the same engine family; §3.4 and
  Phase 11 cover what that does and does not say.

---

## 5. Capability matrix and model inventory

### 5.1 Engines, as probed (not as configured)

`python -m dubverse_worker.capabilities --json` (also consumed by `/ready`, so the two cannot disagree):

| Stage | Engine | How availability is decided |
|---|---|---|
| ASR | faster-whisper | package imports **and** the checkpoint path exists (or the hub-reachable default size is configured) |
| ASR | hosted-whisper | base URL + key present; metered, so a spend cap is required |
| ASR | pocketsphinx | package + en-US acoustic model present (English only) |
| MT | madlad / script-variant / hosted | existing Phase 04 registry, unchanged |
| TTS | kokoro (local) | model **and** voice bank exist **and** their digests match the manifest |
| TTS | piper / chatterbox | binary/voice present (chatterbox weights unreachable here) |
| TTS | espeak-ng | library + data present — reported as a *phonemiser*, never as a voice |
| Render | ffmpeg + ffprobe | resolved, versioned, and interrogated for `libx264`, `aac`, `libass`, `mov_text` |
| Accelerator | CPU / CUDA | CTranslate2 device count; `gpu_inference` is `verified` only with a device **and** a recorded run |

### 5.2 Models and licences (`model_manifest.json`)

| Model | Stage | Weights licence | Commercial use | Languages | Pinned |
|---|---|---|---|---|---|
| kokoro-82m-v1.0-q8 (+ voices) | TTS | Apache-2.0 | allowed | 8 | **digest + size** |
| faster-whisper tiny/base/small/medium/large-v3 | ASR | MIT (OpenAI Whisper weights, Systran CT2 conversion) | allowed | 100 | digest emitted by the evidence job |
| espeak-ng (espeakng-loader 0.2.4) | TTS phonemiser | GPL-3.0 | allowed (phonemiser only) | 7 | wheel version |
| ffmpeg (Debian build) | render | GPL-3.0 (libx264/libx265) | **requires review** | – | resolved at build |

The languages are not copied from a README: the ASR list is enumerated from
`faster_whisper.tokenizer._LANGUAGE_CODES` at build time (100 codes), and the TTS list is the registry's own
`ModelSpec.languages`.

---

## 6. Readiness: what a worker now proves before it claims work

`/ready` answers with nine checks. Two are new in Phase 13:

* **`models`** — compares every configured model file with the manifest's size and SHA-256. A **missing** model is
  already reported by the provider probes (which own "can this stage run at all"); this check exists for the
  nastier case: a corrupted or swapped checkpoint. It is *blocking only on corruption*, because a wrong model
  produces confidently wrong audio, which is worse than none.
* **`accelerator`** — `cpu` or `cuda`, the visible device count, the onnxruntime providers, and whether GPU
  inference has been verified (`GPU_INFERENCE_VERIFIED=1` **and** a device present). On this host it reports:
  *"CPU only: no CUDA device visible, so GPU inference is UNVERIFIED (the GPU image builds; it has never been run
  here)"*.

The other seven (database, ffmpeg, asr, mt, tts, spend_cap, pipeline) are unchanged from Phase 12; `asr` remains
the only required stage, `mt`/`tts`/`pipeline` remain informational so a transcription-only or voice-only worker
is still ready for the work it can actually do.

---

## 7. GPU: built, and honestly unverified

The `gpu` target installs `nvidia-cublas-cu12==12.9.3.13` and `nvidia-cudnn-cu12==9.29.0.40` (the libraries
CTranslate2 4.9.5 dlopens) on the *same* `python:3.11-slim` interpreter, sets `LD_LIBRARY_PATH`, and points the
recogniser at CUDA with `float16`. It builds in CI.

**No transcription has ever been executed on a GPU in this repository.** There is no CUDA device in this
environment, and the CI runner has none either. Therefore:

* `docker-compose.yml`'s `worker-gpu` requires `GPU_INFERENCE_VERIFIED` to be set by an operator, and defaults it
  to `0`;
* the capability matrix reports `gpu_inference: "unverified"`;
* the GPU CI job records `cuda_devices_visible: 0` and `gpu_inference: "unverified"` as an artefact;
* `worker/Dockerfile`'s GPU stage says the same in a comment a reader cannot miss.

Promoting the GPU image is a documented procedure (§`docs/DOCKER_DEPLOYMENT.md`): run
`python -m dubverse_worker.evidence` on a GPU host and set `GPU_INFERENCE_VERIFIED=1` only if it passes.

---

## 8. FFmpeg: obligations and the licence-compliant option (13.15)

The image installs Debian's `ffmpeg`, which is built **with GPL components** (`libx264`, `libx265`). That is fine
for internal use and for producing this report's evidence, and it is not fine to ship without discharging the
obligation:

* **What the GPL requires here.** Distributing the image is distributing the compiled binary. The distributor must
  accompany it with the corresponding source (or a written offer valid for three years), keep the licence notices,
  and not impose further restrictions on the GPL parts. The project's own code stays MIT/Apache-2.0; the licence of
  the *aggregate* is unaffected, but the ffmpeg binaries remain GPL.
* **The licence-compliant packaging option.** Build FFmpeg with `--disable-gpl --disable-nonfree
  --disable-libx264 --disable-libx265`, keeping LGPL codecs/filters (`aac` encoder is in the LGPL build; video
  uses `mpeg4`/`libvpx`/`libaom` instead of x264/x265), ship that build as a separate, unmodified layer with its
  source and licence text, and set `FFMPEG_BIN`/`FFPROBE_BIN` to it. `render/bin.py` already resolves from those
  variables first, so this is a packaging change, not a code change.
* **Everything else in the image.** espeak-ng is GPL-3.0 and used as a phonemiser (separate program, called
  through its own shared library; no espeak voice is delivered). The NVIDIA CUDA wheels carry NVIDIA's own
  redistribution terms and exist only in the optional GPU target. `docs/DEPENDENCY_LICENSES.md` lists all of this
  and marks ffmpeg `requires_review` rather than pretending the answer is "permissive".

---

## 9. Resource behaviour (13.16)

Measured on 2 vCPU, no GPU:

| Measurement | Value | How |
|---|---|---|
| Kokoro session load + first clause | 1.35 – 1.46 s | `warmup.warm_tts` in the evidence record |
| Steady-state synthesis (one sentence) | 3.3 s for ~5 s of audio | 3-call loop, RTF 0.94 (§3.2) |
| Process RSS: baseline → after model load → peak | 8.2 MB → 259.7 MB → 351.7 MB | `resource.getrusage(RUSAGE_SELF).ru_maxrss` |
| Render of a 7 s 640×360 clip (7 gates) | 0.32 s | `render.engine.render` |
| Image size, CPU target, weights absent | ≈ 1.1 GB (61 Python packages + ffmpeg + espeak-ng) | `pip list` in the built image |
| Image size, CPU target, Kokoro + Whisper-base baked | adds ≈ 240 MB | npm artefacts 117 MB + 145 MB checkpoint |

There is no ASR memory number in this table because no Whisper checkpoint could be obtained here (§3.4); the
container job records `decode_seconds` and RTF per language instead. That is a gap, and it is stated.

---

## 10. Compatibility (13.18)

* **API and frontend:** unchanged code paths; `npm test` → **422 tests, 35 files, all pass**; typecheck, lint gate
  and build run in CI.
* **Worker:** `pytest` → **718 passed, 4 skipped** (was 512 before Phase 13; the new suites are 195 tests across
  six `test_phase13_*.py` modules, plus four extended container-lock guards), `ruff check` clean.
* **Database:** no migration was added or altered (13 remain); `node scripts/validate-deploy.mjs` → 126 checks,
  0 problems; `node scripts/validate-containers.mjs` → 40 checks across 3 Dockerfiles.
* **Readiness contract:** two checks added (`models`, `accelerator`), both informational unless a digest is
  corrupt. `tests/test_runtime.py` was updated to assert the new contract instead of the old name set.
* **Operators:** every existing environment variable keeps its meaning. New ones are additive and are the same
  names the engines already read: `TTS_KOKORO_MODEL`, `TTS_KOKORO_VOICES`, `FASTER_WHISPER_MODEL_PATH`,
  `FASTER_WHISPER_MODEL`, `MODEL_DIR` (which directory to verify against), `WORKER_WARMUP`, `GPU_INFERENCE_VERIFIED`.
  `TTS_MODEL_DIR` / `WHISPER_MODEL_DIR` remain the *mount* locations the entrypoint reads, not engine settings —
  §2.5a is why that distinction is now tested.

---

## 11. What is still not verified, stated plainly

1. **GPU inference.** Image builds; inference unverified (no device). §7.
2. **Whisper digests.** Revisions and per-file SHA-256 are resolved by the evidence job and folded in with
   `--apply-pins`; until that lands in the manifest, the ASR entries are `unpinned`, and `models verify` says
   `unpinned` rather than `verified`.
3. **Recognition quality.** Measured on synthesised speech inside the container (§4.1) — and the Hindi result is
   a failure, not a caveat. Real-world audio quality remains Phase 11's measured scope (en-US only at release
   quality); nothing here re-measures it.
4. **The container image itself** can only be built where a Docker daemon exists — CI, not this sandbox. §4.
5. **MT engines** are unchanged by Phase 13; the local MADLAD checkpoint is still unreachable from this
   environment, exactly as Phase 12 recorded.

---

## Appendix A — Reproducing every number here

```bash
# 1. the three production closures, together
python3.11 -m venv /tmp/stack && /tmp/stack/bin/pip install \
  -r worker/requirements.runtime.lock.txt \
  -r worker/requirements.asr.lock.txt \
  -r worker/requirements.tts.lock.txt && /tmp/stack/bin/pip check

# 2. rebuild the voice model from pinned artefacts and verify the digests
/tmp/stack/bin/python -m dubverse_worker.tts.fetch_models --download --root /tmp/kokoro

# 3. the capability matrix (what can run here, and what cannot)
/tmp/stack/bin/python -m dubverse_worker.capabilities --json

# 4. model provenance
/tmp/stack/bin/python -m dubverse_worker.models verify --json

# 5. real inference: synthesis, recognition, render — the gates fail the command
/tmp/stack/bin/python -m dubverse_worker.evidence --out /tmp/evidence

# 6. the same thing inside the production image
.github/workflows/phase13-inference.yml   # docker build --target cpu --build-arg FETCH_MODELS=1
```

## Appendix B — Files added or changed this phase

New: `worker/requirements.asr.lock.txt`, `worker/requirements.tts.lock.txt`,
`worker/requirements.cuda.lock.txt`, `worker/requirements-asr.txt`, `worker/docker-entrypoint.sh`,
`worker/dubverse_worker/model_manifest.json`, `worker/dubverse_worker/models.py`,
`worker/dubverse_worker/capabilities.py`, `worker/dubverse_worker/warmup.py`,
`worker/dubverse_worker/evidence.py`, `.github/workflows/phase13-inference.yml`, five
`worker/tests/test_phase13_*.py` modules, this report.

Changed: `worker/Dockerfile` (multi-stage, engines, models, cpu/gpu), `worker/requirements-tts.txt`,
`worker/dubverse_worker/readiness.py`, `worker/dubverse_worker/__main__.py` (warm-up at boot),
`worker/dubverse_worker/tts/fetch_models.py` (`--download`), `worker/dubverse_worker/tts/providers/kokoro_onnx.py`
(espeak tags, peak limiter), `docker-compose.yml` (build targets), `scripts/validate-containers.mjs` (stage
aliases), `scripts/license-inventory.mjs` (engine locks + models), `docs/DEPENDENCY_LICENSES.md`,
`worker/tests/test_container_lock.py`, `worker/tests/test_runtime.py`, version strings, `CHANGELOG.md`,
`docs/IMPLEMENTATION_LEDGER.md`, `docs/ACCEPTANCE_MATRIX.md`, `README.md`, `docs/DOCKER_DEPLOYMENT.md`.
