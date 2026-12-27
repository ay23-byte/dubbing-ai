# Phase 11 — human listening and translation review

Automated measurement cannot tell you whether a dub is *listenable*, and a WER number cannot tell you
whether a Hindi sentence means what the English one meant. Both reviews are part of the acceptance
criteria. This documents exactly how they were done, what a reviewer needs, and — for the record — the
fact that **no human reviewer was available in this environment**, so both are recorded as
`BLOCKED`, not `PASSED`.

That distinction is not pedantry. A reviewer who is told "listening review passed" when no one
listened will ship a product that sounds like a robot reading a phone book.

## What is already covered without a human

| Question | Machine check | Where |
| --- | --- | --- |
| Is the dub in the right language, at the right length, at the right level? | duration delta, loudness, true peak, clipping, subtitle cue validity | `acceptance/<run>/<case>.json` |
| Does the recogniser hear the words the dub was asked to say? | TTS lexical CER (`synthesis.lexical_cer`) | same |
| Are the words on screen the words in the audio? | cue count, ordering, reading speed, bilingual pairing | `render` gates |
| Is one speaker one voice? | voice assignment rules + `speaker_consistency` | `tts/voices.py`, case audit |

## Human listening review — protocol (status: BLOCKED, no reviewer)

1. Take the artefacts listed in `docs/phase11/EVIDENCE.md` (video + dubbed master + SRT) for the cases
   `enus-30s`, `enus-30s-multi_speaker`, `enus-30s-noisy`, `enus-30s-educational`.
2. Listen once with headphones at a comfortable level, then once on a phone speaker.
3. Score each item 1–5 (5 best), and write a one-line note for anything ≤ 3:

   | Item | What "5" sounds like |
   | --- | --- |
   | Intelligibility | every word clear at first listen |
   | Naturalness | prosody, stress and pauses fit the language |
   | Voice consistency | the same speaker keeps the same voice and timbre throughout |
   | Sync | no word arrives noticeably before or after the picture |
   | Loudness comfort | consistent with streaming playback, no jump between segments |
   | Noise behaviour | the noisy clip's speech is clearly above the noise bed |

4. A case fails review if any item scores ≤ 2, or if any two items score 3.

## Translation review — protocol (status: BLOCKED, no reviewer, and no MT provider configured)

1. For `hi`, `es` and `ja`, take the source transcript and the target text for each segment from the
   case file (`audit.fixture.audio.reference_transcript` and `stages.translate.output.segments`).
2. Grade each segment: `faithful` / `acceptable-with-edits` / `wrong` / `untranslated`.
3. Check the three things MT systematically gets wrong and a WER score cannot see:
   numbers (`48213`, `12 March`), proper nouns (`Aurora`, `Priya`, `Tuesday`) and negation.
4. A case fails if more than 5% of segments are `wrong` or any number/name is altered.

**Why this is BLOCKED rather than "not needed":** no translation provider is configured in this
environment (`PROVIDER_API_KEY_MT` is unset and no offline MT model is installed). The pipeline
therefore runs with `translate.stage_executed = false` and a source-language transcript; the
non-English cases are recorded `PARTIAL` with ASR/translation metrics `BLOCKED`. A reviewer has nothing
to grade until a provider is configured. The Phase 04 engine was evaluated separately against its own
bilingual references (`docs/phase04/`), and those results are *engine* evidence, not a review of a
dubbed minute of this phase's material.

## What would change these entries

- Any person with the artefacts above can run the listening protocol in ~25 minutes; the scores go in a
  table in this file and the corresponding case moves from `BLOCKED` to `MEASURED`.
- A translation provider (or a reviewer translating the three scripts by hand) unblocks translation
  review; the segments to grade are already in every case file.
