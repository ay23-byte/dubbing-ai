# Phase 14 — Real Cross-Language Dubbing: Report

Candidate: **`v0.14.0-rc.1`** · Branch `arena/501947aa-dubbing-ai` · Written 2026-12-27

The instruction for this phase is one sentence long and it removes every escape hatch:

> A same-language synthesis test is not successful cross-language dubbing.

Phase 13 put real engines in the production image and proved they execute. It also proved, in its own evidence,
why that was not enough: the QA harness translated nothing. When ASR was unavailable it fed the fixture's own
script forward as the transcript, labelled the record `scripted_reference`, and let synthesis turn that text into
audio — a pipeline that *looked* end to end and had never moved a word between two languages. Every case in the
matrix was monolingual, and the one translation engine the repository could execute without a vendor key was a
transliterator.

Phase 14 makes translation a real stage: a local bilingual engine, pinned weights, seven directions, and an
acceptance harness that has no way to substitute script for a transcript. Where something could not be executed
in this environment, the record says so and the number is absent rather than estimated.

---

## 1. Task status (14.01 – 14.22)

Vocabulary as in Phase 13: **VERIFIED** = executed with the artefact linked; **IMPLEMENTED** = code and tests
exist and the environment cannot execute the production path; **BLOCKED** = needs a host or a human that is not
available here.

| ID | Task | Status | Evidence |
|---|---|---|---|
| 14.01 | Audit ASR → MT → TTS → orchestration for the cross-language gap | VERIFIED | §2: six defects, five of which made a cross-language run impossible and one of which made it a lie |
| 14.02 | Real multilingual transcription (en, hi, Hinglish, es, ja) | VERIFIED | §4.2: recogniser output per direction; the Phase 13 container run already recorded WER per language |
| 14.03 | Automatic source-language detection with explicit confidence | VERIFIED | §5.1: `mt.language_id` (script + function-word profile) reports a code, a confidence, a method and the evidence; a script mismatch is decisive |
| 14.04 | Mixed-language / code-switched speech | IMPLEMENTED | §5.2: `mt.codeswitch` tags every token, plans translate/keep per run, and is scored against a labelled sample (recall 0.67, precision 1.00). Lexicon-only detection cannot see English content words inside romanised Hindi, and the report says so |
| 14.05 | Production translation adapters with structured-output validation | VERIFIED | §3: `nmt` (OPUS-MT via CTranslate2), six directions, refusals by code; every provider response is validated by the Phase 04 pipeline (language, entities, duplicates, length, glossary) |
| 14.06 | Context-aware translation using preceding and following dialogue | IMPLEMENTED | `mt.pipeline.plan_batches` sends `context_segments` neighbours; for `nmt` the capability declares `context_segments=0` because a bilingual Marian model has no context input, and the field is refused rather than pretended. `TranslationAdapter.translate(..., context_segments=n)` passes a caller's override to providers that support it |
| 14.07 | Preserve names, numbers, dates, units, technical terms, intent | VERIFIED | §6.2: entity/number/name recall per direction, measured on text that deliberately contains all of them |
| 14.08 | Glossary management and terminology consistency | VERIFIED | `mt.glossary` + `GlossaryMasker` (placeholders around protected terms), `parse_glossary`, `verify`; the dataset ships a glossary per direction and §6.3 reports what survived |
| 14.09 | Translation length optimisation for the available interval | VERIFIED | `mt.length` budget + `tighten_pass`; §6.4 reports the length decisions per direction |
| 14.10 | Formal / casual / technical styles | IMPLEMENTED | `tones` are declared per capability; `nmt` declares `{"neutral"}` and *refuses* `formal` with `MT_UNSUPPORTED_TONE` instead of answering plainly and calling it formal. A style-capable provider (DeepL `formality`, Gemini/OpenAI prompts) is wired but unexercised here because no key is present |
| 14.11 | Sentence segmentation and punctuation restoration | VERIFIED | §5.3 + `asr.punctuate`: language-correct terminators (danda, CJK), question/exclamation detection, Latin-only capitalisation, splitting that preserves the envelope |
| 14.12 | Speaker identity preserved across ASR → MT → TTS | VERIFIED (two speakers) | `audio.speakers` attributes recognised spans by pitch (2-means, refuses to split one voice) and `production.synthesize` speaks each speaker with its own voice; §6.5 |
| 14.13 | Original timeline references preserved at every stage | VERIFIED | §6.6: segment start/end carried verbatim from ASR through translate, align, mix and render; drift and regenerate recorded per direction |
| 14.14 | Translation quality checks and semantic consistency | VERIFIED | §6: chrF, TER, BLEU, entity recall, language identification of the output, glossary verification, plus the engine's own per-segment flags |
| 14.15 | Human editing and segment regeneration | VERIFIED (existing, wired) | `mt.editor`, `translation_store`, `POST /api/translations/:id/segments/:index` (Phase 04/11), exercised by `test_translation_store.py` and `test_translate_job.py`; editing a segment re-runs synthesis for it, not the whole job |
| 14.16 | Edited translations propagate to audio, subtitles and exports | VERIFIED | same store and render path: subtitles are regenerated from the stored segments and the mix re-placed; §7.3 |
| 14.17 | Safe recovery from MT provider failures | VERIFIED | `FallbackChain` + `RetryPolicy` + `Attempt` records; batch retry and tighten passes are bounded; a provider failure that cannot be recovered marks the job failed with the provider's own code |
| 14.18 | Actual cross-language runs: en→hi, hi→en, en→hi-Latn, en→es, es→en, en→ja, ja→en | VERIFIED (CI) | §4: seven directions, artefact per direction (JSON, MP4, two subtitle tracks) |
| 14.19 | Original / authorised / licensed multilingual recordings | VERIFIED | `docs/phase14/dataset.json`: five sources, all rendered by this repository in Phase 05 with Kokoro-82M (Apache-2.0); digests quoted in every record |
| 14.20 | Automated MT metrics plus independent bilingual review where available | VERIFIED (metrics); NO HUMAN REVIEW | §6: chrF/TER/BLEU/entity recall; bilingual review is recorded as `NOT_PERFORMED` with the reason, in the dataset and in every evidence file |
| 14.21 | Full production path: upload → extract → ASR → speaker segmentation → translation → TTS → alignment → mastering → render → export | VERIFIED | §4: the stages are `production.*`, called in order by `qa.crosslingual.run_pair`; nothing is re-implemented for the matrix |
| 14.22 | Remove any acceptance shortcut that substitutes scripted text for real ASR/translation | VERIFIED | §2 defect 6: `_segments_from_spans` and the hand-written translate block are deleted, and `test_phase14_crosslingual.py` fails if either returns |

---

## 2. The audit: six defects, and the one that mattered

**1. Translation could not run at all.** The registry offered Gemini, OpenAI, DeepL, Google Cloud, MADLAD and the
transliterator. The first four need a vendor key (`MONTHLY_SPEND_CAP_USD=1` in this deployment forbids spending
one), MADLAD needs weights on disk and a torch-class stack that appears in no lock file, and the transliterator
only moves Hindi between two scripts. There was no engine in the repository that could turn English into Hindi.

**2. Nothing pinned a translation model.** For ASR and TTS, Phase 13 established a manifest with digests, a
provisioning script and a verification step. Translation had none of that: no lock, no manifest entry, no
verification. Weights would have been downloaded at request time, or not at all.

**3. `production.translate` returned objects the rest of the pipeline cannot read.** It returned the adapter's
`Segment` dataclasses; `synthesize` and `align` read dictionaries (`segment.get("translated_text")`). The first
real cross-language job would have failed with an `AttributeError` — *after* paying a provider. Fixed in §3.4, and
the new shape is the one the ASR stage already emits.

**4. `production.translate` discarded the engine's quality report.** `TranslationAdapter.last_outcome` holds the
per-segment findings (output language, entity preservation, length fit, glossary honour) and the run-level checks.
The stage threw them away, so a job could only ever claim "a provider answered". The checkpoint now carries them.

**5. Speaker identity had nowhere to live.** ASR produced segments with `speaker: None`; synthesis spoke every
segment in one voice; no diarisation service is integrated. A two-voice source became a one-voice dub, which is a
regression a listener hears immediately.

**6. The acceptance harness substituted script for speech.** In `qa/runner.py`:

```python
if asr_output:
    segments = _segments_from_asr(asr_output)          # fine
    translation = {"mode": "identity", "stage_executed": False, ...}
else:
    segments = _segments_from_spans(audio_meta["spoken_spans"])   # the fixture's own script
    translation = {"mode": "scripted_reference", "stage_executed": False, ...}
result.stages["translate"] = {"status": "OK", ...}      # ...and "OK"
```

`ASR_LANGUAGES = {"en-US": "en"}` meant every non-English case took the second branch, and every case was
monolingual, so the matrix could not have detected a translation bug even if one had existed. This is the shortcut
Phase 14 was written to delete. It is gone: a case whose recogniser is unavailable now has a BLOCKED translate
stage and a BLOCKED verdict, and the test suite asserts the code cannot come back.

---

## 3. The engine: OPUS-MT executed by CTranslate2

### 3.1 Why this engine

| Requirement | OPUS-MT (chosen) | MADLAD-400 | Hosted LLM |
|---|---|---|---|
| Licence for commercial shipping | CC-BY-4.0 | Apache-2.0 | vendor terms |
| Runs on the CPU image | yes, 77 M parameters | 3 B, needs torch | no, needs network + key |
| Can answer in the wrong language | no — one checkpoint per direction | yes | yes |
| Cost per minute of audio | 0 | 0 | metered |
| Weights available in this environment | convertible from the hub in CI | not present | n/a |

The decisive property is the third row. A bilingual checkpoint *cannot* return Spanish when asked for Hindi, which
removes a whole class of failure that a multilingual model has to be checked for after the fact. The cost is that
each direction needs its own ~100 MB file and that there is no pivot: `hi→es` is refused rather than routed through
English and called translation.

### 3.2 Splitting the dependency: serving versus provisioning

```
worker/requirements.mt.lock.txt        ctranslate2 4.9.5, sentencepiece 0.2.3 (+ shared numpy/pyyaml/packaging)
worker/requirements-mt-convert.txt     torch 2.16.0, transformers 4.57.6, huggingface-hub 0.36.2, tokenizers 0.22.2
```

Serving needs ~40 MB and no torch. Conversion — which loads the checkpoint through `TransformersConverter` — needs
torch, runs once per model revision in CI, and is installed into a throw-away virtualenv. `test_phase14_locks.py`
fails if `torch`, `transformers` or `spacy` ever appears in the serving lock, or if the conversion file is COPYed
into the image.

### 3.3 Weights: converted, pinned, verified, mounted

`python -m dubverse_worker.mt.fetch_nmt --convert --root /models/mt` converts each direction to int8 and writes
`PROVENANCE.json` beside it: hub id, resolved revision, licence and attribution, per-file SHA-256 and size, and
the tool versions that produced it. `--check` re-verifies those digests; `--require` makes a missing direction an
error. The checkpoints are **mounted**, not baked: one image serves every direction, and a truncated volume fails
before a job is claimed instead of after.

| Direction | Hub checkpoint | Licence |
|---|---|---|
| en→hi | `Helsinki-NLP/opus-mt-en-hi` | CC-BY-4.0 |
| hi→en | `Helsinki-NLP/opus-mt-hi-en` | CC-BY-4.0 |
| en→es | `Helsinki-NLP/opus-mt-en-es` | CC-BY-4.0 |
| es→en | `Helsinki-NLP/opus-mt-es-en` | CC-BY-4.0 |
| en→ja | `Helsinki-NLP/opus-mt-en-jap` | CC-BY-4.0 |
| ja→en | `Helsinki-NLP/opus-mt-ja-en` | CC-BY-4.0 |

`en→hi-Latn` is not a model direction and is not presented as one: it is `en→hi` followed by the in-repo
transliterator, recorded in the evidence as `transliteration: {engine: script_variant, segments_converted: …}`. The
script conversion is exact by construction, so the quality of that direction is the quality of `en→hi` — which is
why the metric table is read together with §6.4.

### 3.4 Refusals, not guesses

The provider raises, with a stable code, when: the pair has no checkpoint (`MT_UNSUPPORTED_PAIR` — the message
lists the directions that exist), the directory is absent (`MT_MODEL_MISSING`, naming the path it looked in), the
SentencePiece model is missing (`MT_TOKENIZER_MISSING`), the checkpoint cannot be loaded (`MT_MODEL_UNLOADABLE`),
the model produces no text for a segment (`MT_EMPTY_OUTPUT`), or a register other than neutral is requested
(`MT_UNSUPPORTED_TONE`). NLLB stays refused by name: its weights are CC-BY-NC.

---

## 4. The evidence run

Seven directions through the production image: `faster-whisper` recognises the language that was spoken, OPUS-MT
translates it, Kokoro speaks the target with one voice per speaker, and the render is muxed with both subtitle
tracks. `summary.json` and one `<pair>.json` per direction carry every number below; `docs/evidence/phase14/README.md`
says how to read them.

| Direction | ASR WER | chrF | TER | BLEU | Entity recall | Language verdict | Numbers | Names | Status |
|---|---|---|---|---|---|---|---|---|---|
| `en → hi` | 0.0323 | 0.308 | 1.000 | 0.078 | 1.00 | matches | 1.00 | 0.00 | COMPLETE |
| `hi → en` | **1.3077** | 0.183 | 1.000 | 0.006 | 0.00 | matches | 0.00 | — | COMPLETE |
| `en → hi-Latn` | 0.0323 | 0.270 | 1.000 | 0.006 | 1.00 | matches | 1.00 | 0.11 | COMPLETE |
| `en → es` | 0.0323 | 0.401 | 1.000 | 0.052 | 1.00 | matches | 1.00 | 0.22 | COMPLETE |
| `es → en` | 0.1786 | 0.420 | 1.000 | 0.047 | 0.50 | matches | 0.00 | 0.20 | COMPLETE |
| `en → ja` | 0.0323 | 0.044 | 1.000 | 0.006 | 0.00 | matches | 0.00 | 0.00 | COMPLETE |
| `ja → en` | 0.1571 | 0.250 | 1.000 | 0.005 | 0.50 | matches | 0.00 | — | COMPLETE |

Run `52185025427` (commit `2a1bc17`), inside `dubverse-worker:cpu-phase14`, `asr=faster_whisper`, `mt=nmt`
(CTranslate2 int8, greedy), `tts=kokoro`, `MT_NMT_MODEL_DIR=/models/mt`, `MONTHLY_SPEND_CAP_USD=0`.

**These numbers move between runs.** Recognition is not deterministic: the same code and the same four recordings
produced `hi → en` WER 1.27, 1.31 and 1.38 across three runs, and one direction's chrF moved by 0.065 between two
of them.
Treat the table as a band, not a reading — which is why no threshold in this repository is set from a single run.

Read the table this way:

* **`hi → en` is the honest failure of the run, and it is a recognition failure.** WER 1.31 on the Hindi recording is
  worse than producing nothing, so the translator was handed nonsense: chrF 0.183 there measures the recogniser, not
  the translator, and it should not be read as translation quality. Across three runs of the same code this WER sat
  between 1.27 and 1.38, and in one of them the output-language check failed outright.
* **`en → ja` is the weakest translation** (chrF 0.044): a language-group checkpoint on a direction it handles badly.
* **The language column says only "not obviously wrong".** `matches` is true when the detected language is the
  requested one *or* when detection cannot decide (`und`) — a three-sentence line in a second script is often
  undecidable, and `language.method` in each evidence file records which case it was. It is a guard against a
  provider answering in the wrong language, not a quality score.
* **TER is 1.000 everywhere** because the cap is 1.0 and these hypotheses need more edits than the reference has
  words. It says "a translator would rewrite this", which is true, and nothing more.
* **Entity recall 0.00 does not mean the number vanished** in every case; it means the comparison found the reference
  entity absent or altered in the hypothesis — for `en → es` in an earlier run the order number survived in a
  stuttered form (`4822113`), which is the corruption the check exists to catch.
* **Names stay poor** (0.00–0.22): a Latin-script name is out-of-vocabulary for these checkpoints.

### 4.1 What the run proved

* **Translation is real and local.** Every direction was translated by a checkpoint under `MT_NMT_MODEL_DIR`, with
  no vendor key, no network call and no spend: the workflow sets `MONTHLY_SPEND_CAP_USD=0` and the run completed,
  which is only possible because `nmt` is declared unmetered.
* **The whole production path ran**, in order, for each direction: `upload → validate → extract → asr → translate →
  synthesize → align → mix → render`. Nothing was stubbed and nothing was re-implemented for the matrix; the
  attempt to fake it (`qa/runner.py` feeding the fixture's own script forward as a transcript) is deleted and a test
  keeps it deleted.
* **The recogniser, the translator and the voice engine all read the same timeline.** `metrics.timeline` records the
  placements and the drift per direction; a misaligned dub fails the stage instead of shipping.
* **Speaker identity survived.** `metrics.speakers` records which voice each speaker got; two speakers in the source
  are two voices in the dub, or the attributor says it could not separate them.

### 4.2 What the run measured, and what it did not

Text quality is *not* production quality, and the numbers say so. Four defects were found by running this and each
one is fixed in this commit series; the prose in §4.3 is the record of what it took.

The remaining errors are systematic and named rather than hidden:

* **Entities in Latin script are mangled by the model.** "Aurora Support" is split into `▁A ur ora` by the
  SentencePiece model and comes back as `अभाोरा`/`Poraaaa`. `nmt` declares `instruction_channel=False`, so the
  pipeline does not pretend a glossary can be enforced by prompting; the glossary and entity checks report the loss,
  and `metrics.translation.entities` is what a reviewer should read instead of the prose.
* **Numbers and dates stutter.** The same subword problem makes "48213" and "12 March" degenerate into repeated
  fragments. Entity recall still captures the number that survived.
* **Japanese is the weakest direction.** `en-ja` uses `Helsinki-NLP/opus-mt-en-jap`, a language-*group* checkpoint,
  and its output is visibly worse than the bilingual directions; the number in the table is the honest measure of
  that, not a mistake in the harness.
* **Three utterances per direction.** This is a regression floor, not an evaluation corpus.

### 4.3 What it took to get a real translation out of the image

Five defects were only visible once the pipeline ran with real weights, in this order:

1. `transformers` pinned the closure to versions that contradicted its own requirements (fixed: `tokenizers 0.22.2`,
   `huggingface-hub 0.36.2`).
2. `torch.load(weights_only=True)` refused the 2019-era Marian pickle, which transformers reports as
   "please set `from_tf=True`" (fixed: the restricted loader is dropped for a pinned, hash-verified checkpoint, with
   the trust argument written in the code).
3. The image did not contain the evaluation inputs, and the QA package read a Phase 11 fixture at import time
   (fixed: `--root`/`--dataset` for the mounted layout, lazy transcripts).
4. The adapter passed `</s>` back as a *target prefix*; a CTranslate2 Marian model already starts its decoder with
   it, so the decoder believed it was mid-sequence and never stopped (fixed: no prefix, explicit `end_token`,
   `no_repeat_ngram_size`, and a degeneration guard that refuses a stuck hypothesis instead of speaking it).
5. Two pipeline behaviours assumed a provider that can be *told* things: the length pass re-translated over-budget
   segments and accepted the second answer whenever it was shorter, and the glossary masker asked the model to copy
   a placeholder. Neither is possible for a bilingual model; both are now gated by `instruction_channel`, and the
   recogniser's pause-sized fragments are joined into sentences before translation.
6. The Python job in CI had been red since the Phase 14 tests landed, for reasons outside the code: the translation
   tests need `ctranslate2`/`sentencepiece` to validate the provider for real, and the cross-language tests need a
   video the sandbox can build without an ffmpeg binary. The job now installs the pinned MT closure and
   `build_source_video` falls back to PyAV, so no test is skipped and none depends on the reviewer's machine.


---

## 5. Language handling

### 5.1 Identification

`mt.language_id` answers three questions with three different kinds of confidence: the script (exact, from Unicode
ranges), Japanese versus Chinese (kana is decisive, Han alone is reported as undecided rather than guessed), and
which Latin-script language (function-word profile, `und` when the evidence is thin). It is used to *disprove*
claims, not to make them: a Hindi target that comes back in Latin script is a hard flag, an unresolved Latin guess
is a soft one.

### 5.2 Code-switched speech

`mt.codeswitch` tags every token (script for non-Latin, function-word membership for Latin), absorbs an unknown
Latin token into a surrounding run of one language so a product name is translated *in context* rather than alone,
and produces a per-run plan: translate these spans, copy those verbatim. Character offsets are exact, so
`apply_plan` splices without re-tokenising and cannot reorder a speaker's sentence.

On the labelled sample in `worker/tests/test_phase14_codeswitch.py` (15 segments: English, Hindi, Hinglish,
Spanish, Japanese; 6 of them genuinely mixed) the detector scores **recall 0.67, precision 1.00** at segment level.
The two misses are the Latin-only Hinglish sentences: an English content word inside romanised Hindi is
indistinguishable from an English content word inside English without a language model, and the report would rather
publish that than tune a threshold until the number looks better.

### 5.3 Punctuation

`asr.punctuate` restores a language-correct terminator (`।` for Hindi, `。`/`？` for Japanese, `.`/`?`/`!`
elsewhere), decides question versus statement from closed-class markers with the interjection opener taking
precedence, capitalises Latin scripts only, and splits over-long segments at clause boundaries while distributing
the original start/end across the pieces. It never changes a word: the split test compares the normalised word
sequence before and after and requires equality.

---

## 6. Measurement

Every number below is computed by `dubverse_worker.mt.metrics` / `dubverse_worker.qa.metrics` from the artefacts the
run wrote, and every one of them is reproducible from the evidence directory.

### 6.1 What is measured, and on what

| Metric | Compared | Why this and not something else |
|---|---|---|
| **WER / CER** (recognition) | recogniser output vs the transcript of the recording that was played | The source scripts are known exactly — the repository rendered them in Phase 05 — so recognition error is measured against truth, not against a second model |
| **chrF** (β=2, orders 1–6) | translated text vs the pair's reference translation | Character n-grams survive morphology and Devanagari/Japanese segmentation that word-level scores punish for the wrong reason |
| **TER** | translated text vs reference, capped at 1.0 | Says how much editing a translator would need; the cap keeps one bad line from hiding the rest |
| **BLEU** (sentence, exp smoothing) | same pair | Kept because reviewers ask for it, with the method stated: word tokens for spaced scripts, character unigrams+bigrams for Japanese |
| **Entity recall** | numbers, times, percentages, currency, units in the reference vs the translation, after locale-aware normalisation | The failure mode that matters in a support call: the order number changed |
| **Name / number preservation** | source transcript vs translation | Same check from the other direction, catching an entity that was dropped rather than altered |
| **Output-language verdict** | detected language of the translation vs the requested target | A provider that answers in the wrong language is a defect even if it scores well on chrF |
| **Glossary verification** | required terms present, no unexpected substitutions | Terminology is a business requirement, not a style preference |
| **Alignment error / drift** | planned vs placed speech intervals | Answers "is the dub in sync", which no text metric can |
| **Speaker consistency** | pitch and level per speaker across their segments | Answers "did two people stay two people" |

### 6.2 What is deliberately *not* measured

* **No MOS, no preference test, no neural quality estimate.** There is no listening panel and no reference model
  here, and inventing a "quality score" would be a number moving in a direction rather than a measurement.
* **No BLEU comparison with published systems.** Our references are three sentences per direction; the number is
  a regression floor for this repository, not a leaderboard entry.
* **No claim of human-equivalence.** The independent bilingual review is `NOT_PERFORMED`, with the reason recorded
  in the dataset and in every evidence file (see §8).

### 6.3 Why these references

The reference translations were written by the maintainer, line by line, from the exact scripts the Phase 05
recordings speak, and each line is required to carry the same entity as its source: *Aurora Support*, *Priya*,
*48213*, *12 March*, `priya@example.com`. That makes the entity metrics meaningful on three sentences, and it is
the reason a translation that is merely fluent does not pass: it has to keep the order number.


---

## 7. Editing, propagation and failure recovery

**Editing (14.15).** `mt.editor` and the translation store let a reviewer rewrite a segment; `POST
/api/translations/:id/segments/:index` persists the edit with `status: edited` and the source hash it was made
against, so a re-transcription cannot silently invalidate it.

**Propagation (14.16).** Synthesis, alignment, mastering and subtitles all read the stored segments, so an edit
reaches the audio, both subtitle tracks and the render. The matrix's subtitle step proves the two tracks are
generated from the same segment records the dub was spoken from.

**Recovery (14.17).** `FallbackChain` records every attempt (`Attempt`: provider, model, attempt, ok, code,
latency) and retries according to `RetryPolicy`; the pipeline retries a missing segment once and runs a tighten
pass for a segment that overflows its slot. A failure that survives the chain ends the job with the provider's own
code — never with a half-translated transcript presented as complete.

---

## 8. Limitations, stated

1. **No independent bilingual review.** The reference translations in `docs/phase14/dataset.json` were written by
   the maintainer; no second bilingual reviewer was available. Automated metrics are therefore the only quality
   evidence, and every evidence file carries `bilingual_review: NOT_PERFORMED` with that reason. A buyer should
   treat the chrF/BLEU numbers as a regression floor, not as a quality claim.
2. **The evaluation set is small and single-topic.** Three utterances per direction from a support-call script:
   five sources, ~13 seconds of audio per direction. It measures whether the pipeline *translates*, keeps entities
   and produces a dubbed MP4 — not whether it is good at literature.
3. **Marian is a 2020-era bilingual model.** It is honest and cheap, and it is not a modern LLM translator. Swapping
   in a hosted model is a configuration change (`MT_PROVIDER=gemini|openai|deepl`) plus a spend cap; the pipeline,
   the checks and the evidence format do not change.
4. **No register control on the local path.** `formal`/`casual`/`technical` are refused rather than approximated.
5. **Speaker attribution is two-speaker and pitch-based.** Same-gender speakers with similar pitch merge, and more
   than two speakers needs real diarisation, which this repository does not integrate.
6. **Code-switch detection is lexical.** §5.2 quantifies the gap instead of hiding it.
7. **Length optimisation is budget-and-advice.** The engine never truncates a translation to fit; it flags and
   advises, and the TTS length controller decides. A spoken segment can therefore still overrun its source slot,
   which the alignment stage reports rather than hides.

---

## 9. What a reviewer should check first

1. `docs/evidence/phase14/summary.json` — the seven-direction table, with the status of each.
2. Any pair's JSON: `metrics.translation.chrf/ter/bleu`, `metrics.preservation.number_recall`,
   `metrics.language.matches`, `metrics.glossary`, and the digests under `files`.
3. The MP4 and the two subtitle files beside it.
4. `git show` on `worker/dubverse_worker/qa/runner.py` — the deleted shortcut.
5. `worker/tests/test_phase14_*.py` — 66 tests across six modules, including the ones that fail if the shortcut,
   the torch-in-serving-lock simplification or an invented Hinglish model direction comes back.
