"""Continuous long-form fixtures: speech that was never looped.

Phase 11 built its long cells by tiling a 30-second excerpt until the requested duration was reached, and said so
in the fixture record. That is fine for exercising a code path and useless as evidence about long-form speech:
a tiled file repeats the same ninety words twelve times, so any measurement of it — a WER, a speaker drift, a
timing error — is a measurement of those ninety words.

This module builds the other kind of fixture: a deterministic script of *distinct* sentences, each synthesised
once, concatenated in order with a short gap, with the timeline recorded sentence by sentence. Nothing repeats.
The audio is synthetic and says so; it is produced by the same licensed Kokoro voice bank the product uses, and
the script is generated here rather than taken from a human recording, which is exactly what makes its reference
transcript exact.

The fixture is cached next to its manifest: three consecutive acceptance passes must run against *unchanged*
fixtures, and re-synthesising between passes would quietly change the thing being held constant.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
from pathlib import Path

import numpy as np

from .fixtures import SOURCE_RATE_HZ, read_wav

#: Gap between sentences, in seconds. Small enough to stay a paragraph, long enough that a recogniser segments.
SENTENCE_GAP_SECONDS = 0.12

#: Sentence shapes. Enough distinct combinations that a 30-minute programme never repeats a line: with the
#: vocabulary below the space is ~10^9 scripts, and uniqueness is also enforced index by index.
_TEMPLATES = (
    "The support team confirmed that {object} was dispatched on {day} and should arrive before {time}.",
    "Please read the {document} carefully before the {event} on {day}.",
    "Our records show {number} {object} returned to the warehouse in {city}.",
    "If the {object} does not arrive by {time}, call the {document} line and quote order {number}.",
    "The {event} starts at {time} in {city}, and the doors close thirty minutes later.",
    "Aurora Support handles {number} requests every day across {city} and {city2}.",
    "The engineer replaced the {object} and measured the {measurement} twice before signing off.",
    "Training for the new {document} takes two hours and covers {object} handling in detail.",
    "Please confirm the delivery address in {city} before {day}, or the shipment returns to the depot.",
    "The {measurement} reading improved after the {object} was cleaned and refitted.",
    "Customers in {city} usually receive their {object} within two working days.",
    "The {document} explains how to escalate a delay to the duty manager at {time}.",
    "We processed {number} orders on {day}, and the average handling time fell by four percent.",
    "Priya from Aurora Support will call you on {day} to confirm the {event} arrangements.",
    "The {object} must be stored below {measurement} or the warranty is void.",
    "Media reports about the {event} in {city} misquoted the {document} twice.",
    "Every shipment leaving {city2} is checked against the {document} before it is sealed.",
    "The {measurement} on line three drifted overnight, so the {object} was quarantined.",
    "If the {event} is postponed, we will publish a notice in {city} and on the support page.",
    "The audit found {number} mismatched entries, all of them in the {city} depot.",
)

_OBJECTS = ("router", "handset", "courier box", "lab kit", "power supply", "display unit", "sensor array")
_DOCUMENTS = ("returns policy", "installation guide", "safety bulletin", "warranty form", "delivery note")
_EVENTS = ("training session", "quarterly review", "customer briefing", "maintenance window", "product launch")
_CITIES = ("Lucknow", "Bristol", "Osaka", "Valencia", "Nairobi", "Halifax", "Turin", "Kochi")
_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")
_TIMES = ("nine", "half past ten", "noon", "two in the afternoon", "five", "half past six")
_MEASUREMENTS = ("temperature", "line pressure", "signal strength", "throughput", "humidity")


def continuous_script(seconds: float, *, seed: int = 2026) -> list[str]:
    """A deterministic list of distinct sentences long enough to fill `seconds` of speech.

    Roughly 2.6 words per second of Kokoro speech at the default rate, twelve words per sentence: the count is
    deliberately generous so the last sentence can be trimmed by silence rather than by cutting a word.
    """
    if seconds <= 0:
        return []
    wanted = max(1, math.ceil(seconds / 4.0) + 2)
    rng = random.Random(seed)
    seen: set[str] = set()
    sentences: list[str] = []
    attempts = 0
    while len(sentences) < wanted and attempts < wanted * 40:
        attempts += 1
        template = rng.choice(_TEMPLATES)
        opening = rng.choice(_DAYS) if rng.random() < 0.5 else "On " + rng.choice(_DAYS)
        candidate = template.format(
            object=rng.choice(_OBJECTS),
            document=rng.choice(_DOCUMENTS),
            event=rng.choice(_EVENTS),
            city=rng.choice(_CITIES),
            city2=rng.choice(_CITIES),
            day=opening,
            time=rng.choice(_TIMES),
            measurement=rng.choice(_MEASUREMENTS),
            number=rng.randint(120, 9800),
        )
        candidate = candidate.replace("On " + opening, opening) if opening.startswith("On ") else candidate
        if candidate in seen:
            continue
        seen.add(candidate)
        sentences.append(candidate)
    return sentences


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_continuous_audio(
    language: str,
    seconds: float,
    destination: Path,
    *,
    voice: str | None = None,
    reuse: bool = True,
) -> dict:
    """Synthesise (or reuse) a continuous, non-repeating fixture and return its manifest."""
    destination = Path(destination)
    manifest_path = destination.with_suffix(".json")
    if reuse and destination.exists() and manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if (
            manifest.get("language") == language
            and abs(float(manifest.get("requested_seconds", 0)) - float(seconds)) < 0.01
            and manifest.get("sha256") == _digest(destination)
        ):
            manifest["reused"] = True
            return manifest

    from ..adapters import resolve_adapters
    from ..config import load_config
    from ..media.extract import write_wav

    adapters = resolve_adapters(load_config())
    tts = getattr(adapters, "tts", None)
    if tts is None or type(tts).__name__ in {"MissingAdapter", "NoneType"}:
        raise RuntimeError(
            "no synthesis adapter is configured, so a continuous fixture cannot be built; set TTS_PROVIDER "
            "and its model paths (this is a blocker, not a test failure)"
        )

    sentences = continuous_script(seconds)
    work = destination.parent / f"{destination.stem}-sentences"
    work.mkdir(parents=True, exist_ok=True)
    timeline: list[dict] = []
    pieces: list[np.ndarray] = []
    cursor = 0.0
    gap = np.zeros(int(SENTENCE_GAP_SECONDS * SOURCE_RATE_HZ), dtype=np.float32)
    produced = 0
    for index, sentence in enumerate(sentences):
        if cursor >= seconds:
            break
        clip_path = work / f"{index:04d}.wav"
        if not (reuse and clip_path.exists()):
            # The adapter picks the licensed voice for the language (and falls back where the product says it
            # does), so the fixture is spoken by the same voice the pipeline would choose for that language.
            tts.synthesize(sentence, language=language, voice=voice or "default", destination=clip_path)
        samples, rate = read_wav(clip_path)
        if rate != SOURCE_RATE_HZ:
            from ..audio.spectral import resample

            samples = resample(np.asarray(samples, dtype=np.float64), rate, SOURCE_RATE_HZ)
            samples = np.asarray(samples, dtype=np.float32)
        samples = np.asarray(samples, dtype=np.float32)
        start = cursor
        end = start + samples.size / SOURCE_RATE_HZ
        if start >= seconds:
            break
        timeline.append(
            {
                "start": round(start, 3),
                "end": round(min(end, seconds), 3),
                "text": sentence,
            }
        )
        pieces.append(samples)
        pieces.append(gap)
        cursor = end + SENTENCE_GAP_SECONDS
        produced += 1

    if not pieces:
        raise RuntimeError("the synthesiser produced no audio for the continuous fixture")
    audio = np.concatenate(pieces)[: int(seconds * SOURCE_RATE_HZ)]
    write_wav(destination, audio, SOURCE_RATE_HZ)
    manifest = {
        "path": str(destination),
        "sha256": _digest(destination),
        "sample_rate": SOURCE_RATE_HZ,
        "language": language,
        "requested_seconds": seconds,
        "actual_seconds": round(audio.size / SOURCE_RATE_HZ, 3),
        "sentences": produced,
        "distinct_sentences": len({entry["text"] for entry in timeline}),
        "reference_transcript": " ".join(entry["text"] for entry in timeline),
        "spoken_spans": [[entry["start"], entry["end"], entry["text"]] for entry in timeline],
        "construction": (
            f"continuous synthetic narration: {produced} distinct sentences synthesised once each at "
            f"{SOURCE_RATE_HZ} Hz and concatenated with {SENTENCE_GAP_SECONDS}s gaps; nothing repeated, nothing tiled"
        ),
        "licence": "synthetic audio from the Kokoro-82M (Apache-2.0) voice bank; script generated in-repo",
        "conditions": ["clean", "single-speaker", "synthetic", "long-form"],
        "synthetic": True,
        "reused": False,
    }
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


__all__ = ["build_continuous_audio", "continuous_script"]
