"""Speaker diarization: "who spoke when", without claiming *who* the person is.

Two honest paths:

  * **`PyannoteDiarizer`** — `pyannote.audio` (MIT-licensed code) with a model whose weights are gated
    on Hugging Face. This is the production-quality option; it requires an accepted licence and a
    token, so it is loaded only when `DIARIZATION_PROVIDER=pyannote` and the token exists, and it fails
    closed (`DiarizationUnavailable`) rather than degrading silently.
  * **`ClusteredDiarizer`** — the hermetic fallback: MFCC statistics per segment, then k-means over
    them, with the number of speakers chosen by silhouette score. It is unsupervised clustering, not a
    neural speaker-embedding model. It separates speakers on clean, non-overlapping audio and is
    explicitly *not* used to infer identity.

Labels are `SPK_1`, `SPK_2`, … in order of first appearance. No names, no genders, no demographic
inference: the platform has no need for them and inferring them would be a privacy liability.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .types import AsrSegment

#: Analysis parameters (standard 25 ms / 10 ms framing at 16 kHz).
FRAME_LENGTH_SECONDS = 0.025
FRAME_HOP_SECONDS = 0.010
N_MELS = 26
N_CEPS = 13
PRE_EMPHASIS = 0.97
#: Above this many speakers we stop trusting silhouette separation and say so.
MAX_CLUSTERS = 4
#: Segments shorter than this carry too little signal to cluster reliably.
MIN_SEGMENT_SECONDS = 0.12
#: Fewer than this many segments: one speaker, by definition of "not enough evidence".
MIN_SEGMENTS_FOR_CLUSTERING = 3


class DiarizationUnavailable(Exception):
    """A requested diarizer cannot run (missing weights, token or dependency)."""

    code = "DIARIZATION_UNAVAILABLE"


@dataclass(frozen=True)
class DiarizationResult:
    segments: tuple[AsrSegment, ...]
    speakers: int
    method: str
    cluster_scores: tuple[float, ...] = ()

    def as_record(self) -> dict:
        return {
            "speakers": self.speakers,
            "method": self.method,
            "cluster_scores": [round(score, 4) for score in self.cluster_scores],
        }


# ---------------------------------------------------------------- features


def _mel_filterbank(n_mels: int, n_fft: int, sample_rate: int) -> np.ndarray:
    def hz_to_mel(hz: float) -> float:
        return 2595.0 * math.log10(1.0 + hz / 700.0)

    def mel_to_hz(mel: float) -> float:
        return 700.0 * (10 ** (mel / 2595.0) - 1.0)

    low, high = hz_to_mel(0.0), hz_to_mel(sample_rate / 2)
    points = np.linspace(low, high, n_mels + 2)
    bins = np.floor((n_fft + 1) * np.array([mel_to_hz(p) for p in points]) / sample_rate).astype(int)
    filters = np.zeros((n_mels, n_fft // 2 + 1))
    for index in range(1, n_mels + 1):
        left, centre, right = bins[index - 1], bins[index], bins[index + 1]
        for k in range(left, centre):
            if centre > left:
                filters[index - 1, k] = (k - left) / (centre - left)
        for k in range(centre, right):
            if right > centre:
                filters[index - 1, k] = (right - k) / (right - centre)
    return filters


def mfcc(samples: np.ndarray, sample_rate: int) -> np.ndarray:
    """MFCC frames (n_frames by N_CEPS), the same computation librosa would perform."""
    frame_length = int(sample_rate * FRAME_LENGTH_SECONDS)
    hop = int(sample_rate * FRAME_HOP_SECONDS)
    if samples.size < frame_length:
        return np.zeros((0, N_CEPS))

    emphasised = np.append(samples[0], samples[1:] - PRE_EMPHASIS * samples[:-1])
    n_frames = 1 + (emphasised.size - frame_length) // hop
    if n_frames <= 0:
        return np.zeros((0, N_CEPS))

    window = np.hamming(frame_length).astype(np.float32)
    indices = np.arange(frame_length)[None, :] + hop * np.arange(n_frames)[:, None]
    frames = emphasised[indices] * window

    n_fft = 512
    spectrum = np.abs(np.fft.rfft(frames, n=n_fft, axis=1)) ** 2
    mel = _mel_filterbank(N_MELS, n_fft, sample_rate) @ spectrum.T
    log_mel = np.log(np.maximum(mel, 1e-10)).T

    # DCT-II (orthonormal), keeping coefficients 1..N_CEPS (c0 carries loudness, not timbre).
    n = np.arange(N_MELS)
    k = np.arange(1, N_CEPS + 1)[:, None]
    basis = np.cos(np.pi * k * (2 * n[None, :] + 1) / (2 * N_MELS)) * np.sqrt(2.0 / N_MELS)
    return (log_mel @ basis.T).astype(np.float32)


#: Windows used for clustering. Segments can be shorter than a model call, so features are taken over
#: overlapping windows of the speech and voted back onto segments — that gives the clustering far more
#: samples than one vector per segment, which matters on short recordings.
WINDOW_SECONDS = 1.0
WINDOW_HOP_SECONDS = 0.5
#: Windows shorter than this are skipped: too few MFCC frames to describe a voice.
MIN_WINDOW_SECONDS = 0.30


def window_features(
    segments: list[AsrSegment],
    samples: np.ndarray,
    sample_rate: int,
) -> tuple[list[tuple[int, float, float, np.ndarray]], int]:
    """MFCC statistics per overlapping window inside the speech segments.

    Returns (windows, skipped) where each window is (segment index, start, end, feature vector).
    """
    windows: list[tuple[int, float, float, np.ndarray]] = []
    skipped = 0

    for index, segment in enumerate(segments):
        spans: list[tuple[float, float]] = []
        cursor = max(0.0, segment.start)
        end_limit = max(cursor, segment.end)

        while cursor < end_limit - 1e-6:
            window_end = min(cursor + WINDOW_SECONDS, end_limit)
            if window_end - cursor >= MIN_WINDOW_SECONDS:
                spans.append((cursor, window_end))
            if window_end >= end_limit - 1e-6:
                break
            cursor += WINDOW_HOP_SECONDS

        if not spans:
            skipped += 1
            continue

        for start, end in spans:
            first = int(start * sample_rate)
            last = int(end * sample_rate)
            frames = mfcc(samples[first:last], sample_rate)
            if frames.shape[0] < 3:
                skipped += 1
                continue
            features = np.concatenate(
                [frames.mean(axis=0), frames.std(axis=0), np.array([math.log(end - start + 1e-6)])]
            ).astype(np.float64)
            windows.append((index, start, end, features))

    return windows, skipped


# ---------------------------------------------------------------- clustering


def _kmeans(points: np.ndarray, k: int, *, iterations: int = 40, seed: int = 20260101) -> tuple[np.ndarray, float]:
    rng = np.random.default_rng(seed)
    n = points.shape[0]
    # k-means++ initialisation, deterministic for a given seed.
    centres = [points[rng.integers(n)]]
    for _ in range(1, k):
        distances = np.min(
            np.linalg.norm(points[:, None, :] - np.array(centres)[None, :, :], axis=2), axis=1
        )
        probabilities = distances**2
        total = probabilities.sum()
        if total <= 0:
            centres.append(points[rng.integers(n)])
        else:
            centres.append(points[rng.choice(n, p=probabilities / total)])
    centres_array = np.array(centres)

    labels = np.zeros(n, dtype=int)
    for _ in range(iterations):
        distances = np.linalg.norm(points[:, None, :] - centres_array[None, :, :], axis=2)
        new_labels = distances.argmin(axis=1)
        if np.array_equal(new_labels, labels):
            break
        labels = new_labels
        for index in range(k):
            members = points[labels == index]
            if members.size:
                centres_array[index] = members.mean(axis=0)

    inertia = float(np.sum(np.min(np.linalg.norm(points[:, None, :] - centres_array[None, :, :], axis=2), axis=1) ** 2))
    return labels, inertia


def _silhouette(points: np.ndarray, labels: np.ndarray) -> float:
    unique = np.unique(labels)
    if unique.size < 2:
        return -1.0
    distances = np.linalg.norm(points[:, None, :] - points[None, :, :], axis=2)
    scores = []
    for index in range(points.shape[0]):
        own = labels[index]
        same = labels == own
        same[index] = False
        if not same.any():
            continue
        a = distances[index, same].mean()
        b = min(
            distances[index, labels == other].mean()
            for other in unique
            if other != own and (labels == other).any()
        )
        denominator = max(a, b)
        scores.append((b - a) / denominator if denominator > 0 else 0.0)
    return float(np.mean(scores)) if scores else -1.0


def _labels_by_first_appearance(labels: np.ndarray) -> list[str]:
    order: list[int] = []
    for label in labels:
        if label not in order:
            order.append(int(label))
    return [f"SPK_{order.index(label) + 1}" for label in labels]


def diarize_segments(
    segments: list[AsrSegment],
    samples: np.ndarray,
    sample_rate: int,
    *,
    max_speakers: int = MAX_CLUSTERS,
    known_speakers: int | None = None,
) -> DiarizationResult:
    """Assign `SPK_n` labels by unsupervised clustering of windowed MFCC statistics."""
    windows, skipped = window_features(segments, samples, sample_rate)
    if len(windows) < MIN_SEGMENTS_FOR_CLUSTERING + 1:
        return DiarizationResult(
            segments=tuple(segments),
            speakers=1,
            method="passthrough",
            cluster_scores=(),
        )

    matrix = np.array([window[3] for window in windows])
    matrix = (matrix - matrix.mean(axis=0)) / (matrix.std(axis=0) + 1e-9)

    upper = min(max_speakers, len(windows) - 1, len(set(range(len(windows)))))
    candidates = [known_speakers] if known_speakers else list(range(2, upper + 1))
    candidates = [k for k in candidates if k is not None and 2 <= k <= upper]
    if not candidates:
        return DiarizationResult(segments=tuple(segments), speakers=1, method="passthrough")

    best: tuple[float, int, np.ndarray] | None = None
    scores: list[float] = []
    for k in candidates:
        labels, _inertia = _kmeans(matrix, k)
        score = _silhouette(matrix, labels)
        scores.append(score)
        if best is None or score > best[0]:
            best = (score, k, labels)

    assert best is not None
    score, k, window_labels = best

    # Overlapping clusters mean the audio does not separate: one speaker is the honest answer.
    if score < 0.12:
        return DiarizationResult(
            segments=tuple(segments),
            speakers=1,
            method="clustered-rejected",
            cluster_scores=tuple(scores),
        )

    # Vote each segment's windows, then rename clusters by first appearance so labels are stable.
    per_segment: dict[int, list[int]] = {}
    for (segment_index, _start, _end, _features), label in zip(windows, window_labels, strict=True):
        per_segment.setdefault(segment_index, []).append(int(label))

    raw_labels: list[int | None] = []
    for index in range(len(segments)):
        votes = per_segment.get(index)
        if not votes:
            raw_labels.append(None)
            continue
        counts: dict[int, int] = {}
        for label in votes:
            counts[label] = counts.get(label, 0) + 1
        raw_labels.append(max(counts, key=counts.get))

    # Fill gaps with the nearest labelled segment (a 0.1 s fragment belongs to its neighbour's speaker).
    filled = list(raw_labels)
    for index, label in enumerate(filled):
        if label is None:
            for distance in range(1, len(filled) + 1):
                before = index - distance
                after = index + distance
                if before >= 0 and filled[before] is not None:
                    filled[index] = filled[before]
                    break
                if after < len(filled) and filled[after] is not None:
                    filled[index] = filled[after]
                    break

    order: list[int] = []
    for label in filled:
        if label is not None and label not in order:
            order.append(label)

    labelled: list[AsrSegment] = []
    for index, segment in enumerate(segments):
        label = filled[index]
        speaker = f"SPK_{order.index(label) + 1}" if label is not None else None
        labelled.append(
            AsrSegment(
                index=segment.index,
                start=segment.start,
                end=segment.end,
                text=segment.text,
                words=segment.words,
                confidence=segment.confidence,
                speaker=speaker,
            )
        )

    return DiarizationResult(
        segments=tuple(labelled),
        speakers=len(order),
        method="clustered-mfcc",
        cluster_scores=tuple(scores),
    )


# ---------------------------------------------------------------- production path


class PyannoteDiarizer:
    """Production diarizer. Gated on weights + token; refuses rather than guessing."""

    name = "pyannote"

    def __init__(self, *, model: str = "pyannote/speaker-diarization-3.1", token: str | None = None) -> None:
        self.model = model
        self.token = token

    def diarize(self, audio_path: str, segments: list[AsrSegment]) -> DiarizationResult:  # pragma: no cover
        if not self.token:
            raise DiarizationUnavailable(
                "pyannote weights are gated: set HF_TOKEN and DIARIZATION_PROVIDER=pyannote"
            )
        try:
            from pyannote.audio import Pipeline
        except Exception as error:
            raise DiarizationUnavailable(f"pyannote.audio is not installed: {error}") from error

        pipeline = Pipeline.from_pretrained(self.model, use_auth_token=self.token)
        annotation = pipeline(audio_path)

        labelled: list[AsrSegment] = []
        for segment in segments:
            midpoint = (segment.start + segment.end) / 2
            speaker = None
            for turn, _, label in annotation.itertracks(yield_label=True):
                if turn.start <= midpoint <= turn.end:
                    speaker = str(label)
                    break
            labelled.append(
                AsrSegment(
                    index=segment.index,
                    start=segment.start,
                    end=segment.end,
                    text=segment.text,
                    words=segment.words,
                    confidence=segment.confidence,
                    speaker=speaker,
                )
            )
        return DiarizationResult(
            segments=tuple(labelled),
            speakers=len({segment.speaker for segment in labelled if segment.speaker}),
            method=self.name,
        )


# ---------------------------------------------------------------- selection


def classify_diarizer(env: dict | None = None) -> str:
    """Which diarizer to use: `pyannote`, `clustered` or `none`.

    Default is `clustered` — it always works and never needs a token. `pyannote` is opt-in because its
    weights are gated. `none` disables speaker labels rather than guessing them.
    """
    import os

    source = dict(os.environ if env is None else env)
    choice = (source.get("DIARIZATION_PROVIDER") or "clustered").strip().lower()
    if choice in {"none", "off", "disabled"}:
        return "none"
    if choice in {"pyannote"}:
        return "pyannote"
    return "clustered"
