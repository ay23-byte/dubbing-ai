"""Phase 11 QA harness: fixtures, measurements and the acceptance runner.

The harness is deliberately not a reimplementation of the product. It builds an authorised fixture,
then calls the **production stage functions** (`orchestrator.production`) in order, with a context that
records each stage's output exactly as the durable runner would. Every measurement comes from the same
modules the product uses (WER from `asr.metrics`, loudness from `audio.loudness`, placement from
`audio.align`), so a number here cannot be better than the number a real job would produce.

What is *not* real, and is reported as such per case:

* translation to another language — no authorised MT provider is configured in this environment
  (rule R7), so every executed case is monolingual and names its `translation.mode`;
* recognition for Hindi, Hinglish, Japanese and Spanish — the only offline recogniser here is English
  (PocketSphinx en-US), so those cells carry a scripted reference script instead of an ASR transcript
  and their ASR/lexical metrics are `BLOCKED`, never `PASS`.
"""

from __future__ import annotations

__all__ = ["acceptance", "fixtures", "metrics", "runner"]
