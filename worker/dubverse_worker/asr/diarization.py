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


# ---------------------------------------------------------------- pitch

#: Pitch estimation parameters. A voice's fundamental is the single most discriminative cue this
#: repository can compute without a speaker-embedding model, and it is the cue the Phase 11/15 fixtures
#: make separable (a male LibriVox reader at ~90 Hz against a ~200 Hz synthetic voice).
F0_FRAME_SECONDS = 0.040
F0_HOP_SECONDS = 0.020
F0_MIN_HZ = 60.0
F0_MAX_HZ = 320.0
#: Autocorrelation below this is unvoiced (or noise); including those frames drags the median around.
F0_VOICED_THRESHOLD = 0.45
#: A cluster smaller than this share of windows is an octave error, not a second speaker.
MIN_CLUSTER_SHARE = 0.15
#: Two clusters are different speakers when their fundamentals differ by at least this ratio...
MIN_PITCH_RATIO = 1.15
#: ...and their spectral envelopes differ by at least this much (mean MFCC vector distance).
MIN_TIMBRE_DISTANCE = 3.0
#: The MFCC fallback must beat this silhouette before it is allowed to claim a second speaker.
FALLBACK_MIN_SILHOUETTE = 0.20


def fundamental_contour(samples: np.ndarray, sample_rate: int) -> np.ndarray:
    """Per-frame fundamental frequency estimate, voiced frames only (autocorrelation method).

    The *first* strong peak is taken rather than the strongest one: a strong second harmonic is the usual
    cause of octave errors, and reporting a 200 Hz voice as 400 Hz would manufacture a speaker.
    """
    frame = int(sample_rate * F0_FRAME_SECONDS)
    hop = int(sample_rate * F0_HOP_SECONDS)
    low = max(2, int(sample_rate / F0_MAX_HZ))
    high = min(frame - 1, int(sample_rate / F0_MIN_HZ))
    if samples.size < frame or high <= low:
        return np.zeros(0, dtype=np.float64)

    values: list[float] = []
    for start in range(0, samples.size - frame + 1, hop):
        window = samples[start : start + frame].astype(np.float64)
        window = window - window.mean()
        energy = float(np.dot(window, window))
        if energy <= 1e-8:
            continue
        correlation = np.correlate(window, window, mode="full")[frame - 1 :]
        if correlation[0] <= 0:
            continue
        correlation = correlation / correlation[0]
        segment = correlation[low:high]
        if segment.size == 0:
            continue
        # First local maximum above the voicing threshold, not the global maximum.
        chosen = None
        for index in range(1, segment.size - 1):
            peak = segment[index]
            if peak >= F0_VOICED_THRESHOLD and peak >= segment[index - 1] and peak >= segment[index + 1]:
                chosen = index + low
                break
        if chosen is None:
            continue
        # Sub-harmonic check: a voice whose second harmonic is louder than its fundamental peaks at twice the
        # true frequency. If the correlation at two or three times that lag is nearly as strong, the voice is
        # lower than it first appeared and the longer period is the fundamental.
        reference = correlation[chosen]
        for factor in (3, 2):
            candidate = chosen * factor
            if candidate < correlation.size and correlation[candidate] >= 0.85 * reference:
                chosen = candidate
                break
        values.append(sample_rate / chosen)
    return np.array(values, dtype=np.float64)


def pitch_windows(
    segments: list[AsrSegment], samples: np.ndarray, sample_rate: int
) -> list[tuple[int, float, float, float, np.ndarray]]:
    """(segment index, start, end, median F0, mean MFCC) per window that carries a usable voice."""
    rows: list[tuple[int, float, float, float, np.ndarray]] = []
    for index, segment in enumerate(segments):
        cursor = max(0.0, segment.start)
        end_limit = max(cursor, segment.end)
        while cursor < end_limit - 1e-6:
            window_end = min(cursor + WINDOW_SECONDS, end_limit)
            if window_end - cursor >= MIN_WINDOW_SECONDS:
                chunk = samples[int(cursor * sample_rate) : int(window_end * sample_rate)]
                contour = fundamental_contour(chunk, sample_rate)
                frames = mfcc(chunk, sample_rate)
                if contour.size >= 5 and frames.shape[0] >= 5:
                    rows.append((index, cursor, window_end, float(np.median(contour)), frames.mean(axis=0)))
            if window_end >= end_limit - 1e-6:
                break
            cursor += WINDOW_HOP_SECONDS
    return rows


def _kmeans_1d(values: np.ndarray, k: int, *, iterations: int = 60) -> tuple[np.ndarray, np.ndarray]:
    """Deterministic 1-D k-means, initialised at quantiles rather than at random."""
    centres = np.quantile(values, np.linspace(0.2, 0.8, k))
    labels = np.zeros(values.size, dtype=int)
    for _ in range(iterations):
        labels = np.argmin(np.abs(values[:, None] - centres[None, :]), axis=1)
        updated = np.array(
            [values[labels == index].mean() if (labels == index).any() else centres[index] for index in range(k)]
        )
        if np.allclose(updated, centres):
            break
        centres = updated
    return labels, centres


def pitch_split(
    values: np.ndarray, timbres: np.ndarray, *, max_speakers: int = MAX_CLUSTERS
) -> tuple[np.ndarray, dict]:
    """Split windows by fundamental, then prove the groups differ in timbre too.

    The rule is deliberately conservative, because inventing a speaker is worse than missing one: a cluster
    must hold at least 15 % of the windows, the two groups' fundamentals must differ by 15 %, and their
    mean spectral envelopes must be at least 3 MFCC units apart. A single voice with a wide pitch range
    fails the last check, which is what makes this usable on expressive reading (and on the Phase 15
    fixture, where an octave error would otherwise look like a second person).
    """
    labels = np.zeros(values.size, dtype=int)
    record: dict = {"splits": [], "method": "pitch-clustered"}
    if values.size < MIN_SEGMENTS_FOR_CLUSTERING + 1:
        record["method"] = "pitch-insufficient"
        return labels, record

    threshold = MIN_CLUSTER_SHARE * values.size
    pending = [(np.ones(values.size, dtype=bool), 0)]
    next_label = 1
    while pending and next_label < max_speakers:
        mask, label = pending.pop(0)
        subset = values[mask]
        if subset.size < 2 * threshold:
            continue
        candidate_labels, centres = _kmeans_1d(subset, 2)
        sizes = [int(np.sum(candidate_labels == index)) for index in range(2)]
        if min(sizes) < threshold:
            record["splits"].append({"label": label, "rejected": "cluster too small", "sizes": sizes})
            continue
        ratio = float(max(centres) / max(min(centres), 1e-6))
        subset_timbres = timbres[mask]
        envelope = [
            subset_timbres[candidate_labels == index].mean(axis=0) for index in range(2)
        ]
        distance = float(np.linalg.norm(envelope[0] - envelope[1]))
        if ratio < MIN_PITCH_RATIO or distance < MIN_TIMBRE_DISTANCE:
            record["splits"].append(
                {
                    "label": label,
                    "rejected": "not two voices",
                    "pitch_ratio": round(ratio, 3),
                    "timbre": round(distance, 2),
                }
            )
            continue
        indices = np.flatnonzero(mask)
        labels[indices[candidate_labels == 1]] = next_label
        record["splits"].append(
            {
                "label": label,
                "new_label": next_label,
                "centres_hz": [round(float(np.exp(np.log(c))), 1) for c in centres],
                "pitch_ratio": round(ratio, 3),
                "timbre": round(distance, 2),
            }
        )
        pending.append((mask & (candidate_labels == 0), label))
        pending.append((mask & (candidate_labels == 1), next_label))
        next_label += 1
    record["speakers"] = next_label
    return labels, record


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


def _labelled_segments(
    segments: list[AsrSegment],
    window_index: list[int],
    window_labels: np.ndarray,
) -> tuple[list[AsrSegment], int]:
    """Vote each segment's windows into a label, fill the gaps, and rename by first appearance."""
    per_segment: dict[int, list[int]] = {}
    for segment_index, label in zip(window_index, window_labels, strict=True):
        per_segment.setdefault(int(segment_index), []).append(int(label))

    raw: list[int | None] = []
    for index in range(len(segments)):
        votes = per_segment.get(index)
        if not votes:
            raw.append(None)
            continue
        counts: dict[int, int] = {}
        for label in votes:
            counts[label] = counts.get(label, 0) + 1
        raw.append(max(counts, key=counts.get))

    filled = list(raw)
    for index, label in enumerate(filled):
        if label is None:
            for distance in range(1, len(filled) + 1):
                before, after = index - distance, index + distance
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
    return labelled, len(order)


def diarize_segments(
    segments: list[AsrSegment],
    samples: np.ndarray,
    sample_rate: int,
    *,
    max_speakers: int = MAX_CLUSTERS,
    known_speakers: int | None = None,
) -> DiarizationResult:
    """Assign `SPK_n` labels, by fundamental frequency first and MFCC clustering second.

    Phase 15.07 replaced the clustering as the *first* path, because it was the wrong first question: it
    asked "does this feature matrix separate into two clouds?", and on the Phase 15 multi-speaker fixture it
    answered "no" and labelled a two-voice recording `SPK_1`. Pitch is a stronger and more honest cue — it
    is what a human hears as "a different person" — so the pitch path runs first and the clustering remains
    as the fallback for material where pitch cannot be estimated (noise, whispering, strong music).
    """
    if known_speakers is not None and known_speakers < 2:
        return DiarizationResult(segments=tuple(segments), speakers=1, method="passthrough")

    pitch_rows = pitch_windows(segments, samples, sample_rate)
    if len(pitch_rows) >= MIN_SEGMENTS_FOR_CLUSTERING + 1:
        values = np.log(np.array([row[3] for row in pitch_rows], dtype=np.float64))
        timbres = np.array([row[4] for row in pitch_rows], dtype=np.float64)
        labels, record = pitch_split(values, timbres, max_speakers=max_speakers)
        if record.get("speakers", 1) >= 2:
            labelled, count = _labelled_segments(segments, [row[0] for row in pitch_rows], labels)
            if count >= 2:
                record["labelled_speakers"] = count
                return DiarizationResult(
                    segments=tuple(labelled),
                    speakers=count,
                    method="pitch-clustered",
                    cluster_scores=(),
                )
            record["note"] = "windows separated but every segment voted the same label"
    else:
        record = {"method": "pitch-insufficient", "splitters": 0}

    # ---- fallback: the Phase 11 MFCC silhouette clustering -----------------
    windows, _skipped = window_features(segments, samples, sample_rate)
    if len(windows) < MIN_SEGMENTS_FOR_CLUSTERING + 1:
        return DiarizationResult(segments=tuple(segments), speakers=1, method="passthrough")

    matrix = np.array([window[3] for window in windows])
    matrix = (matrix - matrix.mean(axis=0)) / (matrix.std(axis=0) + 1e-9)

    upper = min(max_speakers, len(windows) - 1)
    candidates = [known_speakers] if known_speakers else list(range(2, upper + 1))
    candidates = [k for k in candidates if k is not None and 2 <= k <= upper]
    if not candidates:
        return DiarizationResult(segments=tuple(segments), speakers=1, method="passthrough")

    best: tuple[float, int, np.ndarray] | None = None
    scores: list[float] = []
    for k in candidates:
        candidate_labels, _inertia = _kmeans(matrix, k)
        score = _silhouette(matrix, candidate_labels)
        scores.append(score)
        smallest = int(min(np.bincount(candidate_labels, minlength=k)))
        if smallest < MIN_CLUSTER_SHARE * len(windows):
            # A cloud of two dozen windows and one straggler is a framing artefact, not a person.
            continue
        if best is None or score > best[0]:
            best = (score, k, candidate_labels)

    if best is None:
        return DiarizationResult(
            segments=tuple(segments), speakers=1, method="clustered-rejected", cluster_scores=tuple(scores)
        )
    score, _k, window_labels = best
    # The fallback has to be *more* convincing than the pitch path, not less: it cannot see a voice, only a
    # cloud. Phase 15 raised this from 0.12 to 0.20 after the single-speaker fixture was split in two by a
    # k = 3 solution whose third cluster was six windows of the same reader.
    if score < FALLBACK_MIN_SILHOUETTE:
        return DiarizationResult(
            segments=tuple(segments),
            speakers=1,
            method="clustered-rejected",
            cluster_scores=tuple(scores),
        )

    labelled, count = _labelled_segments(segments, [window[0] for window in windows], window_labels)
    return DiarizationResult(
        segments=tuple(labelled),
        speakers=count,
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
    if choice in {"pyannote", "clustered"}:
        return choice
    raise DiarizationUnavailable(f"unknown DIARIZATION_PROVIDER: {choice}")


def probe_diarizer(env: dict | None = None) -> str:
    """Check the configured diarizer, without downloading gated weights."""
    import importlib.util
    import os

    source = os.environ if env is None else env
    choice = classify_diarizer(source)
    if choice == "pyannote":
        if not source.get("HF_TOKEN"):
            raise DiarizationUnavailable("pyannote requires authorised gated weights (HF_TOKEN)")
        try:
            installed = importlib.util.find_spec("pyannote.audio") is not None
        except ModuleNotFoundError:
            installed = False
        if not installed:
            raise DiarizationUnavailable("pyannote.audio is not installed")
        return "pyannote configured; live checkpoint load still required"
    return choice
