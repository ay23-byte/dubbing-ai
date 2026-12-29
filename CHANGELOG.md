# Changelog

All notable changes to this project. Versions follow [Semantic Versioning](https://semver.org/); the release
candidate in this file is `v0.18.0-rc.1`, produced by Phase 18. Phase 17 shipped after 0.16.0-rc.1 and is
recorded below; the 25-cell acceptance matrix is still not executed, so 0.18.0-rc.1 is a candidate and not a
release.

The rule for this file: **a version is only listed as released when the release gate passed for it**, and a
number that was measured is written as a number. Where something is unverified, it says so.

---

## Unreleased — PR #19 CI and timing fixes

- Screen optional Hindi time expressions alongside neural paraphrases for audio overruns. Preserve
  dates, identifiers and verb tense, and measure each shortlisted take against the original limits.

- Compare multilingual calendar dates by month and day instead of rejecting an added numeric month.
  Preserve exact remaining numeric identifiers. Japanese labelled IDs are spoken digit by digit,
  and short scheduled-delivery phrasing is considered by the same semantic screen.
- Recover genuinely silent internal padding (peak below -48 dBFS; retain at least 120 ms)
  before retranslation and for candidate takes. No phoneme clipping or timing-limit change.

- Fix the measured-overrun dead end: generate bounded local neural alternatives, screen numeric facts,
  names, glossary and same-model round-trip agreement, and render real candidate WAVs. Keep the same
  maximum synthesis rate and alignment stretch. Refuse unresolved timing failures as before.
- Checkpoint the selected spoken translation with synthesis; alignment, subtitles, independent lexical
  verification, delivery and Phase 14 evidence all use the selected cues after a retry or resume.
  Same-model reverse translation is not an independent semantic quality approval.

- Match PostgreSQL credit function signatures explicitly for reserve and settle calls, including atomic delivery.
- Use the real seeded project title in browser lifecycle and screenshot assertions.
- Share measured silence budgets between synthesis and alignment, preserve segment IDs, and record the selected
  take's actual rate. Use bounded per-voice re-synthesis and sample-accurate placements; refuse speech overruns.
- Supply the source end token required by converted Marian models, respecting native CTranslate2 automatic EOS.
  Keep per-line translation and timing evidence when the cross-language run fails.
- Preserve canonical Hindi speech while generating romanized subtitles, select native Hindi voices, and test the
  larger Whisper small checkpoint for cross-language acceptance.
- Merge comma-delimited ASR fragments across a measured short pause, retaining the source timestamps.
- Replace Hindi/Japanese Marian weights with pinned MIT M2M100 int8 weights and explicit language tags;
  retain the Spanish Marian models. Invalidate the old model cache and record model-specific attribution.
  Live model quality and duration acceptance are pending the new CI run.
- Add focused timing and input-token regression tests. Full PostgreSQL, browser and live multilingual acceptance
  remain CI gates.

## [v0.18.0-rc.1] — 2026-12-26 — the release audit that decided not to call it a release

Phase 18 audited all eighteen phases against the repository rather than against the phase reports, and published
what it found. The headline is uncomfortable and deliberate: **the release candidate is not commercially ready**,
because the acceptance matrix that proves cross-language quality has not been executed and several external
prerequisites (legal review, a hosted environment, a translation model, a pager, a GPU host) belong to an operator,
not to this repository. `docs/PHASE_18_FINAL_AUDIT.md` is the verdict; this entry lists what changed in the code and
the record.

### Added

- **A mechanical repository audit** (`scripts/phase18-audit.mjs`, `npm run audit:phase18`): duplicate requirement
  ids, statuses outside the vocabulary, a summary table that disagrees with its own rows, TODO markers in product
  code, simulated behaviour defined outside `tests/`, unused declared dependencies, broken relative links, version
  drift, advertised features with no implementation or no evidence, and credential-shaped strings. It exits non-zero,
  so the ledger cannot silently rot again. Current run: **0 problems** across 328 requirements, 806 tracked files.
- **A CycloneDX 1.5 SBOM** (`scripts/sbom.mjs`, `npm run sbom`) built from `package-lock.json` and the worker's six
  `requirements*.lock.txt` files: **396 components, 328 npm + 68 Python**, each with a purl and, for npm, the licence
  from the installed manifest.
- **`docs/BUYER_DOCUMENTATION.md` rewritten as a handover package**: architecture, technical inventory, setup,
  deployment, environment template, schema, API surface, licence inventory, security posture, test evidence, known
  limitations, maintenance, infrastructure cost assumptions, ownership and third-party disclosures — each section
  naming the artefact that proves it, and each gap stated as a gap.
- **`docs/PHASE_18_FINAL_AUDIT.md`**: the twelve-section readiness report, including per-phase completion and the
  requirement-by-requirement evidence index.

### Changed

- **`docs/IMPLEMENTATION_LEDGER.md` repaired**: twenty-five colliding identifiers renumbered (`OPS-001…007` →
  `OPS-101…107`, `COM-005…007` → `COM-101…103`, `MT-001…010` → `MT-101…110`, `REL-004` → `REL-104`), nine
  non-vocabulary statuses mapped onto the six-word vocabulary with their qualifiers preserved, stale
  `NOT_STARTED` rows restated with executed evidence, and the summary table regenerated from the rows. It now
  covers **328 requirements** where the previous table counted 149. Totals: 253 VERIFIED, 46 IMPLEMENTED,
  2 IN_PROGRESS, 10 NOT_STARTED, 13 BLOCKED, 4 FAILED.
- **`README.md`** states the current version, what is verified, what is blocked and where the audit lives, instead of
  describing the product Phase 12 shipped.
- Version strings agree again (`package.json`, `package-lock.json`, `worker/dubverse_worker/__init__.py`,
  `worker/pyproject.toml`).

### Known limitations carried forward, unchanged and unsoftened

- The 25-cell acceptance matrix is **not executed**: 2 cells ran, both failed their registered gates. 23 cells are
  blocked (no translation model, compute window, disk).
- No translation provider is installed in the shipped image, so genuinely cross-language dubbing cannot run out of
  the box; same-language (`en-US` → `en-US`) dubbing is what the recorded evidence covers.
- No sample media ships with the application; a demonstration needs the operator's own authorised media.
- No marketplace, no legal review, no hosted staging or production deployment, no GPU execution evidence.

## [v0.17.0] — 2026-12-26 — production infrastructure, retention and operations

Phase 17 built the operational layer and exercised it on a real PostgreSQL 16 instance, without a cloud account.
Thirty-two tasks: twenty-five delivered, seven blocked (and named). Evidence: `docs/PHASE_17_REPORT.md`,
`docs/phase17/evidence/*.json`.

### Added

- **Retention and deletion** (`worker/dubverse_worker/maintenance.py`, migration `0014_deletion_completes.sql`):
  account deletion completes asynchronously, storage objects are swept, orphaned rows are reconciled; the deletion
  path was repaired (defect C-2) and the workdir sweep fixed (C-3).
- **Operational endpoints**: `/api/metrics` (Prometheus text format, token-gated, 401 without a token), honest
  `/api/ready` (503 with the blocking dependency named), kill switches (`server/switches.js`) that answer 503.
- **Backup, restore and rollback drills** (`scripts/phase17-drills.mjs`, `scripts/deploy-rollback.mjs`): seed,
  isolation, backup, restore, retention and orphan checks — 6/6, three consecutive runs; restore verified 19 tables,
  58 rows, 67 policies, 14 migrations.
- **Alert rules and delivery** (`deploy/k8s/40-maintenance.yaml`, `scripts/test-alert-delivery.mjs`): nine rules,
  anchors verified, 9/9 webhooks delivered, retry after 500 → 200.
- **A load test** (`scripts/load-test.mjs`): 41 988 requests in 20 s at 50 concurrency, p50 15.9 ms, p95 60.0 ms,
  p99 87.9 ms, error rate 0, limiter 5/20 allowed, 0 overshoot.
- **Security scanning** (`.github/workflows/security-scan.yml`, `.gitleaks.toml`) and `docs/SECURITY_AUDIT_PHASE_17.md`.

### Fixed

- Nine defects found by the drills and the smoke test, including: a CommonJS import in a migration (C-1), the
  deletion path (C-2), the workdir sweep (C-3), the kill switch not engaging (H-1), profile validation (H-2), API
  metrics absent (H-3), the retention job (H-4), a missing storage client (H-5) and `DATABASE_SSL` unread (H-6).

### Blocked in this phase, listed rather than hidden

- Image builds (no Docker daemon in the audit environment), Supabase auth/JWT/RLS (no project), remote-media SSRF
  (no such code path exists), alert delivery to a real pager, live rollback, staging/production deployment, the
  Stripe sandbox, and a production smoke test.

---

## [v0.16.0-rc.1] — 2026-12-26 — acceptance, honestly measured

Phase 16 was asked to prove the acceptance requirements and to verify Phases 13-15 independently. It did not accept
the release, and this entry says so: of the 25 required matrix cells, two ran, and neither of them passed its
registered gates. What changed is that the gaps are now measured and named instead of asserted.

### Added

- **A Phase 16 acceptance harness** (`worker/dubverse_worker/qa/phase16.py`): the 25-cell language × duration matrix
  with the source and target language written down per cell; a capability preflight that establishes what the host can
  actually do; per-cell feasibility with the measured reason a cell cannot run; three consecutive passes that keep
  their own records; the 25 scenarios with an evidence level each; and a scorecard that decides the seven run-level
  gates from measured values. 19 harness tests pin the invariants, including that a missing capability is BLOCKED and
  that no inherited threshold was weakened.
- **Continuous long-form fixtures** (`worker/dubverse_worker/qa/continuous.py`): distinct sentences synthesised once
  each and concatenated, with the sentence timeline and an exact reference transcript, because building a 15-minute
  cell by looping a 30-second excerpt measures those thirty seconds. Fixtures are cached with their digests so all
  three passes see identical audio.
- **Per-stage memory measurement** in the QA runner, one process per acceptance cell.

### Measured, and not good

- **`english-30s` and `english-120s` both FAIL.** Name recall is 0.750 (3/4) and 0.727 (16/22) against a gate of 1.0,
  and the two-minute case has two defective segments (one re-translation request, one truncated take).
- **The mix stage needs 2.25 GB for two minutes of programme** and 858 MB for thirty seconds — roughly 110× and 290×
  the programme's own float64 size. The 3 GB peak-memory gate is met on two minutes by a factor of 1.4.
- **Multi-speaker dubbing still fails** (scenario 16.02: WER 0.5222, CER 0.3878, name recall 0.667, number recall
  0.500), reproducing by a different harness what Phase 15 measured.
- **Translation quality has no measurement at all**: no translation provider exists on this host, so 20 of 25 cells
  and the chrF gate are BLOCKED. Non-English recognition is blocked with them — the only installed acoustic model is
  en-US.

### Scenario coverage closed

Four scenarios that had been blocked for missing material now run, because the material can be made honestly:

- **Fast and slow delivery** (16.05, 16.06): the same script synthesised at 1.30× and 0.85×, with the rate and the
  measured words-per-minute in the fixture manifest. Both fail — one re-translation request and one truncated take
  each — and that is a finding, not an excuse.
- **A music bed** (16.08): a bed generated in this repository (no third-party material), placed −15 dB under the
  narration with the measured ratio recorded. WER doubles (0.1364 → 0.3182) because no separator model is installed to
  remove it.
- **Resource exhaustion** (16.25): `RLIMIT_AS` 700 MB imposed on a real run. The run raises a reportable
  `MemoryError`, claims no render, and the same corridor completes once the cap is lifted.

A cache-key bug found on the way: the fixture's clip cache was not keyed by rate, so rebuilding at a new speed silently
reused the old speed's audio and labelled it with the new rate. Fixed, with the rate in the cache path.

### Still outstanding

Long-form authorised fixtures, recognisers for hi/hi-Latn/ja/es, a network host for the pinned OPUS-MT checkpoints,
memory work in the mix stage, and the human review that has never been performed.

## [v0.15.0-rc.1] — 2026-12-26 — release candidate (the dub becomes something you would ship)

Phase 14 made the pipeline work end to end. Phase 15 asked what it would take for the output to be *professional*,
and answered by measuring: two cases that failed in Phase 11 had to pass or explain themselves, and eight defects
found by the audit had to be closed. `docs/PHASE_15_REPORT.md` is the long form; `docs/phase15/AUDIT.md` is what it
started from.

### Fixed — the defects that mattered

- **Speaker labels survived the pipeline again.** The diarizer had been right since Phase 11; `adapters.Segment`
  had no `speaker` field, so every label was dropped between the recogniser and the orchestrator, and the
  attribution metric was `BLOCKED` on a millisecond/second unit mismatch. Two voices now stay two voices and the
  claim is scored: attribution 1.00, voice purity 1.00, invented speakers 0.
- **The production synthesiser calls the normaliser.** Before this, `₹1,299`, `3/4`, `API` and e-mail addresses
  went to the voice model as glyphs. Exponents are read before NFKC flattens them, the chemical-formula rule needs
  a digit (it was spelling NASA out as elements), and unit slashes are protected from the new slash rule.
- **The mix stops creating the clicks it measures.** Takes are faded in and out over 5 ms, the deliverable is
  faded at its ends, and `audio/cleanup.py` de-clicks and de-clips with detectors calibrated on this repository's
  own audio. 0 clicks/min and 0 clipped samples on every case.
- **Lines fit their slots without being squeezed.** The voice is paced to the programme from the first rendered
  line's measured characters-per-second, takes lose their synthetic lead-in and tail, and a line that still runs
  long starts inside the preceding pause before anything is cut. `MAX_FIT_RATE` 1.25 → 1.12.

### Added — the tasks that had nothing behind them

- **15.23 watermarking** (`audio/watermark.py`): 32-bit spread-spectrum mark in 2–5 kHz, one bit per 256 ms frame,
  read back by correlation with a coarse-to-fine alignment search — 32/32 bits after AAC 128 kbps, 0 false
  positives. Embedded only when a job asks, at the delivery rate, after every conversion.
- **15.24 becomes a gate**: `verify.synthetic_disclosure` reads the container's own tags back and fails a render
  whose file does not say it contains synthetic speech.
- **Measurements for gates that were `BLOCKED`**: separation SDR against a mixture whose speech stem the engine has
  never seen (6.0–7.6 dB), ducking depth from the applied gain curve (9.0 dB), and the watermark figures above.

### Changed — and disclosed rather than buried

- **WER/CER are scored in spoken form**, so a dub that correctly reads `687` is not charged five errors. Every
  case keeps the written-form score beside it (`educational`: 0.7143 written, 0.2300 spoken).
- **`multi_speaker` is still `FAIL`** on CER 0.3878 and number/name recall. Four front-ends and four segmentation
  policies produce byte-identical hypotheses: the limit is the only recogniser that can run here.
- **Japanese is `UNRESOLVED`**, not passed: the case blocks at recognition for want of a Japanese model, and the
  measurable part (synthesis, RTF 0.908) is reported instead of the gate.

## [v0.14.0-rc.1] — 2026-12-27 — release candidate (cross-language dubbing actually runs)

Phase 13 proved the engines run; its own evidence showed the *pipeline* never translated anything. The acceptance
harness fed the fixture's own script forward as a transcript when ASR was unavailable, labelled it
`scripted_reference`, and reported an end-to-end pass; every case in the matrix was monolingual; and the only
translation engine the build could execute without a vendor key moved Hindi between two scripts. This candidate
adds a real local translation engine, pins its weights, and deletes the shortcut. `docs/PHASE_14_REPORT.md` is the
long form.

### Added — a translation engine that runs on our own hardware

- **OPUS-MT checkpoints executed by CTranslate2** (`mt/providers/local_nmt.py`): six directions (en↔hi, en↔es,
  en↔ja) as int8 bilingual Marian models, SentencePiece tokenisation, no torch at inference time, no network at
  request time. It refuses a pair it has no checkpoint for (`MT_UNSUPPORTED_PAIR`) instead of pivoting through
  English; `hi→es` is not translation and is not offered as one.
- **`requirements.mt.lock.txt`** (ctranslate2 4.9.5, sentencepiece 0.2.3, shared numpy/pyyaml/packaging) installed
  by the image, and **`requirements-mt-convert.txt`** (torch 2.16.0, transformers 4.57.6, huggingface-hub 0.36.2,
  tokenizers 0.22.2) used only by the provisioning script. `test_phase14_locks.py` fails if torch enters the
  serving closure.
- **`mt/fetch_nmt.py`** — convert, pin and verify: `PROVENANCE.json` per direction records the hub id, resolved
  revision, CC-BY-4.0 licence and attribution, and a SHA-256 per file; `--check --require` re-verifies the mounted
  bytes, so a truncated volume fails before a job is claimed.
- **`nmt` capability** in the registry, declared honestly: explicit pair allow-list, `tones={"neutral"}`,
  `supports_glossary=False`, `context_segments=0`, `metered=False` — and `config.UNMETERED_MT_PROVIDERS` learns the
  name, so a local-only worker no longer needs a fake spend cap to boot.

### Added — the evidence path

- **`qa/crosslingual.py` + `docs/phase14/dataset.json`** — the seven-direction matrix (en→hi, hi→en, en→hi-Latn,
  en→es, es→en, en→ja, ja→en) over five recordings this repository rendered itself in Phase 05. Per direction: ASR
  WER/CER against the known script, chrF/TER/BLEU and entity recall against written references, output-language
  identification, glossary verification, speaker attribution, both subtitle tracks, digests of the source media,
  the mastered audio and the MP4.
- **`en→hi-Latn` is translation plus transliteration**, recorded as such (`transliteration.engine =
  script_variant`) rather than presented as a model direction.
- **`.github/workflows/phase14-crosslingual.yml`** — converts and pins the checkpoints, verifies them *inside* the
  production image, runs all seven directions with `--require`, and uploads the MP4s, subtitles and evidence. A
  BLOCKED direction fails the job.

### Added — language handling

- **`mt/codeswitch.py`** — per-token language tagging, name preservation (an unknown Latin token is absorbed into
  the run around it so it is translated in context, and a name-like run is copied verbatim), an exact-offset plan
  and `apply_plan`. Scored against a labelled 15-segment sample: recall 0.67, precision 1.00, with the misses named.
- **`asr/punctuate.py`** — language-correct terminators (danda for Hindi, CJK forms for Japanese), question and
  exclamation detection from closed-class markers, Latin-only capitalisation, and splitting that preserves the
  segment envelope and every word.
- **`audio/speakers.py`** — deterministic pitch-based attribution with 2-means, which refuses to split one voice;
  `production.synthesize` now speaks each speaker with its own voice.

### Fixed

- **`production.translate` returned dataclasses into `segment.get(...)`.** The first real cross-language job would
  have failed after paying a provider. It now emits the same row shape the ASR stage emits, and carries the
  engine's per-segment quality findings and cost report instead of discarding them.
- **`qa/runner.py` no longer invents a transcript.** `_segments_from_spans` and the hand-written translate block
  are deleted; a missing recogniser makes ASR *and* translate BLOCKED, and a case can no longer reach COMPLETE
  without a real transcript and a real translation. `test_phase14_crosslingual.py` fails if either comes back.
- **A single voice for two speakers** — see `audio/speakers.py`.
- **`translation-capabilities.json`** regenerated with the `nmt` provider, so the API validates against what the
  worker can actually do.
- **Five defects found only by running the pipeline with real weights**, all fixed here: the conversion closure
  contradicted `transformers`' own bounds; `torch.load(weights_only=True)` refused a 2019-era Marian pickle and
  transformers reported it as "set `from_tf=True`"; the image did not carry the evaluation inputs and the QA package
  read a Phase 11 fixture at import time; the adapter fed `</s>` back as a target prefix and the decoder never
  stopped; and two pipeline behaviours (a "make this shorter" second pass, and glossary masking) assumed a provider
  that can be *told* things, which a bilingual seq2seq model cannot be. The last one is now a declared capability
  (`instruction_channel`) rather than an assumption.
- **The decoder is bounded by its source** (3n + 8 tokens) and greedy by default: beam search on these checkpoints
  searched for ways to avoid repeating a trigram and settled on lists of synonyms.
- **Recognition fragments are joined into sentences** before translation: a two-word fragment is not something a
  translator can work with, and the model given one keeps writing.
- **A rate-limit test was passing or failing on run order.** It overrode the limit but not the bucket name, so it
  shared a counter with every earlier request to the same path and started exhausted; it now owns its bucket and
  asserts the headers it was named after. This is what the ✗ on one docs-only commit actually was.
- **The acceptance fixture builds its video with PyAV when there is no ffmpeg binary**, so the cross-language tests
  run in CI instead of being skipped, and the Python job installs the pinned translation closure so the provider is
  validated against a real runtime rather than a stub. The job had been red since these tests landed.

### Verified

- Worker suite: 820 passed, 3 skipped. `ruff` clean. Release gate 42/42.
- Seven directions end to end in the production image (run `52185025427`), every one COMPLETE, with the measured
  numbers and their interpretation in `docs/PHASE_14_REPORT.md` §4 and §6. The run reports its own weakest result
  instead of passing it: `hi → en` recognises its own source at WER 1.31 (worse than no transcription at all), so
  its chrF measures the recogniser, not the translator — and an earlier run of the same code failed the
  output-language check outright on that direction.

---

## [v0.13.0-rc.1] — 2026-12-27 — release candidate (the engines actually run)

Phase 12 shipped an image that built and, as its own audit found (`P-11`), contained **no AI engine at all**: no
onnxruntime, no CTranslate2, no voice model, and a synthesis extras file that could not be installed. This
candidate repairs the dependencies and the runtime, and — the point — proves it by running the engines rather than
by watching a build succeed. Every number below was measured; `docs/PHASE_13_REPORT.md` is the long form.

### Fixed — dependencies that could not exist

- **`mojimoji==0.1.8` never existed.** PyPI's newest release is `0.0.13`; the Dockerfile note claiming `0.1.3b1`
  was newest was also wrong. The pin is `0.0.13`, and `test_phase13_locks.py` fails if an imaginary version ever
  returns. The same file asked for `jaconv==0.4.0` where the closure needs `0.5.0`.
- **`misaki[en]` removed.** It resolves to spaCy → `thumt`/torch → CUDA: a 106-package, ~2.5 GB closure for a
  phonemisation path that imports none of it. English uses espeak-ng, Japanese uses `misaki.ja`.
- **Three production locks, installed together and checked with `pip check`:** `requirements.asr.lock.txt`
  (24 pins: faster-whisper 1.2.1, CTranslate2 4.9.5, tokenizers 0.23.3, huggingface_hub 2.8.0, hf-xet 1.8.2,
  av 18.1.1, numpy 2.4.6 …), `requirements.tts.lock.txt` (21 pins: kokoro-onnx 0.7.0, onnxruntime 1.32.0,
  misaki 0.9.4, fugashi 1.5.2, unidic-lite 1.0.8, pyopenjtalk-plus 0.4.1.post11, SudachiPy 0.7.0,
  sudachidict-core 20261015, jaconv 0.5.0, mojimoji 0.0.13, espeakng-loader 0.2.4, phonemizer 3.6.0 …) and
  `requirements.cuda.lock.txt` (cuBLAS 12.9.3.13, cuDNN 9.29.0.40) for the optional GPU target.

### Fixed — two languages that were wrong, found by asking the engine to speak

- **French synthesis raised.** The provider fell through to `language.lower()`, and espeak rejects bare `fr`; it
  wants `fr-fr`. An explicit `ESPEAK_TAGS` table now maps every advertised language (and Portuguese to its
  Brazilian voices, which is what it is delivered in).
- **Hindi and Italian clipped.** Peaks of 1.0557 and 1.0434 were truncated by the 16-bit writer; the provider now
  limits to 0.99 and reports the gain (`peak`, `peak_out`, `peak_limited_db`) instead of distorting silently.

### Fixed — provenance that could not be reproduced

- **The documented way to rebuild the voice bank never worked.** `fetch_models`' `VOICES_SCRIPT` called `np.load`
  on headerless float32 `.bin` tensors, which raises. `--download` now rebuilds Kokoro from the pinned npm
  artefacts and verifies the result: `kokoro-v1.0-q8.onnx` 92,361,116 B `fbae9257…8a1478`,
  `voices-v1.0.npz` 28,213,318 B `4160ebbf…70d5` — reproducible, Apache-2.0.
- **Model digests are cached with a TTL, not a stat key.** A same-length rewrite preserved `st_mtime_ns` here, so
  the tamper test saw a modified checkpoint verify "ok"; `models verify` always re-hashes.

### Fixed — defects the container job found by running inside the image

- **The image baked a Whisper checkpoint that the engine could not find.** The `cpu` stage set
  `WHISPER_MODEL_DIR`, a name no Python module reads, instead of `FASTER_WHISPER_MODEL_PATH`; the capability matrix
  inside the image therefore reported `can_transcribe: False` while carrying a 145 MB checkpoint. The wiring is now
  `ENV` in both the `cpu` and `gpu` stages, so a `docker run --entrypoint python …` probe sees what the server sees,
  and the entrypoint *repairs* rather than creates it (an existing path wins, a stale default pointing at an absent
  file is unset). Four tests, including one that executes the shell script.
- **`/ready` claimed "99 languages" for an engine that defines 100.** The count is now computed from
  `faster_whisper.tokenizer._LANGUAGE_CODES` instead of being a literal, and a test forbids the constant returning.
- **Model verification addressed a directory as if it were a file, and looked for a checkpoint called `base`.**
  `FASTER_WHISPER_MODEL_PATH` names a directory and `FASTER_WHISPER_MODEL` holds a size label, but both were
  resolved as file paths — and a `MODEL_DIR` guess could shadow the real file. Directories now expand to the files
  the entry declares, the ASR entries declare only the path variable (with `env_kind: directory`), and an existing
  file always beats a guess. Three tests.
- **A local voice engine was treated as metered.** `TTS_PROVIDER=kokoro` with `MONTHLY_SPEND_CAP_USD=0` was
  rejected by rule R7, so a local-only worker could not boot without a fake budget; `UNMETERED_TTS_PROVIDERS`
  ({kokoro, piper, espeak-ng}) now mirrors the ASR rule. An unrecognised voice engine stays metered.
- **A rejected configuration was reported as "ASR_PROVIDER is not set".** The capability matrix now carries a
  `configuration` block naming the actual `ConfigError`, and the ASR report says the configuration was rejected.
- **The render duration gate measured subtitle padding, and the evidence fixture was shorter than its plan.**
  The gate compares the *video stream* duration (container duration is kept for A/V consistency), and
  `synthetic_video_command(…, pad_to_seconds=…)` pads the fixture instead of cutting it with `-shortest`.
- **The voice bank's pinned digest was not reproducible** (see below).

### Added

- `worker/dubverse_worker/model_manifest.json` + `models.py` — source, revision, size, SHA-256, licence and
  languages per model; `verify`, `--emit-pins`, `--apply-pins`, `fetch_asr`.
- `worker/dubverse_worker/capabilities.py` — the probed capability matrix (ASR/MT/TTS/render/accelerator) used by
  the new `/ready` checks and by a CLI that can demand a capability with `--require`.
- `worker/dubverse_worker/warmup.py` — bounded, idempotent engine warm-up at boot (Kokoro session load measured at
  1.35–1.46 s; without it, the first customer job pays it).
- `worker/dubverse_worker/evidence.py` — the evidence command: synthesis in eight languages, recognition scoring,
  and a real render through the production FFmpeg wrapper, with eleven gates.
- `worker/Dockerfile` rewritten as `runtime` → `models` → `cpu`/`gpu`, installing ffmpeg **and ffprobe**, espeak-ng
  and libgomp1, with `FETCH_MODELS`, `WHISPER_MODEL`, `WHISPER_REVISION`, `INSTALL_ASR`/`INSTALL_TTS` build args and
  non-root uid 10001. `worker/docker-entrypoint.sh` exports only what exists.
- `.github/workflows/phase13-inference.yml` — four jobs: closures in a clean interpreter (imports, manifest verify,
  pin round-trip), CPU image build + evidence **inside the container**, GPU image build with the honest
  "unverified" verdict, and artefact/step-summary capture.
- Six test modules (195 tests): `test_phase13_locks`, `test_phase13_capabilities`, `test_phase13_warmup`,
  `test_phase13_languages`, `test_phase13_no_mocks`.

### Changed

- `/ready` gained `models` (size/SHA-256 against the manifest; blocking only on corruption) and `accelerator`
  (device, providers, and whether GPU inference has ever been verified). Both are documented in
  `docs/DOCKER_DEPLOYMENT.md`.
- `docs/DEPENDENCY_LICENSES.md` now inventories all four Python locks and renders the models and system binaries
  with their licences, and lists the reviewed copyleft exceptions (`espeakng-loader`, `phonemizer`).
- `scripts/validate-containers.mjs` understands the multi-stage targets; `docker-compose.yml` builds `cpu` for
  `worker-cpu` and `gpu` for `worker-gpu`, with `GPU_INFERENCE_VERIFIED` defaulting to `0`.

### Verified inside the production image

`phase13-inference.yml` run
[52137836943](https://github.com/ay23-byte/dubbing-ai/actions/runs/52137836943) is green: the three closures install
together, the CPU image builds with digest-verified weights, and inside that image synthesis runs in eight languages,
recognition runs with language auto-detection and the production renderer produces a file that passes all seven of
its gates. Twelve gates, none failed. Synthesis RTF 0.324–0.402 and delivered peaks identical to the local run to
four decimals; warm-up 571.7 ms (TTS) and 296.9 ms (ASR); read-back WER 0.0588 (en), 0.0625 (ja), 0.0833 (es),
0.2500 (fr) and **1.0000 (hi)** — Hindi read-back fails, and the report says so instead of quoting the average.

### Measured (this host: 2 vCPU, no GPU)

Synthesis RTF 0.823 – 1.007 in eight languages (threshold 1.6); delivered peaks 0.5034 – 0.8837; render of a 7 s
640×360 clip in 0.32 s passing all seven renderer gates, output `498,317 B` `73e8d3c9…`; RSS 8.2 → 259.7 MB at
model load, 351.7 MB peak; worker suite **718 passed, 4 skipped**; web/API **422 tests**; containers 40 checks;
deploy 126 checks.

### Unverified

GPU inference (image builds, never run — `gpu_inference: "unverified"` everywhere it is reported), Whisper file
digests (resolved by the evidence job; the manifest says `unpinned` until they are applied), and recognition of
real-world audio (Phase 11's measured scope stands: only en-US at release quality).

---

## [v0.12.0-rc.3] — 2026-12-27 — release candidate (the image actually builds)

The `rc.2` tag triggered the deploy workflow for the first time. It ran the release gate, then failed building
the worker image — which is exactly what a build job is for. Two defects, both fixed here, plus a safety guard
the failure exposed.

### Fixed — the worker image could not build

- **`worker/requirements.runtime.lock.txt`** (new): 24 runtime pins, frozen from a clean Python 3.11 virtualenv
  containing only `requirements.txt`. The image was installing the *development* lock, which drags pytest, ruff,
  httpx, pgserver and iniconfig into a container that runs customer media.
- **`worker/Dockerfile`** now uses `python:3.11-slim` — the interpreter the lock was frozen from. On 3.12,
  `pocketsphinx==5.1.1` has no wheel, so pip falls back to a source build that needs a compiler a slim image does
  not have. That is the exact failure CI reported (`pip install -r requirements.lock.txt` → exit 1).
- **`opentelemetry-api==1.46.2`** added to the development lock: it is a transitive dependency of
  `fastapi==0.168.5` that the old freeze predates. The two locks now agree on every shared pin.
- **`worker/tests/test_container_lock.py`** (6 tests): exact pins, no development tools in the image lock,
  agreement between the two locks, every declared runtime dependency pinned, the Dockerfile installs the runtime
  lock on a base image that has wheels for it, synthesis extras are absent *and* the Dockerfile says why.

### Fixed — a tag push could have migrated a production database

- `.github/workflows/deploy.yml` ran `gate → build → migrate → deploy → smoke` on `push: tags`. With environment
  secrets configured, tagging a release would have migrated and deployed production with nobody deciding to.
  `migrate`, `deploy` and `smoke` now carry `if: github.event_name == 'workflow_dispatch'`: **a tag builds, a
  person deploys.** Asserted by a test, not a comment.

### Known, and stated as known

- `worker/requirements-tts.txt` is **not installable as written** (`mojimoji==0.1.8` does not exist on PyPI; the
  newest published version is 0.1.3b1). The synthesis extras are therefore not baked into the worker image, and a
  local-speech deployment needs either a corrected, lock-verified extras set or a hosted TTS provider. Recorded
  as `P-11` in `docs/PHASE_12_RELEASE_REPORT.md`.
- ~~The worker image has not yet completed a build.~~ Fixed and proven: run `52117642923` built and pushed
  API, worker and web images.

### Verified

| Check | Result |
| --- | --- |
| `npm run verify` | PASS |
| Vitest | 420 passed in 35 files |
| Worker pytest | **511 passed, 1 skipped** (505 + 6 container-lock tests) |
| `worker/Dockerfile` build | **PASS** — run [52117642923](https://github.com/ay23-byte/dubbing-ai/actions/runs/52117642923) built and pushed all three images; `migrate`/`deploy`/`smoke` skipped by design |
| `node scripts/release-gate.mjs` | 42/42 gates, READY for `0.12.0-rc.3` |

## [v0.12.0-rc.2] — 2026-12-27 — release candidate (follow-up)

Closes the three gaps the Phase 12 audit listed as partial, and one more the new tests found.

### Added — whole-account data export

- **`GET /api/account/export`** returns the caller's whole account as one JSON document
  (`dubverse-account-export/1`): profile, workspaces and roles, projects, media listing, jobs, transcripts,
  translations, subtitles, owned voices and consents, subscriptions, invoices, credit ledger, usage and the
  caller's own audit trail. Scope is workspace membership, derived in SQL from `workspace_members` with the
  caller's id as the only parameter — there is no request field that names another user.
- **Honest manifest.** `manifest.row_counts`, `manifest.limits`, `manifest.truncated` and `manifest.omitted`
  state what was included, what hit a cap, and what was left out and why (co-members' identities, media bytes,
  job payloads, anti-abuse records). `X-Export-Truncated` carries the same fact as a header.
- **Operational behaviour.** `Content-Disposition: attachment`, `Cache-Control: no-store`, three exports per
  hour per user, audited as `account.exported` with row counts; a profile that has requested deletion is refused.
- **Console.** Settings → Account → *Download my data*, with a busy state and an explicit message when the
  document was capped.
- **Tests:** 11 against the real migrations (scope, co-member privacy, manifests, audit, 429, truncation) and 6
  in the browser helper (filename from `Content-Disposition`, truncation, error codes, no download on failure).

### Added — Stripe price ids are configurable, and placeholders cannot be sold live

- **`server/billing/prices.js`** is the single resolution point for price ids: `STRIPE_PRICE_<CODE>` overrides
  the seeded row, a malformed value is a `500 PRICE_CONFIG_INVALID` instead of a silent fallback, and
  `BILLING_MODE=live` refuses to create a checkout for an item still on a `price_sandbox_*` id
  (`503 PRICE_NOT_CONFIGURED`, naming the variable). The webhook reads the same resolved catalogue, so a
  checkout and its `invoice.paid` event cannot disagree.
- **`npm run billing:check`** (offline, part of `npm run verify`) prints every item and its source, and fails
  when a real price id is committed to git, when live mode still has placeholders, or when a `STRIPE_PRICE_*`
  variable matches no code.
- **`GET /api/admin/health`** gained `billing: { mode, live_ready, placeholders, required_variables }`, rendered
  on the console's providers card.
- **Docs:** `docs/PRICING_MODEL.md` §8, `docs/DEPLOYMENT.md` (variables + audit command),
  `deploy/production/.env.production.example` (five variables, with the reason they are not committed).
- **Tests:** 15 unit tests for resolution, refusal and the audit; 2 route-level cases proving a live checkout of
  a placeholder answers 503 and that an override actually changes what is sent to the provider.

### Fixed — the language catalogue disagreed with the engine

- `src/lib/languages.ts` offered Dutch, Turkish and Indonesian, which no engine implements, and was missing
  Hinglish, Bengali, Tamil and Telugu, which are implemented. It now equals the generated capability registry
  (`server/translation-capabilities.json`), and `tests/language-metadata.test.ts` asserts that equality.
- Italian is labelled **voice-only**: the voice library can speak it, the translation registry cannot produce it,
  so it is not a dubbing target (`VOICE_ONLY_LANGUAGE_META`, and the card shows a name instead of a bare `it`).
- The landing page's target-language count is now derived (`TARGET_LANGUAGE_COUNT`, 12) instead of
  `targetLanguages.length || 12`, so the first paint cannot state a number the catalogue does not support.
- `docs/SUPPORTED_LANGUAGES.md` states the two matrices explicitly (13 translation languages, 9 voice languages,
  12 dubbing targets) and marks Italian as voice-only.

### Fixed — the flaky studio deletion spec

- `tests/e2e/studio.spec.ts:17` clicked an in-page confirm button "if visible". Deletion is confirmed by
  `window.confirm`, so on a slower runner the locator resolved to a button that had already gone and the click
  waited out the 60 s timeout (CI runs `52108047007`, `52115588797`). It now accepts the native dialog and waits
  for the row to disappear. Fixed rather than re-run.

### Changed

- `npm run verify` now also runs `npm run billing:check`.
- Route surface: 51 modules (was 50).

### Verified

| Check | Result |
| --- | --- |
| `npm run verify` (typecheck, lint gate, tests, licences, deploy plan, billing audit, build) | PASS |
| Vitest | **420 passed in 35 files** (was 380 in 32) |
| Worker pytest | 505 passed, 1 skipped |
| `node scripts/validate-deploy.mjs` | 126 checks, 0 problems |
| `node scripts/serve-api.mjs --check` | 51 route modules |
| `node scripts/release-gate.mjs` | 42/42 gates, READY for `0.12.0-rc.2` |
| CI run [52115881506](https://github.com/ay23-byte/dubbing-ai/actions/runs/52115881506) on `f2a124a` | 4/4 jobs success, including the browser suite with the fixed spec |

## [v0.12.0-rc.1] — 2026-12-26 — release candidate

Production deployment preparation, observability and the final release-readiness audit.

### Added — deployment

- **Production topology** in `deploy/production/docker-compose.production.yml`: API, CPU worker, optional GPU
  worker (`--profile gpu`), one-shot migrations, static web image, optional Prometheus/Alertmanager
  (`--profile observability`), no container-local database.
- **Kubernetes manifests** in `deploy/k8s/`: namespace with restricted pod security, config and secret shape,
  migration Job, API Deployment with liveness on `/api/health` and readiness on `/api/ready`, CPU and GPU
  worker Deployments, HPAs, PodDisruptionBudgets, Ingress with forced HTTPS and HSTS, NetworkPolicies that keep
  the workers unreachable from anything but Prometheus.
- **Production API image** (`Dockerfile.api.prod`): production dependencies only, non-root, healthcheck, and a
  new production entrypoint `scripts/serve-api.mjs` with request timeouts, graceful shutdown and a startup
  route self-test (`--check` loads all 50 route modules at that tag).
- **TLS edge** (`deploy/nginx-tls.conf`): HTTP→HTTPS 308, TLS 1.2+, HSTS, CSP and the rest of the security
  headers, same-origin `/api` proxying, 2 GB body cap, rate limiting.
- **Deployment workflow** (`.github/workflows/deploy.yml`): `gate → build → migrate → deploy → smoke`, per
  environment secrets, serialised deploys, an explicit rollback path, and fail-closed credential checks.
- **Deployment validation** (`scripts/validate-deploy.mjs`): 126 structural assertions over the compose file,
  manifests, alert rules, scrape config, TLS config, Dockerfile and workflow. Wired into `npm run verify`.
- **Smoke test** (`scripts/smoke-deploy.mjs`): asserts liveness, readiness, **and** that a worker is alive when
  jobs are waiting — the failure a green API hides.
- **Backups and restore** (`scripts/db-backup.mjs`, `scripts/db-restore.mjs`, `scripts/db-backup-lib.mjs`):
  logical JSON dump with a sha256 manifest, restore in one transaction, checksum refusal, and a verified drill.

### Added — observability

- **`GET /metrics` on the worker**: Prometheus text with queue depth by status, oldest queued age, failures in
  24 h, open dead letters, job duration, worker liveness vs stale heartbeats, per-capability readiness, spend,
  storage and process footprint. A scrape that cannot read the database returns `503` — never a reassuring zero.
- **`GET /api/admin/health` and `/api/admin/usage`**: the same facts as JSON for the console, platform-admins
  only, read-only by construction.
- **Admin health dashboard** (`/admin/health`): verdict (`operational` / `degraded` / `not processing` /
  `unknown`), queue, failures, workers, spend, storage, provider configuration and the alert catalogue.
- **Alert rules** (`deploy/alerts/dubverse.rules.yml`): 9 rules with non-zero `for:` windows, severities and
  runbook links, threshold-matched to the dashboard.
- **Operations runbook** (`docs/OPERATIONS.md`): every alert, what it means, and what to do — including the
  restore procedure.

### Added — documentation

README rewritten; `docs/INSTALLATION.md`, `DEVELOPMENT_LINUX.md`, `DEVELOPMENT_WINDOWS.md`,
`DOCKER_DEPLOYMENT.md`, `SUPABASE_SETUP.md`, `PROVIDERS.md`, `API.md`, `USER_GUIDE.md`, `TROUBLESHOOTING.md`,
`OPERATIONS.md`, `DATA_RETENTION.md`, `PRIVACY_POLICY.md` (draft), `TERMS_OF_SERVICE.md` (draft),
`VOICE_CONSENT_AND_AUP.md`, `SUPPORT_AND_FEEDBACK.md`, `SUPPORTED_LANGUAGES.md`, `PRICING_MODEL.md`,
`BUYER_DOCUMENTATION.md`, and a rewritten `DEPLOYMENT.md`.

### Changed

- **Rendered files now carry a synthetic-media disclosure** in container metadata (`comment` and
  `description`), written from the voice engine's own consent text rather than a hard-coded string.
- **Marketing copy corrected** on the landing page, footer and voice page: "12 languages" now states that
  English is the verified language; the claim that the picker "never promises more than the engine can
  deliver" was false and is gone; "generated audio is watermarked" was true only for the Chatterbox provider
  and is now described as a metadata tag; a limitations section lists the measured weaknesses with numbers.
- `Dockerfile.api` is now explicitly a development image; production uses `Dockerfile.api.prod`.
- `scripts/dev-api.mjs` is a thin wrapper over a shared transport (`server/http-adapter.js`), so development
  and production run the same routing code.

### Fixed (found during Phase 12)

- `serve-api.mjs` refused to start outside `NODE_ENV=production` but the check ran *after* the socket opened;
  moved before `listen()`.
- The GPU worker had no liveness probe, so a wedged GPU process looked healthy to the kubelet.
- The compose observability profile mounted Prometheus rules from a path that did not exist.
- The restore drill failed on `profiles` because inserting `auth.users` fires the profile trigger; the restore
  now reconciles the trigger's row instead of colliding with it.

### Verification for this candidate

| Item | Result |
|---|---|
| `npm run verify` (typecheck, lint gate, 380 Vitest cases in 32 files, licences, deploy plan, build) | PASS |
| Worker suite (`env -u ASR_PROVIDER -u TTS_PROVIDER pytest`) | 505 passed, 1 skipped |
| Deployment plan (`node scripts/validate-deploy.mjs`) | 126 checks, 0 problems |
| Backup/restore drill (`tests/backup-restore.test.ts`) | 5 cases PASS |
| Real dubbing acceptance (Phase 11, `b59e360`) | en-US PASS (WER 0.315, TTS CER 0.019, RTF 1.06–1.32); noisy PASS; multi-speaker FAIL; educational FAIL; ja FAIL (RTF 1.85–1.89) |
| Container image builds | **NOT VERIFIED** — no Docker daemon in this environment |
| Live deployment | **NOT DEPLOYED** — no cloud account, domain or cluster attached |

---

## [v0.11.0] — 2026-12-24 — QA and acceptance

- 30 case-executions of the acceptance harness across 14 distinct configuration cells; thresholds
  pre-registered in `docs/phase11/thresholds.json`.
- Three consecutive full-pipeline runs on identical fixtures produced identical verdicts and identical metric
  digests; 120 s and 300 s extended runs added RTF 0.864–1.396 and a 1 744 MB peak.
- 17 defects found and fixed (`QA-001`…`QA-017`), each with a regression test; the delivered file's loudness
  was wrong (−17.0 LUFS) until QA-011.
- Security: 4 dependency advisories closed, 1 response-contract hole fixed.
- Report: `docs/PHASE_11_QA_REPORT.md`. Evidence: `docs/phase11/`.

## [v0.10.0] — 2026-12-23 — billing, commerce and sandbox

- Stripe-shaped sandbox provider, checkout sessions, subscriptions, credit ledger, invoices, webhooks with
  HMAC verification and replay protection, billing reports and reconciliation.
- Entitlements enforced before any row is written; concurrent jobs cannot overspend credits.

## [v0.09.0] — 2026-12-22 — render, exports and subtitles

- FFmpeg muxing with stream-copy video, loudness mastering to −14 LUFS, true-peak limiting, SRT/WebVTT,
  soft and burned captions, seven render gates.

## [v0.08.0] — 2026-12-21 — durable pipeline

- Jobs as rows, stages as checkpoints, leases with heartbeats, exponential backoff, pause/cancel/redrive,
  dead letters, worker pools (`cpu`/`gpu`), reaper.

## [v0.07.0] — 2026-12-20 — translation engine

- Local NLLB translation across 13 languages, glossaries, tone, entity preservation, chrF/TER evaluation.

## [v0.06.0] — 2026-12-19 — voice engine

- Kokoro/Piper/eSpeak synthesis, per-language voice catalogue, pronunciation, TTS cache, consent model.

## [v0.05.0] — 2026-12-18 — speech and media

- PocketSphinx and faster-whisper adapters, WER/CER metrics, media ingest with magic-byte sniffing.

## [v0.04.0] — 2026-12-17 — uploads and transcripts

- Signed uploads, transcript editing with attribution, subtitle generation.

## [v0.03.0] — 2026-12-16 — durable schema

- Migrations 0001–0013 with checksums, RLS on every tenant table, tenancy functions.

## [v0.02.0] — 2026-12-15 — tenancy and API kernel

- Route kernel, contracts validated before sending, JWT verification, workspaces, members, invites, audit log.

## [v0.01.0] — 2026-12-14 — foundation

- Vite SPA, Node API, worker skeleton, health/readiness, configuration that fails closed.
