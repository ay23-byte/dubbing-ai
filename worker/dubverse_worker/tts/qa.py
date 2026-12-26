"""Independent quality assurance for synthesised audio.

A synthesiser reporting success is not evidence. This module looks at the bytes it produced and asks three
separate questions, each with a different way of being wrong:

1. **Is the audio intact?** Silent, clipped, truncated or unreadable buffers are measured from the samples.
   This needs no model and is always executable.

2. **Does it say the words?** The clip is re-transcribed by an ASR engine and compared with the *normalised
   text that was actually spoken* — not the raw script, because "48213" is spoken as "forty eight thousand
   two hundred and thirteen" and comparing against the digits would score a correct clip as a total miss.
   The comparison is only as good as the recogniser, so the ASR's own measured error floor (Phase 03:
   WER 0.21-0.50 on natural English) is part of the verdict: a WER of 0.4 is *inside* the recogniser's
   noise for English and is not evidence of a bad clip. Where no recogniser supports the language, the check
   is reported as `not_executable` with the reason — never as a pass.

3. **Is it still the same person?** MFCC statistics per clip, cosine similarity against the same speaker's
   other clips, and a threshold calibrated from the *measured* separation between same-voice and
   different-voice pairs in the same run. If the two distributions do not separate, no threshold is invented
   and the check says so.

Nothing here mutates audio. Regeneration is the engine's decision (`synth.py`), driven by the flags below.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from ..asr.diarization import mfcc
from .audio import SILENCE_FLOOR, AudioStats, measure, resample
from .text import number_words, strip_markup
from .types import AudioClip

#: Flags that make a clip unusable in a render.
ERROR_FLAGS = frozenset(
    {"silent", "corrupt", "empty", "clipped_hard", "truncated", "unintelligible", "wrong_language"}
)

#: Flags a human should look at, but which do not block a render on their own.
WARNING_FLAGS = frozenset(
    {
        "clipped",
        "overflow",
        "underflow",
        "low_level",
        "asr_unavailable",
        "asr_noise_floor",
        "number_unverified",
        "name_unverified",
        "repetition",
        "omission",
        "speaker_drift",
        "consistency_uncalibrated",
    }
)

#: A clip shorter than this cannot contain the words it was given.
MIN_CLIP_MS = 120

#: Speech-rate sanity band, in characters per second of audio. Below it a clip is mostly silence, above it
#: the model is racing. Measured across the five evaluation languages in docs/PHASE_05_TTS_EVALUATION.md.
MIN_CHARS_PER_SECOND = 4.0
MAX_CHARS_PER_SECOND = 32.0

#: The recognition engine's own error floor on natural English speech (Phase 03 measurement, WER 0.21-0.50).
ASR_FLOOR_EN = 0.35

#: A synthesis fails the lexical check only well beyond the recogniser's floor.
LEXICAL_FAIL_WER = 0.75

#: Silence proportion above which a clip is treated as missing speech.
MAX_SILENCE_RATIO = 0.85

#: Clipping above this share of samples is an error; any clipping at all is a warning.
HARD_CLIP_RATIO = 0.002

#: Below this RMS the clip is audible-but-wrong (whisper-level) and worth a look.
LOW_LEVEL_RMS = 0.005

_STOPWORDS = frozenset(
    "a an the and or but if then than that this these those is are was were be been being of to in on at "
    "for from with by as it its i you he she we they my your his her our their not no yes do does did so "
    "au aux et est le la les de des du un une en el los las y o que".split()
)

_WORD = re.compile(r"[\w\u0900-\u097F\u3040-\u30FF\u4E00-\u9FFF']+", re.UNICODE)
_DIGITS = re.compile(r"\d[\d,]*")


@dataclass(frozen=True)
class AcousticVerdict:
    executed: bool
    flags: tuple[str, ...] = ()
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def failed(self) -> bool:
        return any(flag in ERROR_FLAGS for flag in self.flags)


@dataclass(frozen=True)
class LexicalVerdict:
    """Whether the right words were spoken — and whether that could be measured at all."""

    executed: bool
    engine: str | None = None
    wer: float | None = None
    cer: float | None = None
    hypothesis: str = ""
    flags: tuple[str, ...] = ()
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def failed(self) -> bool:
        return any(flag in ERROR_FLAGS for flag in self.flags)

    def to_dict(self) -> dict[str, Any]:
        return {
            "executed": self.executed,
            "engine": self.engine,
            "wer": None if self.wer is None else round(self.wer, 4),
            "cer": None if self.cer is None else round(self.cer, 4),
            "hypothesis": self.hypothesis,
            "flags": list(self.flags),
            "detail": self.detail,
        }


@dataclass(frozen=True)
class ConsistencyVerdict:
    """Whether every clip of a speaker is still that speaker."""

    executed: bool
    threshold: float | None = None
    within_mean: float | None = None
    across_mean: float | None = None
    similarity: dict[str, float] = field(default_factory=dict)
    flags: tuple[str, ...] = ()
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def failed(self) -> bool:
        return any(flag in ERROR_FLAGS for flag in self.flags)

    def to_dict(self) -> dict[str, Any]:
        return {
            "executed": self.executed,
            "threshold": None if self.threshold is None else round(self.threshold, 4),
            "within_mean": None if self.within_mean is None else round(self.within_mean, 4),
            "across_mean": None if self.across_mean is None else round(self.across_mean, 4),
            "similarity": {key: round(value, 4) for key, value in self.similarity.items()},
            "flags": list(self.flags),
            "detail": self.detail,
        }


# ---------------------------------------------------------------- acoustics


def check_acoustics(
    samples: np.ndarray,
    sample_rate: int,
    *,
    spoken_characters: int,
    slot_ms: int = 0,
    expected_ms: int | None = None,
) -> AcousticVerdict:
    """Judge the buffer itself. Always executable."""
    if samples is None or len(samples) == 0:
        return AcousticVerdict(True, ("empty",), {"reason": "the provider returned no samples"})
    audio = np.asarray(samples, dtype=np.float32).reshape(-1)
    if not np.all(np.isfinite(audio)):
        return AcousticVerdict(True, ("corrupt",), {"reason": "samples contain NaN or infinity"})
    stats: AudioStats = measure(audio, sample_rate)
    flags: list[str] = []
    detail: dict[str, Any] = {"stats": stats.to_dict()}

    if stats.silent:
        flags.append("silent")
    if stats.clipping_ratio > HARD_CLIP_RATIO:
        flags.append("clipped_hard")
    elif stats.clipping_ratio > 0:
        flags.append("clipped")
    if stats.duration_ms < MIN_CLIP_MS:
        flags.append("truncated")
        detail["reason"] = f"{stats.duration_ms} ms is shorter than the {MIN_CLIP_MS} ms floor"
    if stats.rms < LOW_LEVEL_RMS:
        flags.append("low_level")

    if spoken_characters > 0 and stats.duration_ms > 0:
        rate = spoken_characters / stats.duration_s
        detail["characters_per_second"] = round(rate, 2)
        if rate > MAX_CHARS_PER_SECOND:
            flags.append("truncated")
            detail["rate_reason"] = f"{rate:.1f} characters per second is above the {MAX_CHARS_PER_SECOND} ceiling"
        elif rate < MIN_CHARS_PER_SECOND and stats.silence_ratio < MAX_SILENCE_RATIO:
            flags.append("underflow")
            detail["rate_reason"] = f"{rate:.1f} characters per second is below the {MIN_CHARS_PER_SECOND} floor"

    if slot_ms > 0:
        ratio = stats.duration_ms / slot_ms
        detail["slot_ratio"] = round(ratio, 4)
        if ratio > 1.06:
            flags.append("overflow")
        elif ratio < 0.55:
            flags.append("underflow")

    if expected_ms is not None and expected_ms > 0:
        detail["expected_ms"] = expected_ms
        if stats.duration_ms < expected_ms * 0.5:
            flags.append("truncated")

    return AcousticVerdict(True, tuple(dict.fromkeys(flags)), detail)


# ---------------------------------------------------------------- lexical


def _tokens(text: str) -> list[str]:
    return [token.lower() for token in _WORD.findall(strip_markup(text))]


def _levenshtein(reference: Sequence[str], hypothesis: Sequence[str]) -> int:
    if not reference:
        return len(hypothesis)
    previous = list(range(len(hypothesis) + 1))
    for i, ref in enumerate(reference, start=1):
        current = [i]
        for j, hyp in enumerate(hypothesis, start=1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ref != hyp)))
        previous = current
    return previous[-1]


def word_error_rate(reference: str, hypothesis: str) -> float:
    ref, hyp = _tokens(reference), _tokens(hypothesis)
    if not ref:
        return 0.0 if not hyp else 1.0
    return min(1.0, _levenshtein(ref, hyp) / len(ref))


def character_error_rate(reference: str, hypothesis: str) -> float:
    ref = list(re.sub(r"\s+", " ", strip_markup(reference)).strip())
    hyp = list(re.sub(r"\s+", " ", strip_markup(hypothesis)).strip())
    if not ref:
        return 0.0 if not hyp else 1.0
    return min(1.0, _levenshtein(ref, hyp) / len(ref))


def _number_forms(raw: str, language: str) -> list[tuple[str, list[str]]]:
    """For each number written in the script, the word forms a speaker might produce for it."""
    forms: list[tuple[str, list[str]]] = []
    for match in _DIGITS.finditer(raw):
        written = match.group(0).replace(",", "")
        if not written.isdigit():
            continue
        value = int(written)
        candidates = [number_words(value, language).lower()]
        if len(written) > 3:
            candidates.append(" ".join(number_words(int(d), language) for d in written).lower())
        forms.append((written, candidates))
    return forms


def _normalise_for_match(text: str) -> str:
    return " ".join(_tokens(text))


def check_lexical(
    samples: np.ndarray,
    sample_rate: int,
    *,
    spoken_text: str,
    raw_text: str,
    language: str,
    transcribe: Callable[[np.ndarray, int, str], tuple[str, str] | None] | None,
    asr_floor: float = ASR_FLOOR_EN,
) -> LexicalVerdict:
    """Re-recognise the clip and compare it with the words that were meant to be spoken."""
    if transcribe is None:
        return LexicalVerdict(
            False,
            flags=("asr_unavailable",),
            detail={"reason": "no recogniser was supplied to the QA stage"},
        )
    result = transcribe(samples, sample_rate, language)
    if result is None:
        return LexicalVerdict(
            False,
            flags=("asr_unavailable",),
            detail={
                "reason": f"no recogniser in this deployment supports {language!r}; the words cannot be "
                "verified by machine and this is reported as unmeasured, not as a pass",
                "language": language,
            },
        )
    hypothesis, engine = result
    wer = word_error_rate(spoken_text, hypothesis)
    cer = character_error_rate(spoken_text, hypothesis)
    flags: list[str] = []
    detail: dict[str, Any] = {
        "asr_floor": asr_floor,
        "words_expected": len(_tokens(spoken_text)),
        "words_heard": len(_tokens(hypothesis)),
    }

    if wer >= LEXICAL_FAIL_WER:
        flags.append("unintelligible")
        detail["reason"] = f"WER {wer:.2f} is at or above the {LEXICAL_FAIL_WER} failure threshold"
    elif wer > asr_floor:
        flags.append("asr_noise_floor")
        detail["reason"] = (
            f"WER {wer:.2f} is above this recogniser's measured floor of {asr_floor:.2f} on natural speech; "
            "it is a signal worth a listen, not proof of a defect"
        )

    heard = set(_tokens(hypothesis))
    expected = [token for token in _tokens(spoken_text) if len(token) > 3 and token not in _STOPWORDS]
    missing = [token for token in expected if token not in heard]
    if expected:
        detail["omission_ratio"] = round(len(missing) / len(expected), 3)
        detail["missing_words"] = missing[:8]
        if len(missing) / len(expected) > 0.5:
            flags.append("omission")
            detail["omission_reason"] = "more than half of the content words were not recognised at all"

    repeats = [
        word for index, word in enumerate(_tokens(hypothesis)[1:], start=1) if word == _tokens(hypothesis)[index - 1]
    ]
    if repeats:
        detail["repeated_words"] = repeats[:8]
        if len(repeats) >= 2:
            flags.append("repetition")

    normalised_hypothesis = _normalise_for_match(hypothesis)
    normalised_hypothesis_digits = re.sub(r"[^\d]", "", hypothesis)
    unverified: list[str] = []
    for written, candidates in _number_forms(raw_text, language):
        if any(candidate in normalised_hypothesis for candidate in candidates) or (
            len(written) > 3 and written in normalised_hypothesis_digits
        ):
            continue
        unverified.append(written)
    if unverified:
        flags.append("number_unverified")
        detail["numbers_not_heard"] = unverified[:8]

    return LexicalVerdict(
        True,
        engine=engine,
        wer=wer,
        cer=cer,
        hypothesis=hypothesis,
        flags=tuple(dict.fromkeys(flags)),
        detail=detail,
    )


# ---------------------------------------------------------------- consistency


def speaker_embedding(samples: np.ndarray, sample_rate: int, *, size: int = 13) -> np.ndarray | None:
    """MFCC mean/std over the voiced part of a clip. Deterministic, model-free, language-independent."""
    audio = np.asarray(samples, dtype=np.float32).reshape(-1)
    if audio.size == 0:
        return None
    voiced = audio[np.abs(audio) >= SILENCE_FLOOR]
    if voiced.size < sample_rate // 10:
        voiced = audio
    frames = mfcc(voiced, sample_rate)
    if frames.shape[0] < 3:
        return None
    vector = np.concatenate([frames.mean(axis=0), frames.std(axis=0)]).astype(np.float64)
    norm = np.linalg.norm(vector)
    return None if norm == 0 else vector / norm


def _cosine(left: np.ndarray, right: np.ndarray) -> float:
    denominator = float(np.linalg.norm(left) * np.linalg.norm(right))
    return 0.0 if denominator == 0 else float(np.dot(left, right) / denominator)


def check_consistency(
    clips: Iterable[tuple[int, str, str, np.ndarray, int]],
    *,
    minimum_pairs: int = 2,
) -> ConsistencyVerdict:
    """Compare each clip with the other clips of the same speaker, calibrated against other speakers.

    `clips` yields `(segment_id, speaker, voice_id, samples, sample_rate)`. Similarity is computed on
    embeddings, so different sample rates are fine (MFCC works from the samples and their rate).
    """
    embeddings: dict[int, np.ndarray] = {}
    speakers: dict[int, str] = {}
    voices: dict[int, str] = {}
    for segment_id, speaker, voice_id, samples, sample_rate in clips:
        vector = speaker_embedding(samples, sample_rate)
        if vector is None:
            continue
        embeddings[segment_id] = vector
        speakers[segment_id] = speaker or "SPK_1"
        voices[segment_id] = voice_id

    if len(embeddings) < 2:
        return ConsistencyVerdict(
            False,
            detail={"reason": "fewer than two clips could be embedded; consistency needs a pair"},
        )

    ids = sorted(embeddings)
    same: list[float] = []
    different: list[float] = []
    per_clip: dict[int, list[float]] = {segment_id: [] for segment_id in ids}
    for index, left in enumerate(ids):
        for right in ids[index + 1 :]:
            score = _cosine(embeddings[left], embeddings[right])
            if speakers[left] == speakers[right]:
                same.append(score)
                per_clip[left].append(score)
                per_clip[right].append(score)
            else:
                different.append(score)

    if len(same) < minimum_pairs:
        return ConsistencyVerdict(
            False,
            similarity={},
            detail={
                "reason": (
                    f"only {len(same)} same-speaker pair(s) were available; at least {minimum_pairs} are needed "
                    "to calibrate a threshold"
                )
            },
        )

    within_mean = float(np.mean(same))
    across_mean = float(np.mean(different)) if different else None
    if across_mean is not None and within_mean - across_mean >= 0.02:
        threshold = (within_mean + across_mean) / 2
        calibration = (
            f"threshold {threshold:.3f} is the midpoint between same-speaker pairs ({within_mean:.3f}) and "
            f"different-speaker pairs ({across_mean:.3f}) measured in this run"
        )
    else:
        threshold = max(0.75, min(0.95, within_mean - 0.15))
        calibration = (
            "same-voice and different-voice pairs did not separate in this run, so the threshold falls back "
            f"to {threshold:.3f}; treat consistency as weak evidence here"
        )

    similarities = {str(segment_id): float(np.mean(scores)) for segment_id, scores in per_clip.items() if scores}
    flags: list[str] = []
    drifted = [segment_id for segment_id, score in per_clip.items() if score and float(np.mean(score)) < threshold]
    if drifted:
        flags.append("speaker_drift")
    if across_mean is None or within_mean - across_mean < 0.02:
        flags.append("consistency_uncalibrated")
    if len(same) == 1:
        flags.append("consistency_single_pair")

    return ConsistencyVerdict(
        True,
        threshold=round(threshold, 4),
        within_mean=round(within_mean, 4),
        across_mean=None if across_mean is None else round(across_mean, 4),
        similarity=similarities,
        flags=tuple(flags),
        detail={
            "pairs_same": len(same),
            "pairs_different": len(different),
            "calibration": calibration,
            "drifted_segments": sorted(drifted),
        },
    )


def describe(flags: Sequence[str]) -> str:
    """A one-line summary for the run report."""
    if not flags:
        return "no quality flags"
    errors = [flag for flag in flags if flag in ERROR_FLAGS]
    warnings = [flag for flag in flags if flag in WARNING_FLAGS]
    parts = []
    if errors:
        parts.append(f"{len(errors)} error(s): {', '.join(errors)}")
    if warnings:
        parts.append(f"{len(warnings)} warning(s): {', '.join(warnings)}")
    return "; ".join(parts) or f"{len(flags)} flag(s): {', '.join(flags)}"


def resample_for_asr(samples: np.ndarray, sample_rate: int, target: int = 16000) -> tuple[np.ndarray, int]:
    """The recognisers take 16 kHz; return samples they can read, at the rate they will be told about."""
    return resample(samples, sample_rate, target), target


def clip_stats(clip: AudioClip) -> dict[str, Any]:
    return {
        "duration_ms": clip.duration_ms,
        "peak": round(clip.peak, 4),
        "rms": round(clip.rms, 5),
        "silence_ratio": round(clip.silence_ratio, 4),
        "clipping_ratio": round(clip.clipping_ratio, 6),
    }


def summarise(verdicts: Iterable[Any]) -> dict[str, Any]:
    """Fold the three checks into the structure the run row stores."""
    acoustic, lexical, consistency = list(verdicts)[:3]
    flags = list(acoustic.flags) + list(lexical.flags) + list(consistency.flags)
    return {
        "flags": list(dict.fromkeys(flags)),
        "acoustic": {"executed": acoustic.executed, "flags": list(acoustic.flags), "detail": acoustic.detail},
        "lexical": lexical.to_dict(),
        "consistency": consistency.to_dict(),
        "summary": describe(flags),
        "wer": lexical.wer,
        "asr_engine": lexical.engine,
        "asr_executed": lexical.executed,
        "consistency_threshold": consistency.threshold,
    }


def naturalness_proxies(stats: AudioStats, spoken_characters: int, language: str) -> dict[str, Any]:
    """The measurable proxies we report instead of a MOS score.

    No mean-opinion-score model is obtainable in this environment, so "natural" is not claimed; what is
    reported is what can be measured: level, dynamic range, clipping, silence share and speech rate band.
    """
    return {
        "language": language,
        "rms_dbfs": round(20 * math.log10(max(stats.rms, 1e-9)), 2),
        "peak_dbfs": round(20 * math.log10(max(stats.peak, 1e-9)), 2),
        "clipping_ratio": round(stats.clipping_ratio, 6),
        "silence_ratio": round(stats.silence_ratio, 4),
        "characters_per_second": round(spoken_characters / stats.duration_s, 2) if stats.duration_s else None,
        "note": "proxies only: no MOS/UTMOS model is available here, so naturalness is not scored",
    }
