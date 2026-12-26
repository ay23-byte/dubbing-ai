"""Speech recognition: provider-independent ASR with measured timings.

Layout:

  * `types.py`      — `AsrWord` / `AsrSegment` / `AsrResult`, the only shapes the pipeline knows;
  * `vad.py`        — voice activity detection on 20 ms frames, with an adaptive noise floor;
  * `chunking.py`   — long audio is cut at silence, transcribed per chunk and reconciled;
  * `segmenter.py`  — words → sentence-sized segments with pause and length limits;
  * `diarization.py`— speaker turns by unsupervised clustering, labels `SPK_n` and nothing more;
  * `providers/`    — pocketsphinx (hermetic), faster-whisper (production), hosted Whisper API;
  * `registry.py`   — provider selection from configuration; fail closed when unconfigured;
  * `metrics.py`    — WER/CER against reference transcripts;
  * `evaluate.py`   — the harness that produces the measured artifacts in `docs/phase03/`.
"""

from .types import AsrError, AsrResult, AsrSegment, AsrWord

__all__ = ["AsrError", "AsrResult", "AsrSegment", "AsrWord"]
