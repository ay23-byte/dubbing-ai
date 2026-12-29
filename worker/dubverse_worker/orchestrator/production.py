"""The production wiring for the twelve stages.

Each function here is deliberately thin: it calls a module that already exists (media probe/extract, the
render engine and verifier, the audio alignment/mastering engine, the provider adapters) and turns the result
into the checkpoint JSON the orchestrator stores. Two rules hold throughout:

* **No fake output.** A stage whose provider or model is missing raises `StageUnavailable`, so the job waits
  for a deployment that can run it. That is the same rule the earlier phases enforced; this file must not be
  the place where it is quietly broken to make the pipeline look complete.
* **Outputs are referenced, not copied.** A checkpoint records paths and digests, never megabytes of PCM.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import numpy as np

from ..asr.punctuate import merge_fragments
from .stages import StageContext, StageFailed, StageRegistry, StageUnavailable


def _digest(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            hasher.update(block)
    return hasher.hexdigest()


def _require_file(context: StageContext, key: str) -> Path:
    raw = context.payload.get(key)
    if not raw:
        raise StageFailed("validate", f"the job payload has no {key}", code="MISSING_SOURCE", retryable=False)
    path = Path(str(raw))
    if not path.exists():
        raise StageFailed("validate", f"{key} does not exist: {path.name}", code="MISSING_SOURCE", retryable=False)
    return path


# ------------------------------------------------------------------ stages


def upload(context: StageContext) -> dict:
    """Confirm the source object is where the payload says it is.

    In production this is the storage hand-off that already happened through a signed upload; the pipeline's
    first job is to refuse to start on a key it cannot read. A local path is accepted so the worker can be
    exercised against real files without a bucket.
    """
    source = _require_file(context, "source_path")
    size = source.stat().st_size
    if size == 0:
        raise StageFailed("upload", "the source file is empty", code="EMPTY_SOURCE", retryable=False)
    return {
        "source_path": str(source),
        "bytes": size,
        "sha256": _digest(source),
        "storage": context.payload.get("storage", "local"),
        "object_key": context.payload.get("object_key"),
    }


def validate(context: StageContext) -> dict:
    """Probe the file: duration, codecs and stream presence come from the media itself."""
    from ..media.probe import probe_media

    source = Path(context.output("upload")["source_path"])
    from ..media.limits import check_limits

    probe = probe_media(source)
    check_limits(probe, size_bytes=source.stat().st_size)
    if getattr(probe, "duration_seconds", 0) <= 0:
        raise StageFailed("validate", "the source media has no duration", code="UNREADABLE_MEDIA", retryable=False)
    has_audio = bool(getattr(probe, "audio_codec", None)) or bool(getattr(probe, "has_audio", False))
    if not has_audio:
        raise StageFailed("validate", "the source has no audio track to dub", code="NO_AUDIO_TRACK", retryable=False)
    return {
        "source_path": str(source),
        "duration_seconds": float(getattr(probe, "duration_seconds", 0.0)),
        "container": getattr(probe, "container", None),
        "video_codec": getattr(probe, "video_codec", None),
        "audio_codec": getattr(probe, "audio_codec", None),
        "width": getattr(probe, "width", None),
        "height": getattr(probe, "height", None),
        "sample_rate": getattr(probe, "sample_rate", None),
        "probed_by": getattr(probe, "backend", None),
    }


def extract(context: StageContext) -> dict:
    """Extract 16 kHz mono PCM for recognition, and keep the original track for the mix."""
    from ..media.extract import extract_audio

    source = Path(context.output("upload")["source_path"])
    destination = context.work_dir / "source.wav"
    context.report_progress(10)
    result = extract_audio(source, destination)
    context.report_progress(90)
    if not destination.exists() or destination.stat().st_size == 0:
        raise StageFailed("extract", "audio extraction produced no samples", code="EXTRACTION_EMPTY")
    return {
        "audio_path": str(destination),
        "sha256": _digest(destination),
        "sample_rate": getattr(result, "sample_rate", None),
        "duration_seconds": getattr(result, "duration_seconds", None),
        "backend": getattr(result, "backend", None),
    }


def _adapter(context: StageContext, provider: str):
    """Load a configured provider adapter, or report precisely why this deployment cannot run the stage.

    The environment is read once per call. Before Phase 11 this function imported a name that does not
    exist (`adapter_set_for_environment`), so every provider stage would have raised `ImportError` at the
    first adapter lookup; the QA phase caught it because it is the first code path to call these stages.
    """
    from ..adapters import MissingAdapter, resolve_adapters
    from ..config import load_config

    adapters = resolve_adapters(load_config())
    adapter = getattr(adapters, provider, None)
    if adapter is None or isinstance(adapter, MissingAdapter):
        raise StageUnavailable(provider, f"no {provider} adapter is configured on this worker", needs=[provider])
    return adapter


def asr(context: StageContext) -> dict:
    adapter = _adapter(context, "asr")
    audio = context.output("extract")["audio_path"]
    language = str(context.payload.get("source_language") or "en")
    context.report_progress(5)
    segments = adapter.transcribe(audio, language=language)
    context.report_progress(95)
    if not segments:
        raise StageFailed("asr", "recognition returned no speech", code="NO_SPEECH")
    def row(position: int, segment: object) -> dict:
        # The adapter protocol carries seconds and `source_text`; the persistence shape is milliseconds and
        # `text`. Reading only one of the two is how a stage returns empty transcripts (found in Phase 11).
        start_ms = getattr(segment, "start_ms", None)
        end_ms = getattr(segment, "end_ms", None)
        if start_ms is None:
            start_ms = float(getattr(segment, "start_seconds", 0.0)) * 1000.0
        if end_ms is None:
            end_ms = float(getattr(segment, "end_seconds", 0.0)) * 1000.0
        text = getattr(segment, "text", None)
        if text is None:
            text = getattr(segment, "source_text", None)
        if text is None:
            text = getattr(segment, "translated_text", "")
        return {
            "index": int(getattr(segment, "index", position)),
            "start_ms": int(start_ms),
            "end_ms": int(end_ms),
            "text": str(text),
            "speaker": getattr(segment, "speaker", None),
        }

    rows = [row(position, segment) for position, segment in enumerate(segments)]
    # Join the recogniser's pause-sized fragments into sentences before anything translates them: a two-word
    # fragment gives a translator nothing to work with, and a bilingual model given nothing keeps writing.
    raw_count = len(rows)
    rows = merge_fragments(rows, language=language)
    if not any(item["text"].strip() for item in rows):
        raise StageFailed("asr", "recognition returned segments with no text", code="EMPTY_TRANSCRIPT")
    return {
        "segment_count": len(rows),
        "raw_segment_count": raw_count,
        "language": language,
        "segments": rows,
    }


def diarize(context: StageContext) -> dict:
    # SpeechRecognitionAdapter performs speaker attribution during recognition. Reuse those
    # labels rather than calling an adapter that AdapterSet does not provide.
    rows = context.output("asr").get("segments", [])
    if not rows:
        raise StageFailed("diarize", "no recognised segments", code="NO_TRANSCRIPT")
    labels = sorted({str(row["speaker"]) for row in rows if row.get("speaker")})
    return {
        "speakers": labels,
        "segments": [{"index": row["index"], "speaker": row.get("speaker")} for row in rows],
        "method": "asr_attribution",
        "unattributed_segments": sum(not row.get("speaker") for row in rows),
    }


def translate(context: StageContext) -> dict:
    """Translate the transcript, and return rows in the shape every later stage reads.

    Two defects are fixed here, both found by actually running the stage in Phase 14:

    * the stage used to return the adapter's `Segment` objects. `synthesize` and `align` read dictionaries
      (`segment.get("translated_text")`), so the first real cross-language job would have failed with an
      `AttributeError` after paying a translation provider. The rows below are the same fields the ASR stage
      emits, with `translated_text` added and the source text kept beside it;
    * the engine's quality report was discarded. `TranslationAdapter.last_outcome` holds the per-segment
      findings (language of the output, entity preservation, length fit, glossary honour) and the run-level
      checks; a caller that wants to know whether the text is trustworthy needs them, and a job that loses
      them can only claim "a provider answered".

    Glossary and context are payload-driven, so a job can pin terminology without a code change.
    """
    from ..adapters import Segment

    adapter = _adapter(context, "mt")
    target = str(context.payload.get("target_language") or "")
    if not target:
        raise StageFailed("translate", "the job payload has no target language", code="MISSING_TARGET", retryable=False)
    source = str(context.payload.get("source_language") or "en")
    rows = list(context.output("asr").get("segments", []))
    if not rows:
        raise StageFailed("translate", "there is no transcript to translate", code="NO_TRANSCRIPT", retryable=False)

    settings = dict(context.payload.get("translation") or {})
    if "glossary" in context.payload and "glossary" not in settings:
        settings["glossary"] = context.payload["glossary"]

    candidates = [
        Segment(
            index=int(row.get("index", position)),
            start_seconds=float(row.get("start_ms", 0)) / 1000.0,
            end_seconds=max(float(row.get("end_ms", 0)) / 1000.0, float(row.get("start_ms", 0)) / 1000.0 + 0.001),
            source_text=str(row.get("text") or ""),
        )
        for position, row in enumerate(rows)
    ]
    context.report_progress(10)
    # Romanized Hindi is a script of Hindi. Bilingual NMT checkpoints do not
    # translate English directly into a writing-system variant.
    translate_target = "hi" if target == "hi-Latn" and source != "hi" else target
    translated = adapter.translate(candidates, source=source, target=translate_target, **settings)
    context.report_progress(90)

    by_index = {segment.index: segment for segment in translated}
    output: list[dict] = []
    for position, row in enumerate(rows):
        index = int(row.get("index", position))
        result = by_index.get(index)
        output.append(
            {
                "index": index,
                "start_ms": int(row.get("start_ms", 0)),
                "end_ms": int(row.get("end_ms", 0)),
                "source_text": str(row.get("text") or ""),
                "translated_text": str(getattr(result, "translated_text", "") or ""),
                "speaker": row.get("speaker"),
            }
        )

    if target == "hi-Latn" and translate_target == "hi":
        from ..mt.transliterate import to_hinglish

        for item in output:
            item["spoken_text"] = item["translated_text"]
            item["translated_text"] = to_hinglish(item["translated_text"])

    outcome = getattr(adapter, "last_outcome", None)
    quality = outcome.as_dict() if outcome is not None and hasattr(outcome, "as_dict") else None
    if not all(item["translated_text"].strip() for item in output):
        raise StageFailed(
            "translate",
            "the translation provider did not return text for every segment",
            code="EMPTY_TRANSLATION",
            retryable=True,
        )
    return {
        "target_language": target,
        "source_language": source,
        "provider": getattr(adapter, "name", None),
        "model": getattr(adapter, "model", None),
        "segment_count": len(output),
        "segments": output,
        "quality": quality,
    }


def _source_duration_ms(context: StageContext) -> float:
    """Use the shorter measured media/audio boundary so a take cannot overrun the mix buffer."""
    durations = [
        float(context.output(stage).get("duration_seconds") or 0) * 1000
        for stage in ("validate", "extract")
    ]
    return min((value for value in durations if value > 0), default=0.0)


def _clip_seconds(path) -> float:
    """Duration of a rendered clip, read from the file rather than inferred from the text length."""
    from ..media.extract import read_wav

    samples, rate = read_wav(path)
    return samples.size / rate if rate else 0.0


def effective_translation(context: StageContext) -> list[dict]:
    """The actual spoken cues, persisted with the synthesis checkpoint for resume/export."""
    return list(context.output("synthesize").get("segments") or context.output("translate").get("segments", []))


def _compact_take_pauses(path: Path, limit_ms: float) -> dict:
    """Use only genuinely silent internal padding to meet the unchanged timing bound."""
    from ..audio.cleanup import compact_internal_pauses
    from ..media.extract import write_wav

    samples, rate = _clip_samples(path)
    excess = max(0.0, len(samples) * 1000.0 / rate - limit_ms)
    compacted, report = compact_internal_pauses(samples, rate, remove_ms=excess + (1 if excess else 0))
    if report["removed_ms"]:
        write_wav(path, compacted, rate)
    return report


def _duration_repair(context, adapter, segment, text, target, voice, destination, slot_ms, limit):
    """Try bounded, semantically screened local MT alternatives and measure every take."""
    from ..tts.prosody import MAX_FIT_RATE

    source = str(context.payload.get("source_language") or "en")
    if source == target or not segment.get("source_text"):
        return None
    try:
        mt = _adapter(context, "mt")
    except StageUnavailable:
        return None
    generate = getattr(mt, "duration_candidates", None)
    if generate is None:
        return None
    settings = context.payload.get("translation") or {}
    canonical = "hi" if target == "hi-Latn" else target
    candidates = generate(
        source_text=segment["source_text"], original=text, source=source, target=canonical,
        index=int(segment.get("index", 0)), slot_ms=slot_ms,
        glossary=settings.get("glossary") or context.payload.get("glossary"),
    )
    attempts = []
    for candidate_text in candidates:
        context.check_control()
        candidate_file = destination.with_suffix(".duration.wav")
        try:
            adapter.synthesize(candidate_text, language=target, voice=voice,
                               destination=candidate_file, rate=MAX_FIT_RATE)
            padding = _trim_take(candidate_file)
            measured = _clip_seconds(candidate_file) * 1000.0
            pauses = _compact_take_pauses(candidate_file, limit) if measured > limit else None
            measured = _clip_seconds(candidate_file) * 1000.0
            attempts.append({"text": candidate_text, "duration_ms": round(measured, 1), "pauses": pauses})
            if 0 < measured <= limit:
                candidate_file.replace(destination)
                return candidate_text, padding, measured, attempts
        finally:
            candidate_file.unlink(missing_ok=True)
    return None, None, 0.0, attempts


def synthesize(context: StageContext) -> dict:
    """Speak every translated segment, one voice per speaker when the payload maps them.

    Phase 14.12: a dub with one voice for two speakers has lost something the source had. The payload may carry
    `speaker_voices` (`{"SPK_2": "kokoro:am_eric"}`); a segment whose speaker has no mapping falls back to the
    job's `voice_id`, and the voice actually used is recorded per clip so the mapping can be audited.
    """
    from ..audio.align import AlignOptions, TimedSegment, available_slots_ms
    from ..tts.prosody import MAX_FIT_RATE, fit_to_slot

    adapter = _adapter(context, "tts")
    target = str(context.payload.get("target_language") or "")
    voice = str(context.payload.get("voice_id") or "default")
    speaker_voices = {str(key): str(value) for key, value in dict(context.payload.get("speaker_voices") or {}).items()}
    clips: list[dict] = []
    segments = [dict(row) for row in context.output("translate").get("segments", [])]
    if not segments:
        raise StageFailed("synthesize", "there is nothing to speak", code="NO_SEGMENTS")

    # Phase 15.07: two speakers in the source must be two voices in the dub even when nobody filled in a
    # `speaker_voices` map. Phase 14 built that map by hand in its evaluation harness, which meant the product
    # path still spoke a two-voice programme with one voice — the defect the harness could not see because it
    # was the harness that hid it. The assignment is deterministic (`tts.voices.assign_voices`), so a long
    # programme keeps each speaker's voice across runs, projects and selective regeneration.
    auto_assigned = False
    if not speaker_voices:
        discovered = sorted({str(row.get("speaker")) for row in segments if row.get("speaker")})
        if len(discovered) > 1:
            from ..tts.voices import UnsupportedLanguage, assign_voices

            try:
                assignments = assign_voices(discovered, target, seed=f"project:{context.project_id}")
            except UnsupportedLanguage as error:
                # One licensed voice for this language: keep it, and say so in the output rather than
                # silently collapsing two speakers into something that looks deliberate.
                context.logger("warn", "tts.speaker_voices.unavailable", {"reason": str(error)})
            else:
                speaker_voices = {label: assignment.voice_id for label, assignment in assignments.items()}
                auto_assigned = True
    # Phase 15.09: pace the programme, not just the line. A voice that reads 12 % slower than the speaker it
    # replaces makes every single line "too long for its slot", and per-line stretching then spends the whole
    # artefact budget on a problem that is one number. One probe render measures that number before the
    # programme is spoken, and the rest of the dub is rendered at it — a re-render at a slower/faster rate, so
    # the prosody follows, rather than a resample of already-spoken audio.
    pace_by_voice: dict[str, float] = {}
    timings = [
        TimedSegment(int(row.get("index", position)), float(row.get("start_ms", 0)),
                     float(row.get("end_ms", 0)), str(row.get("speaker") or "SPK_1"))
        for position, row in enumerate(segments)
    ]
    source_duration = _source_duration_ms(context)
    slot_options = AlignOptions(language=target)
    slots = available_slots_ms(timings, slot_options, source_duration)
    for position, segment in enumerate(segments):
        destination = context.work_dir / f"segment-{position:04d}.wav"
        # Speak the translated line. Before Phase 11 this passed `str(segment)` — the Python repr of a
        # dict — so a job would have synthesised punctuation and field names instead of the script.
        text = str(
            (segment.get("spoken_text") if target == "hi-Latn" else None)
            or segment.get("translated_text") or segment.get("source_text") or segment.get("text") or ""
        ).strip()
        if not text:
            raise StageFailed(
                "synthesize", f"segment {position} has no text to speak", code="SEGMENT_EMPTY", retryable=False
            )
        speaker = str(segment.get("speaker") or "")
        segment_voice = speaker_voices.get(speaker, voice)
        # Phase 15.09: choose the pace *before* speaking, from this voice's measured characters per second
        # and the line's own slot. Rendering at the natural rate and re-rendering the misses doubles the number
        # of TTS calls for exactly the lines that are already the slowest; predicting first mostly avoids it.
        slot_ms = int(round(slots[int(segment.get("index", position))]))
        opening_rate = _pace_for(len(text), slot_ms, pace_by_voice.get(segment_voice))
        adapter.synthesize(
            text, language=target, voice=segment_voice, destination=destination, rate=opening_rate
        )
        if not destination.exists():
            raise StageFailed("synthesize", f"no audio was written for segment {position}", code="SYNTHESIS_EMPTY")

        # Phase 15.09/15.16: a take arrives padded with lead-in and tail silence. Trimming it shortens the line
        # without touching a phoneme, and it is the honest alternative to stretching a line that only looked
        # too long because a synthesiser appended 300 ms of nothing to it.
        padding = _trim_take(destination)

        # Phase 15.09: duration-aware generation. A line that is spoken at the voice's natural pace and then
        # time-stretched by 20% sounds wrong; the same line generated a little faster and stretched by 5%
        # does not. The fit decision comes from `tts.prosody.fit_to_slot`, the same rule the voice engine
        # has always used, and it is applied here because this stage (not the engine) owns the timeline.
        refit = None
        actual_rate = opening_rate
        if slot_ms:
            duration_ms = int(round(_clip_seconds(destination) * 1000))
            decision = fit_to_slot(duration_ms, slot_ms, opening_rate, tolerance=0.05)
            # Even when synthesis alone cannot fit, the maximum permitted synthesis
            # speed can leave a residual small enough for bounded pitch-preserving stretch.
            proposed = decision.target_rate
            if decision.overflow and opening_rate < MAX_FIT_RATE:
                proposed = MAX_FIT_RATE
            if proposed is not None and proposed > opening_rate:
                candidate = destination.with_suffix(".refit.wav")
                adapter.synthesize(text, language=target, voice=segment_voice,
                                   destination=candidate, rate=proposed)
                candidate_padding = _trim_take(candidate)
                candidate_ms = int(round(_clip_seconds(candidate) * 1000))
                if 0 < candidate_ms < duration_ms:
                    candidate.replace(destination)
                    actual_rate = proposed
                    padding = candidate_padding
                else:
                    candidate.unlink(missing_ok=True)
                refit = {"requested": True, "rate": actual_rate, "before_ms": duration_ms,
                         "after_ms": int(round(_clip_seconds(destination) * 1000)),
                         "reason": decision.action}
            elif decision.overflow:
                refit = {"requested": False, "rate": actual_rate, "before_ms": duration_ms,
                         "overflow": True, "reason": decision.action}

        spoken_ms = _clip_seconds(destination) * 1000.0
        pauses = None
        if slot_ms and spoken_ms > slot_ms * slot_options.max_stretch:
            pauses = _compact_take_pauses(destination, slot_ms * slot_options.max_stretch)
            spoken_ms = _clip_seconds(destination) * 1000.0
        # The old path merely reported overflow and passed the same impossible
        # take to mix. Repair the text now, before any timeline or subtitle is built.
        repair = None
        revised = None
        if slot_ms and spoken_ms > slot_ms * slot_options.max_stretch:
            replacement = _duration_repair(
                context, adapter, segment, text, target, segment_voice, destination,
                slot_ms, slot_ms * slot_options.max_stretch,
            )
            if replacement is not None:
                revised, candidate_padding, measured, attempts = replacement
                repair = {"original_text": text, "original_ms": round(spoken_ms, 1),
                          "selected_ms": round(measured, 1) if revised else None, "attempts": attempts,
                          "qa": "local round-trip and entity screen; not independent bilingual review"}
            if revised:
                padding = candidate_padding
                text = revised
                spoken_ms = measured
                actual_rate = MAX_FIT_RATE
                if target == "hi-Latn":
                    from ..mt.transliterate import to_hinglish

                    segment["spoken_text"] = text
                    segment["translated_text"] = to_hinglish(text)
                else:
                    segment["translated_text"] = text
        if segment_voice not in pace_by_voice and spoken_ms > 0 and text:
            # Normalize the observation back to natural speed before predicting the next line.
            pace_by_voice[segment_voice] = len(text) * 1000.0 / (spoken_ms * actual_rate)
        clips.append(
            {
                "index": int(segment.get("index", position)),
                "path": str(destination),
                "voice": segment_voice,
                "speaker": speaker or None,
                "spoken_as": getattr(adapter, "last", {}).get("spoken_as") or target,
                "slot_ms": slot_ms,
                "rate": actual_rate,
                "refit": refit,
                "duration_repair": repair,
                "pause_compaction": pauses,
                "padding": padding,
            }
        )
        context.report_progress(int(round(100.0 * (position + 1) / len(segments))))
    return {
        "clip_count": len(clips),
        "segments": segments,
        "clips": clips,
        "voice": voice,
        "speaker_voices": speaker_voices,
        "speaker_voices_auto_assigned": auto_assigned,
        "pace_characters_per_second": (
            round(sum(pace_by_voice.values()) / len(pace_by_voice), 3) if pace_by_voice else None
        ),
        "distinct_voices": sorted({clip["voice"] for clip in clips}),
    }


#: The fastest a voice is asked to hurry. Past this the dub stops sounding like the same performance.
MAX_PROGRAMME_RATE = 1.12

#: The rate the render stage and the audio exports target, in samples per second.
DELIVERY_SAMPLE_RATE = 48000


def _pace_for(characters: int, slot_ms: int, cps: float | None) -> float:
    """The rate a line should be spoken at, given the voice's measured pace and the slot it must fit."""
    if not cps or not slot_ms or characters <= 0:
        return 1.0
    predicted_ms = 1000.0 * characters / cps
    return round(min(max(predicted_ms / slot_ms, 1.0), MAX_PROGRAMME_RATE), 4)


def _fade_edges(samples: np.ndarray, sample_rate: int, seconds: float = 0.005) -> np.ndarray:
    """Raised-cosine ramps at both ends, so a placement cannot create a step discontinuity in the mix."""
    x = np.asarray(samples, dtype=np.float64)
    width = int(round(seconds * sample_rate))
    if x.size < 2 * width + 1 or width < 1:
        return x
    ramp = 0.5 - 0.5 * np.cos(np.pi * np.arange(width) / width)
    out = x.copy()
    out[:width] *= ramp
    out[-width:] *= ramp[::-1]
    return out


def _trim_take(path: Path) -> dict:
    """Trim a rendered take's lead-in and tail in place; report what was removed."""
    from ..audio.cleanup import trim_edges
    from ..media.extract import write_wav

    samples, rate = _clip_samples(path)
    trimmed, report = trim_edges(samples, rate)
    if report.get("trimmed"):
        write_wav(path, trimmed, rate)
    return report


def _clip_samples(path: Path) -> tuple[np.ndarray, int]:
    from ..asr.providers.audio_io import read_samples

    return read_samples(path)


def align(context: StageContext) -> dict:
    """Place the synthesised takes on the source timeline with the Phase 06 planner.

    The planner needs each take's *measured* length; it comes from the file, never from an estimate. A
    segment whose clip is missing is reported by the planner as `regenerate` with a reason instead of being
    placed at an invented position.
    """
    from ..audio.align import AlignOptions, TimedSegment, drift_summary, plan

    clips = list(context.output("synthesize").get("clips", []))
    segments = effective_translation(context)
    if not clips:
        raise StageFailed("align", "there are no synthesised takes to place", code="NO_CLIPS")

    by_index = {int(clip["index"]): Path(str(clip["path"])) for clip in clips}
    timed: list[TimedSegment] = []
    sample_rate = 0
    for position, segment in enumerate(segments):
        index = int(segment.get("index", position))
        path = by_index.get(index)
        if path is None or not path.exists():
            raise StageFailed(
                "align", f"the take for segment {index} is missing", code="CLIP_MISSING", retryable=False
            )
        samples, rate = _clip_samples(path)
        sample_rate = sample_rate or rate
        clip_ms = len(samples) * 1000.0 / rate if rate else 0.0
        timed.append(
            TimedSegment(
                segment_id=index,
                start_ms=float(segment.get("start_ms", 0)),
                end_ms=float(segment.get("end_ms", 0)),
                speaker=str(segment.get("speaker") or "SPK_1"),
                clip_ms=clip_ms,
                text=str(segment.get("translated_text") or segment.get("source_text") or segment.get("text") or ""),
            )
        )

    result = plan(
        timed,
        sample_rate,
        AlignOptions(language=str(context.payload.get("target_language") or "en")),
        source_duration_ms=_source_duration_ms(context) or None,
    )
    placements = []
    for placement in result.placements:
        row = placement.as_dict(sample_rate)
        row["path"] = str(by_index[placement.segment_id])
        placements.append(row)
    return {
        "placements": placements,
        "sample_rate": sample_rate,
        "stats": result.stats,
        "drift": drift_summary(result),
        "regenerate": result.regenerate,
    }


def mix(context: StageContext) -> dict:
    """Build the dubbed track: place takes, duck the original, master to the delivery profile."""
    import os

    from ..audio import master as mastering
    from ..audio import separate as separation_engine
    from ..audio.align import AlignOptions
    from ..audio.spectral import as_mono, resample
    from ..audio.stretch import fit_to_duration
    from ..media.extract import write_wav

    placements = list(context.output("align").get("placements", []))
    if not placements:
        raise StageFailed("mix", "there is nothing placed to mix", code="NO_PLACEMENTS")

    source_audio = Path(context.output("extract")["audio_path"])
    original, sample_rate = _clip_samples(source_audio)
    original = as_mono(original)

    dialogue = np.zeros(original.size, dtype=np.float64)
    plan_rate = context.output("align").get("sample_rate") or sample_rate
    for placement in placements:
        context.check_control()
        clip, clip_rate = _clip_samples(Path(str(placement["path"])))
        clip = as_mono(clip)
        if clip_rate != sample_rate:
            clip = resample(clip, clip_rate, sample_rate)
        # The alignment plan is a contract, not just a start timestamp. Apply
        # its bounded stretch before mixing, and refuse to cut off speech that
        # cannot fit instead of silently shipping missing words.
        if "start_sample" in placement and "length_samples" in placement:
            start = round(placement["start_sample"] * sample_rate / plan_rate)
            slot = round(placement["length_samples"] * sample_rate / plan_rate)
        else:
            start = round(float(placement["start_ms"]) * sample_rate / 1000)
            slot = (round(float(placement["end_ms"]) * sample_rate / 1000) - start
                    if "end_ms" in placement else clip.size)
        if slot <= 0:
            raise StageFailed("mix", "invalid aligned speech slot", code="ALIGNMENT_INVALID", retryable=False)
        if clip.size > slot:
            # One sample of resampling/rounding error is not an audible overrun.
            if clip.size == slot + 1:
                clip = clip[:slot]
            else:
                maximum = AlignOptions().max_stretch
                fitted = fit_to_duration(clip, sample_rate, slot, max_rate=maximum, tolerance_ratio=0.0)
                if fitted.bounded:
                    raise StageFailed(
                        "mix", f"segment {placement.get('segment_id')} needs a shorter translation "
                        f"({clip.size / sample_rate:.2f}s take / {slot / sample_rate:.2f}s slot)",
                        code="ALIGNMENT_REGENERATION_REQUIRED", retryable=False,
                    )
                clip = fitted.samples
        # Phase 15.16: a take cut into the bed at full amplitude is a step discontinuity, and a step is a click.
        # A 5 ms raised-cosine ramp at each end removes it without touching a syllable.
        clip = _fade_edges(clip, sample_rate)
        end = start + clip.size
        if start < 0 or end > dialogue.size:
            raise StageFailed("mix", f"segment {placement.get('segment_id')} exceeds source duration",
                              code="ALIGNMENT_REGENERATION_REQUIRED", retryable=False)
        if end > start:
            dialogue[start:end] += clip

    # Operator-selected separation, never a customer-supplied program/path.
    # Keep the deployed legacy ducking mode only when no separator is configured.
    separator = (os.environ.get("SEPARATION_PROVIDER") or "passthrough").strip()
    try:
        separation = separation_engine.separate(
            original, sample_rate, separation_engine.SeparationOptions(provider=separator)
        )
    except ValueError as error:
        raise StageUnavailable("mix", str(error), needs=["separation"]) from error
    options = mastering.MixOptions(original_mode="duck")
    mixed = mastering.mix(
        dialogue,
        separation.background,
        sample_rate,
        options,
        duration_samples=original.size,
    )
    # Clean before mastering: a click or a short clipping run inside a take is a defect that no amount of
    # loudness management removes, and repairing it afterwards would move the delivered peak. Phase 15.16.
    from ..audio.cleanup import clean

    cleanup = clean(as_mono(mixed["mixed"]), sample_rate)
    # The source ends wherever the fixture ends — mid-waveform, at a non-zero sample. That step is not a click
    # in the programme, but it is a step in the file, and a listener with headphones hears it. Ten milliseconds
    # of ramp at each end of the deliverable removes it before the limiter's oversampling can ring on it.
    mixed_audio = _fade_edges(cleanup.samples, sample_rate, seconds=0.010)
    # Master the *deliverable*, not the stereo mix: downmixing after mastering changes integrated
    # loudness (uncorrelated bed channels lose ~3 LU), which would ship a file that misses its profile.
    profile = options.resolved()
    mastered, report = mastering.master(mixed_audio, sample_rate, profile)
    delivery_rate = sample_rate
    if context.payload.get("watermark") and sample_rate != DELIVERY_SAMPLE_RATE:
        # The mark is embedded at the *delivery* rate, after every conversion, because a resample after
        # embedding moves every frame boundary and reads back as noise: embedded at 24 kHz, the first
        # acceptance run recovered 28 of 32 bits, purely because the encoder delivered 16 kHz. 48 kHz is what
        # the render stage and the audio exports both target, so converting here means nothing downstream
        # resamples the mark again.
        #
        # Mastering stays at the mix rate — running the limiter and the loudness loop at 48 kHz tripled the
        # cost of the stage and pushed the educational case past its real-time budget. The resample is done
        # after mastering, and the peak and loudness are re-measured on what is actually written, so the gate
        # is still reading the delivered file rather than an intermediate buffer.
        from ..audio import loudness as loudness_module
        from ..audio.spectral import resample as _resample

        mastered = _resample(mastered, sample_rate, DELIVERY_SAMPLE_RATE)
        delivery_rate = DELIVERY_SAMPLE_RATE
        peak = loudness_module.true_peak(mastered, delivery_rate)
        if peak > profile.true_peak_dbtp:
            mastered = mastered * 10.0 ** ((profile.true_peak_dbtp - peak) / 20.0)
        measurement = loudness_module.measure(mastered, delivery_rate)
        report["measured"] = measurement.as_dict()
        report["loudness_error_lu"] = round(measurement.integrated_lufs - profile.target_lufs, 3)
        report["peak_error_db"] = round(measurement.true_peak_dbtp - profile.true_peak_dbtp, 3)
        report["within_profile"] = (
            abs(measurement.integrated_lufs - profile.target_lufs) <= profile.loudness_tolerance_lu
            and measurement.true_peak_dbtp <= profile.true_peak_dbtp + profile.peak_tolerance_db
        )
    destination = context.work_dir / "dubbed_master.wav"
    write_wav(destination, mastered, delivery_rate)
    # Phase 15.23: an optional watermark, embedded only when the job asks for one. It goes in after mastering
    # and before the file is written, so the mark is in the deliverable that is measured, not in a step that
    # could be skipped on the way out.
    watermark_report = None
    if context.payload.get("watermark"):
        from ..audio.watermark import embed as _embed_watermark

        payload_value = context.payload.get("watermark_payload")
        if payload_value is None:
            digest = hashlib.sha256(f"{context.project_id}:{context.payload.get('target_language')}".encode()).digest()
            payload_value = int.from_bytes(digest[:4], "big")
        key_text = str(context.payload.get("watermark_key") or "dubverse-watermark-v1")
        mastered, watermark_report = _embed_watermark(
            mastered, delivery_rate, int(payload_value), key=key_text.encode()
        )
        write_wav(destination, mastered, delivery_rate)
    else:
        watermark_report = None
    from ..audio.cleanup import detect_clicks

    delivered = detect_clicks(mastered, delivery_rate)
    seconds = original.size / sample_rate if sample_rate else 0.0
    return {
        "mastered_path": str(destination),
        "sha256": _digest(destination),
        "sample_rate": delivery_rate,
        "cleanup": cleanup.as_dict(),
        # Phase 15.15: the ducking depth that was actually applied, taken from the gain curve rather than from
        # the request, so a report can say what the listener heard and not what the operator asked for.
        "ducking": mixed.get("stats", {}).get("ducking") if isinstance(mixed, dict) else None,
        "watermark": watermark_report.as_dict() if watermark_report else {"embedded": False},
        "clicks_in_delivery": delivered.as_dict(seconds=seconds),
        "duration_seconds": round(original.size / sample_rate, 3) if sample_rate else None,
        "loudness_lufs": report["measured"]["integrated_lufs"],
        "true_peak_dbtp": report["measured"]["true_peak_dbtp"],
        "within_profile": report["within_profile"],
        "mix": mixed["stats"],
        "separation": separation.as_dict(),
        "master": report,
    }


def render(context: StageContext) -> dict:
    """Render the dubbed media with the Phase 07 engine: real FFmpeg, real verification expectations."""
    from ..render import engine as render_engine
    from ..render import plan as render_plan

    source = Path(context.output("upload")["source_path"])
    mastered = Path(context.output("mix")["mastered_path"])
    spec = render_plan.RenderSpec(**context.payload.get("render_spec", {}))
    segments = effective_translation(context)
    context.report_progress(5)
    outcome = render_engine.render(
        render_engine.RenderInputs(
            project_id=context.project_id,
            source=source,
            dubbed_audio=mastered,
            segments=[segment for segment in segments if isinstance(segment, dict)],
            language=str(context.payload.get("target_language") or "en"),
            spec=spec,
            output_dir=context.work_dir / "render",
            duration_seconds=context.output("validate").get("duration_seconds"),
        )
    )
    context.report_progress(95)
    if not outcome.passed:
        failing = sorted(name for name, gate in outcome.verification["gates"].items() if not gate["passed"])
        # The gate's own words, not just its name: "subtitle_validity failed" sends an operator to the
        # checker, while "srt: a cue has a non-positive duration" sends them to the cause (Phase 11).
        detail: list[str] = []
        for name in failing:
            problems = outcome.verification["gates"][name].get("problems") or []
            for problem in problems[:3]:
                detail.append(f"{name}: {problem}" if isinstance(problem, str) else f"{name}: {problem}")
        message = f"the render failed verification: {', '.join(failing)}"
        if detail:
            message = f"{message} ({'; '.join(detail)})"
        raise StageFailed("render", message, code="RENDER_UNVERIFIED")
    return {
        "video": outcome.files["video"],
        "files": {name: entry for name, entry in outcome.files.items()},
        "decision": outcome.report.get("decision"),
        "soft_tracks": int((outcome.report.get("subtitles") or {}).get("soft_tracks") or 0),
        "language": str(context.payload.get("target_language") or "en"),
        "gates": {name: gate["passed"] for name, gate in outcome.verification["gates"].items()},
        "seconds": outcome.seconds,
    }


def verify(context: StageContext) -> dict:
    """Re-open the rendered file and re-run the gates, independently of the render stage's own report.

    The expectation is built from what was *rendered* — the decision's target frame size, the duration the mux
    was clipped to, the tracks the render says it wrote — and from the source probe, never from the job's
    wishes. A mismatch is the point: this stage exists to disagree with `render` when the file is wrong.
    """
    from ..render import bin as bin_module
    from ..render import verify as verify_module

    rendered: dict[str, Any] = context.output("render")
    video = Path(rendered["video"]["path"])
    if not video.exists():
        raise StageFailed("verify", "the rendered video is missing", code="ARTIFACT_MISSING", retryable=False)
    decision = rendered.get("decision") or {}
    probe = context.output("validate")
    soft_tracks = int(rendered.get("soft_tracks") or 0)
    expectation = verify_module.Expectation(
        duration_seconds=float(probe.get("duration_seconds") or 0.0) or None,
        width=int(decision.get("target_width") or probe.get("width") or 0) or None,
        height=int(decision.get("target_height") or probe.get("height") or 0) or None,
        fps=None,  # frame rate is preserved or re-timed by the render; `codec_and_resolution` checks the size
        audio_channels=1,
        audio_languages=(str(rendered.get("language") or "en"),),
        subtitle_tracks=soft_tracks,
        subtitle_files={},
        duration_tolerance_seconds=0.5,
    )
    tools = bin_module.resolve()
    result = verify_module.verify(video, expectation, tools=tools, workdir=context.work_dir / "verify")
    if not result["passed"]:
        problems = {name: gate.get("problems") for name, gate in result["gates"].items() if not gate.get("passed")}
        raise StageFailed(
            "verify",
            "independent verification failed: " + json.dumps(problems, default=str)[:800],
            code="VERIFY_FAILED",
        )
    from .. import production_asr

    lexical = {"executed": False, "reason": "second-pass ASR not configured"}
    if production_asr.required():
        try:
            engine = production_asr.provider()
        except ValueError as error:
            raise StageUnavailable("verify", str(error), needs=["qa_asr"]) from error
        lexical = production_asr.verify_clips(
            effective_translation(context),
            context.output("synthesize").get("clips", []),
            str(context.payload.get("target_language") or "en"),
            engine,
            checkpoint=context.check_control,
        )
        if not lexical["passed"]:
            failures = [record["index"] for record in lexical["segments"] if not record["passed"]]
            raise StageFailed("verify", f"second-pass ASR failed clips {failures}", code="LEXICAL_VERIFY_FAILED")
    return {
        "passed": True,
        "lexical": lexical,
        "gates": {name: gate["passed"] for name, gate in result["gates"].items()},
        "probe": result["probe"],
        "reader": result["probe"].get("reader"),
    }


def export(context: StageContext) -> dict:
    """Hand the verified artefacts over: the file list and digests the API records as export rows."""
    rendered = context.output("render")
    verified = context.output("verify")
    if not verified.get("passed"):
        raise StageFailed(
            "export", "refusing to export an unverified render", code="EXPORT_UNVERIFIED", retryable=False
        )
    artifacts = []
    for name, entry in (rendered.get("files") or {}).items():
        path = Path(str(entry.get("path", "")))
        if not path.exists():
            raise StageFailed("export", f"artifact {name} is missing", code="ARTIFACT_MISSING", retryable=False)
        artifacts.append(
            {
                "name": name,
                "path": str(path),
                "bytes": path.stat().st_size,
                "sha256": entry.get("sha256") or _digest(path),
            }
        )
    if not any(artifact["name"] == "video" for artifact in artifacts):
        raise StageFailed("export", "there is no video to export", code="ARTIFACT_MISSING", retryable=False)
    return {"artifacts": artifacts, "gates": verified.get("gates", {})}


PRODUCTION_STAGES: StageRegistry = {
    "upload": upload,
    "validate": validate,
    "extract": extract,
    "asr": asr,
    "diarize": diarize,
    "translate": translate,
    "synthesize": synthesize,
    "align": align,
    "mix": mix,
    "render": render,
    "verify": verify,
    "export": export,
}
