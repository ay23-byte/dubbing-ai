"""Run one acceptance case through the production stages and measure it.

The runner supplies the same `StageContext` the durable runner supplies, calls the production stage
functions in order, and records each stage's output, duration and outcome. Nothing is stubbed: `asr`
decodes audio with the configured engine, `synthesize` renders speech with the Phase 05 engine, `align`
and `mix` place and master it, `render` encodes with the real FFmpeg, `verify` re-opens the file.

A stage that cannot run is recorded as `BLOCKED` with the reason the product itself gives
(`StageUnavailable`), and the case does not pretend to have measured what that stage produces.
"""

from __future__ import annotations

import os
import resource
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path

from ..orchestrator import production
from ..orchestrator.stages import StageContext, StageFailed, StageUnavailable
from . import metrics as qa_metrics
from .fixtures import (
    build_condition_audio,
    build_source_audio,
    build_source_video,
    digest,
    probe_duration,
    write_json,
)

#: What each shipped recogniser can decode, and in which language it must be asked. PocketSphinx ships an
#: en-US acoustic model only; the Whisper-class engines are multilingual, and `hi-Latn` is decoded as `hi`
#: because the recording is Hindi speech and only the *reference* is romanised.
ASR_LANGUAGE_SUPPORT: dict[str, dict[str, str]] = {
    "pocketsphinx": {"en-US": "en"},
    "faster_whisper": {"en-US": "en", "hi": "hi", "hi-Latn": "hi", "ja": "ja", "es": "es"},
    "hosted_whisper": {"en-US": "en", "hi": "hi", "hi-Latn": "hi", "ja": "ja", "es": "es"},
}

#: Languages the offline recogniser can actually decode in this environment.
ASR_LANGUAGES = {"en-US": "en"}


def asr_language(language: str, *, provider: str | None = None) -> str | None:
    """The language to ask the recogniser for, or `None` when it cannot decode this one.

    Phase 11 hard-coded English here, which is why four of the five matrix languages were `BLOCKED` even
    after Phase 13 shipped a multilingual recogniser. The table above is the honest version: what the
    configured engine can actually do, not what the one engine of the day could do.
    """
    name = (provider or os.environ.get("ASR_PROVIDER") or "pocketsphinx").strip().lower()
    table = ASR_LANGUAGE_SUPPORT.get(name, ASR_LANGUAGE_SUPPORT["pocketsphinx"])
    return table.get(language)


def asr_engine_label(*, provider: str | None = None) -> str:
    """The engine string written into the evidence, from the configuration rather than from memory."""
    name = (provider or os.environ.get("ASR_PROVIDER") or "pocketsphinx").strip().lower()
    if name == "faster_whisper":
        model = os.environ.get("FASTER_WHISPER_MODEL") or "small"
        compute = os.environ.get("FASTER_WHISPER_COMPUTE_TYPE") or "int8"
        return f"faster-whisper {model} ({compute})"
    if name == "hosted_whisper":
        model = os.environ.get("HOSTED_WHISPER_MODEL") or "whisper-1"
        return f"hosted whisper {model}"
    return "pocketsphinx en-US"


def _rerecogniser() -> tuple[object, str, str | None]:
    """The provider used to re-recognise the dub, and the label + fallback reason to record.

    Phase 11's path constructed `PocketsphinxProvider()` directly, so a faster-whisper run still scored its
    own synthesis with a recogniser the product no longer ships. The configured engine is used when it can
    decode English; otherwise PocketSphinx is used and the fallback is written down instead of hidden.
    """
    name = (os.environ.get("ASR_PROVIDER") or "").strip().lower()
    if name in {"faster_whisper", "hosted_whisper"}:
        try:
            from ..asr.registry import create_asr_provider
            from ..config import load_config

            provider = create_asr_provider(load_config(dict(os.environ)))
            return provider, asr_engine_label(), None
        except Exception as error:
            from ..asr.providers.pocketsphinx_provider import PocketsphinxProvider

            return (
                PocketsphinxProvider(),
                "pocketsphinx en-US",
                f"the configured recogniser could not be constructed ({error}); PocketSphinx was used instead",
            )
    from ..asr.providers.pocketsphinx_provider import PocketsphinxProvider

    return PocketsphinxProvider(), "pocketsphinx en-US", None
#: Voices for languages Kokoro speaks directly; Hinglish is spoken with the English phonemiser because
#: Kokoro has no hi-Latn voice, which is recorded in the case rather than hidden.
TTS_LANGUAGE = {"en-US": "en-US", "hi": "hi", "hi-Latn": "en-US", "ja": "ja", "es": "es"}
#: Marginal cost of a local provider, in USD per minute of processed audio. Both engines run on this
#: machine with no metered API, so the measured figure is 0.00 and the report says why.
LOCAL_COST_PER_MINUTE = 0.0


def threshold_digest() -> str:
    """sha256 of `docs/phase11/thresholds.json`, the file every case record quotes."""
    import hashlib

    path = Path(__file__).resolve().parents[3] / "docs" / "phase11" / "thresholds.json"
    return hashlib.sha256(path.read_bytes()).hexdigest()


@dataclass
class CaseResult:
    case_id: str
    language: str
    duration_seconds: float
    status: str = "RUNNING"
    stages: dict = field(default_factory=dict)
    metrics: dict = field(default_factory=dict)
    audit: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "case_id": self.case_id,
            "language": self.language,
            "duration_seconds": self.duration_seconds,
            "status": self.status,
            "stages": self.stages,
            "metrics": self.metrics,
            "audit": self.audit,
        }


def _rss_mb() -> float:
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1)


def _segments_from_asr(output: dict) -> list[dict]:
    segments = []
    for row in output.get("segments", []):
        segments.append(
            {
                "index": row["index"],
                "start_ms": row["start_ms"],
                "end_ms": row["end_ms"],
                "source_text": row["text"],
                "translated_text": row["text"],
                "speaker": row.get("speaker") or "SPK_1",
            }
        )
    return segments


def run_case(
    *,
    language: str,
    duration_seconds: float,
    work_root: Path,
    keep_media: bool = True,
    condition: str | None = None,
    target_language: str | None = None,
    audio_manifest: dict | None = None,
) -> CaseResult:
    """Run one acceptance case end to end.

    `language` is the language the fixture is *spoken* in, and therefore the ASR source language. `target_language`
    defaults to it (a monolingual case); when it differs, the translate stage really runs a translation provider
    and the case is a cross-language case. Nothing here substitutes the fixture's script for a transcript: if the
    recogniser cannot decode the language, ASR is BLOCKED and translation is BLOCKED with it, so the case can
    never reach COMPLETE (Phase 14.22).
    """
    target = target_language or language
    case_id = f"{language.replace('-', '').lower()}-{int(duration_seconds)}s"
    if target != language:
        case_id = f"{case_id}-to-{target.replace('-', '').lower()}"
    if condition:
        case_id = f"{case_id}-{condition}"
    work_dir = work_root / case_id
    work_dir.mkdir(parents=True, exist_ok=True)
    result = CaseResult(case_id=case_id, language=language, duration_seconds=duration_seconds)

    source_wav = work_dir / "source.wav"
    source_video = work_dir / "source.mp4"
    if audio_manifest is not None:
        # Phase 16: a caller may supply the fixture it has already built and checksummed — a continuous,
        # non-repeating recording, for instance — instead of the tiled excerpt this harness builds by default.
        # The manifest is recorded as given, so the case file says exactly what was spoken and where it came from.
        import shutil as _shutil

        _shutil.copyfile(str(audio_manifest["path"]), source_wav)
        audio_meta = dict(audio_manifest)
        audio_meta["path"] = str(source_wav)
    elif condition:
        audio_meta = build_condition_audio(condition, source_wav, duration_seconds)
    else:
        audio_meta = build_source_audio(language, duration_seconds, source_wav)
    video_meta = build_source_video(source_wav, source_video, duration_seconds)

    result.audit["fixture"] = {
        "audio": audio_meta,
        "video": video_meta,
        "thresholds_sha256": None,  # filled by the caller, which owns the thresholds file
        "environment": {
            "asr_provider": os.environ.get("ASR_PROVIDER", ""),
            "tts_provider": os.environ.get("TTS_PROVIDER", ""),
            "commit": os.environ.get("GIT_COMMIT", ""),
        },
    }

    payload = {
        "source_language": language.split("-")[0],
        "target_language": target,
        "voice_id": "default",
        "render_spec": {"profile": "source", "subtitle_mode": "soft", "audio_exports": ()},
        # Phase 15.23: evidence runs carry the watermark so its survival through an encode is measured, not
        # asserted. The payload is a fixed number here so the verification knows what it should read back.
        "watermark": True,
        "watermark_payload": 0x5EED1234,
    }
    context = StageContext(
        job_id=case_id,
        project_id=1,
        workspace_id="00000000-0000-0000-0000-000000000000",
        payload=payload,
        work_dir=work_dir,
    )

    def stage(name: str, function, build) -> dict | None:
        started = time.perf_counter()
        # Memory is a first-class result, not a post-hoc guess: the peak after each stage says where a case
        # spends it, which is the difference between "the pipeline needs 2 GB" and "the measurement did".
        try:
            output = function(context)
        except StageUnavailable as error:
            result.stages[name] = {
                "status": "BLOCKED",
                "reason": str(error),
                "needs": getattr(error, "needs", None),
                "seconds": round(time.perf_counter() - started, 3),
            }
            return None
        except StageFailed as error:
            result.stages[name] = {
                "status": "FAILED",
                "reason": str(error),
                "code": getattr(error, "code", None),
                "seconds": round(time.perf_counter() - started, 3),
            }
            return None
        except Exception as error:
            result.stages[name] = {
                "status": "ERROR",
                "reason": f"{type(error).__name__}: {error}",
                "traceback": traceback.format_exc(limit=4),
                "seconds": round(time.perf_counter() - started, 3),
            }
            return None
        result.stages[name] = {"status": "OK", "seconds": round(time.perf_counter() - started, 3)}
        result.stages[name]["peak_rss_mb"] = round(
            resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1
        )
        context.outputs[name] = output
        if build:
            result.stages[name]["output"] = build(output)
        return output

    # ---------------------------------------------------------------- media
    result.stages["upload"] = {
        "status": "OK",
        "source_path": str(source_video),
        "sha256": digest(source_video),
    }
    context.outputs["upload"] = {"source_path": str(source_video), "sha256": digest(source_video)}

    def build_validate(output):
        return {"duration_seconds": output.get("duration_seconds"), "sha256": output.get("sha256")}

    stage("validate", production.validate, build_validate)

    def build_extract(output):
        return {
            "audio_path": Path(str(output.get("audio_path"))).name,
            "sample_rate": output.get("sample_rate"),
            "duration_seconds": output.get("duration_seconds"),
        }

    stage("extract", production.extract, build_extract)

    # ---------------------------------------------------------------- speech
    asr_output = None
    asr_lang = asr_language(language)
    if asr_lang is not None:
        def build_asr(output):
            return {
                "segment_count": output.get("segment_count"),
                "first_segments": [
                    {key: row[key] for key in ("index", "start_ms", "end_ms", "text")}
                    for row in output.get("segments", [])[:3]
                ],
            }

        asr_output = stage("asr", production.asr, build_asr)
    else:
        result.stages["asr"] = {
            "status": "BLOCKED",
            "engine": asr_engine_label(),
            "reason": (
                f"the configured recogniser ({asr_engine_label()}) cannot decode {language}; set "
                "ASR_PROVIDER=faster_whisper with its weights installed to run this cell"
            ),
        }

    # ---------------------------------------------------------------- translation
    #
    # Phase 14.22: this used to be written by hand. When ASR was unavailable the fixture's own script
    # (`spoken_spans`) was fed forward as the transcript, labelled `scripted_reference`, and the case was
    # reported as an executed end-to-end pass. That is exactly the substitution this phase removes: the
    # acceptance harness must run `production.translate`, or say that it could not.
    if asr_output is None:
        segments = []
        result.stages["translate"] = {
            "status": "BLOCKED",
            "mode": "not_run",
            "stage_executed": False,
            "reason": "the translate stage needs a real transcript: ASR is BLOCKED for this language",
        }
    elif target != language:
        def build_translate(output: dict) -> dict:
            rows = output.get("segments", [])
            return {
                "target_language": output.get("target_language"),
                "segment_count": output.get("segment_count"),
                "first_segments": [
                    {
                        "index": row.get("index"),
                        "start_ms": row.get("start_ms"),
                        "end_ms": row.get("end_ms"),
                        "source_text": row.get("source_text"),
                        "translated_text": row.get("translated_text"),
                    }
                    for row in rows[:3]
                ],
            }

        translated = stage("translate", production.translate, build_translate)
        rows = (translated or {}).get("segments", [])
        segments = [dict(row, translated_text=row.get("translated_text") or "") for row in rows]
        if translated is not None:
            result.stages["translate"].update(
                {"mode": "machine", "stage_executed": True, "source_language": language, "target_language": target}
            )
    else:
        # Same-language case: there is genuinely nothing to translate, and the record says so rather than
        # pretending a provider ran.
        segments = _segments_from_asr(asr_output)
        context.outputs["translate"] = {
            "target_language": target,
            "segment_count": len(segments),
            "segments": segments,
        }
        result.stages["translate"] = {
            "status": "OK",
            "mode": "identity",
            "stage_executed": False,
            "reason": "source language equals target language; nothing was translated",
            "segment_count": len(segments),
        }

    # ---------------------------------------------------------------- synthesis
    # Synthesis speaks what the translate stage produced. If that stage is BLOCKED there is nothing to speak, and
    # speaking the source text instead would be the same substitution in a different place.
    if not segments:
        result.stages["synthesize"] = {
            "status": "BLOCKED",
            "reason": "synthesis needs translated segments; the translate stage produced none",
        }
        for name in ("align", "mix", "render", "verify"):
            result.stages[name] = {"status": "BLOCKED", "reason": "no synthesised audio to place"}
        result.status = _status(result)
        return result

    os.environ.setdefault("TTS_PROVIDER", "kokoro")

    def build_synth(output):
        clips = output.get("clips", [])
        return {"clip_count": output.get("clip_count"), "voice": output.get("voice"), "clips": len(clips)}

    stage("synthesize", production.synthesize, build_synth)

    # ---------------------------------------------------------------- timeline and audio
    def build_align(output):
        return {
            "placements": len(output.get("placements", [])),
            "sample_rate": output.get("sample_rate"),
            "regenerate": len(output.get("regenerate", [])),
            "stats": output.get("stats"),
            "drift": output.get("drift"),
        }

    stage("align", production.align, build_align)

    def build_mix(output):
        return {
            "mastered_path": Path(str(output.get("mastered_path"))).name,
            "sha256": output.get("sha256"),
            "loudness_lufs": output.get("loudness_lufs"),
            "true_peak_dbtp": output.get("true_peak_dbtp"),
            "within_profile": output.get("within_profile"),
            "duration_seconds": output.get("duration_seconds"),
        }

    stage("mix", production.mix, build_mix)

    # ---------------------------------------------------------------- render and verify
    def build_render(output):
        # The delivered file is the point of the stage, so its identity is recorded: a case file that says
        # "render passed" without naming what it produced cannot be checked against a copy of that file.
        video = output.get("video") or {}
        return {
            "decision": output.get("decision"),
            "gates": output.get("gates"),
            "video": {
                "path": str(video.get("path")),
                "bytes": video.get("bytes"),
                "sha256": video.get("sha256"),
            },
            "files": sorted((output.get("files") or {}).keys()),
            "soft_tracks": output.get("soft_tracks"),
            "seconds": output.get("seconds"),
        }

    stage("render", production.render, build_render)

    def build_verify(output):
        # The stage returns `passed`/`gates`/`probe`; reading `verification.gates` (the shape of the render
        # engine's own report) persisted an empty object for every case — the independent re-check was run
        # and then thrown away (Phase 11).
        probe = output.get("probe") or {}
        return {
            "passed": output.get("passed"),
            "gates": output.get("gates") or {},
            "probe": {key: probe.get(key) for key in ("duration_seconds", "width", "height", "audio_streams")},
        }

    stage("verify", production.verify, build_verify)

    # ---------------------------------------------------------------- measurements
    result.metrics = _measure(result, context, language, audio_meta, source_video, work_dir, segments)
    result.audit["peak_rss_mb"] = _rss_mb()
    result.status = _status(result)
    if not keep_media:
        for path in work_dir.glob("*.wav"):
            path.unlink(missing_ok=True)
    return result


def _measure(
    result: CaseResult,
    context: StageContext,
    language: str,
    audio_meta: dict,
    source_video: Path,
    work_dir: Path,
    segments: list[dict],
) -> dict:
    measured: dict = {}

    liked = result.stages.get("asr", {})
    if liked.get("status") == "OK":
        reference = audio_meta["reference_transcript"]
        hypothesis = " ".join(row["text"] for row in context.output("asr").get("segments", []))
        scored_reference, scored_hypothesis, script_note = _score_in_common_script(
            language, reference, hypothesis
        )
        spoken_reference = qa_metrics.spoken_form(scored_reference, language=language.split("-")[0])
        spoken_hypothesis = qa_metrics.spoken_form(scored_hypothesis, language=language.split("-")[0])
        written = qa_metrics.lexical_scores(scored_reference, scored_hypothesis, language=language)
        measured["asr"] = {
            "status": "MEASURED",
            "engine": asr_engine_label(),
            "language_requested": asr_language(language),
            **qa_metrics.lexical_scores(spoken_reference, spoken_hypothesis, language=language),
            # Kept so the report can show both: the written-form score is what a reader sees, the spoken-form
            # score is what the engine did. Phase 15 changed the *primary* metric to spoken form because the
            # written one charged a correct number reading as four insertions.
            "written_form": {"wer": written.get("wer"), "cer": written.get("cer")},
            "scoring_form": "spoken",
            "preservation": qa_metrics.name_and_number_preservation(scored_reference, scored_hypothesis),
        }
        if script_note:
            measured["asr"]["script_normalisation"] = script_note
        measured["asr"]["preservation"]["status"] = (
            "MEASURED"
            if measured["asr"]["preservation"]["numbers_in_reference"]
            or measured["asr"]["preservation"]["names_in_reference"]
            else "NOT_APPLICABLE"
        )
    else:
        measured["asr"] = {"status": "BLOCKED", "reason": liked.get("reason")}

    translate = result.stages.get("translate", {})
    if translate.get("mode") == "identity":
        measured["translation"] = {
            "status": "NOT_APPLICABLE",
            "reason": "source language equals target language; nothing was translated",
        }
    elif translate.get("mode") == "machine" and translate.get("status") == "OK":
        rows = context.output("translate").get("segments", [])
        measured["translation"] = {
            "status": "EXECUTED",
            "engine": translate.get("engine") or _translation_engine(context),
            "source_language": translate.get("source_language"),
            "target_language": translate.get("target_language"),
            "segments": len(rows),
            "characters_in": sum(len(str(row.get("source_text") or "")) for row in rows),
            "characters_out": sum(len(str(row.get("translated_text") or "")) for row in rows),
            "empty_translations": sum(1 for row in rows if not str(row.get("translated_text") or "").strip()),
            # Reference-free quality signals from the Phase 04 engine, carried through unchanged.
            "quality": _translation_quality(context, rows),
        }
    else:
        measured["translation"] = {"status": "BLOCKED", "reason": translate.get("reason")}

    synth = context.output("synthesize").get("clips", [])
    if result.stages.get("synthesize", {}).get("status") == "OK":
        clip_rates = []
        total_seconds = 0.0
        for clip in synth:
            from .fixtures import read_wav

            samples, rate = read_wav(Path(str(clip["path"])))
            clip_rates.append(rate)
            total_seconds += samples.size / rate
        measured["synthesis"] = {
            "status": "MEASURED",
            "clips": len(synth),
            "speech_seconds": round(total_seconds, 3),
            "sample_rates": sorted(set(clip_rates)),
            "characters": sum(len(str(row.get("translated_text") or "")) for row in segments),
        }
        if language in ASR_LANGUAGES:
            # Lexical accuracy of the *rendered* speech: decode the dub and compare to the script.
            from ..asr.providers.audio_io import read_samples
            from ..asr.transcribe import transcribe_file

            joined = work_dir / "dub_only.wav"
            import numpy as np

            from ..media.extract import write_wav

            buffers = []
            rate = 24000
            for clip in synth:
                samples, rate = read_samples(Path(str(clip["path"])))
                buffers.append(samples)
                buffers.append(np.zeros(int(0.15 * rate), dtype=samples.dtype))
            from ..audio.spectral import resample

            clip_audio = np.concatenate(buffers)
            if rate != 16000:
                # The recogniser is a 16 kHz model and refuses other rates; resampling here is the same
                # step the ingester performs for a real job, not a shortcut around it.
                clip_audio = resample(clip_audio, rate, 16000)
                rate = 16000
            write_wav(joined, clip_audio, rate)
            recogniser, engine_label, fallback = _rerecogniser()
            report = transcribe_file(joined, recogniser, language="en")
            script = " ".join(str(row.get("translated_text") or "") for row in segments)
            heard = report.result.text
            measured["synthesis"]["lexical"] = {
                "status": "MEASURED",
                "engine": f"{engine_label} on the rendered dub",
                **qa_metrics.lexical_scores(script, heard, language="en"),
                "preservation": qa_metrics.name_and_number_preservation(script, heard),
            }
            if fallback:
                measured["synthesis"]["lexical"]["fallback_reason"] = fallback
        else:
            measured["synthesis"]["lexical"] = {
                "status": "BLOCKED",
                "reason": (
                    "no recogniser for this language; re-recognising English over it would be a false "
                    "measurement"
                ),
            }
    else:
        status = result.stages.get("synthesize", {}).get("status", "BLOCKED")
        measured["synthesis"] = {"status": status, "reason": result.stages.get("synthesize", {}).get("reason")}

    align = context.output("align")
    if align.get("placements"):
        measured["alignment"] = {
            "status": "MEASURED",
            "error": qa_metrics.alignment_error(align["placements"]),
            "drift": qa_metrics.drift(align.get("drift")),
            "stretched": sum(1 for row in align["placements"] if row.get("action") == "stretched"),
            "regenerate": len(align.get("regenerate", [])),
        }
        measured["timing"] = qa_metrics.segment_timing(align["placements"])
    else:
        measured["alignment"] = {"status": result.stages.get("align", {}).get("status", "BLOCKED")}

    mix = context.output("mix")
    if mix.get("mastered_path"):
        measured["audio"] = {
            "status": "MEASURED",
            **qa_metrics.audio_levels(Path(str(mix["mastered_path"]))),
            # Phase 15.16/15.18: what the cleanup stage found and what the delivered file still carries,
            # plus the spectral picture so "it sounds dull" can be argued with numbers.
            "cleanup": mix.get("cleanup"),
            "clicks_in_delivery": mix.get("clicks_in_delivery"),
            **{"spectral": qa_metrics.spectral_summary(Path(str(mix["mastered_path"])))},
        }
        clicks = (mix.get("clicks_in_delivery") or {}).get("per_minute")
        measured["audio"]["clicks_per_minute"] = clicks
        align_output = context.output("align") if "align" in context.outputs else {}
        placements = align_output.get("placements", [])
        # A *defective* segment is one whose delivered audio is wrong, not one that had to be edited: a take
        # whose tail was trimmed by a few tens of milliseconds is a normal cut, a take that lost a fifth of a
        # second of speech is not, and a take with a click in it never was acceptable. Each take is measured,
        # because a defect that only shows up after mixing is no longer attributable to a segment.
        truncated = [
            row for row in placements if set(row.get("flags") or ()) & {"speech_truncated", "translation_too_long"}
        ]
        about_to_mix = context.output("synthesize") if "synthesize" in context.outputs else {}
        from .fixtures import read_wav
        clicky = []
        for clip in about_to_mix.get("clips", []) or []:
            path = Path(str(clip.get("path") or ""))
            if not path.exists():
                continue
            samples, rate = read_wav(path)
            if qa_metrics.audio_clicks(samples, rate) > 0:
                clicky.append(clip.get("index"))
        measured["audio"]["defective_segments"] = (
            len(align_output.get("regenerate", [])) + len(truncated) + len(clicky)
        )
        if clicky:
            measured["audio"]["defective_clip_indices"] = clicky
        mix_stats = (mix.get("mix") or {}).get("ducking") or {}
        if mix_stats.get("ducking"):
            measured["audio"]["ducking"] = mix_stats
            measured["audio"]["ducking_depth_db"] = abs(float(mix_stats.get("min_gain_db") or 0.0))
        measured["separation"] = _measure_separation(Path(str(mix["mastered_path"])))
        measured["watermark"] = _measure_watermark(
            context, source_audio=Path(str(context.output("extract")["audio_path"])), work_dir=work_dir
        )
    else:
        measured["audio"] = {"status": result.stages.get("mix", {}).get("status", "BLOCKED")}

    render = context.output("render")
    if render.get("video"):
        video = Path(str(render["video"]["path"]))
        gates = render.get("gates") or {}
        measured["render"] = {
            "status": "MEASURED",
            # The render stage already reduces its gates to booleans; `verify` re-runs them and keeps detail.
            "gates": {
                name: (gate.get("passed") if isinstance(gate, dict) else bool(gate))
                for name, gate in gates.items()
            },
            "container_duration": probe_duration(video),
            "video_sha256": digest(video),
            "bytes": video.stat().st_size,
        }
    else:
        measured["render"] = {
            "status": result.stages.get("render", {}).get("status", "BLOCKED"),
            "reason": result.stages.get("render", {}).get("reason"),
        }

    measured["source"] = {
        "status": "MEASURED",
        "container_duration": probe_duration(source_video),
        "audio_seconds": audio_meta["actual_seconds"],
        "expected_seconds": audio_meta["requested_seconds"],
    }

    measured["speaker_consistency"] = {
        "status": "MEASURED",
        **qa_metrics.speaker_consistency(segments),
    }
    # Phase 11 only asked whether the dub invented a label, which cannot fail when the classifier answers
    # "one speaker" for a two-voice recording. This scores the attribution itself against the fixture's spans.
    measured["speakers"] = qa_metrics.speaker_attribution(
        segments, audio_meta.get("speaker_spans") or audio_meta.get("spoken_spans")
    )
    clips = context.output("synthesize").get("clips", []) if "synthesize" in context.outputs else []
    labelled = [
        (str(clip.get("speaker") or "SPK_1"), str(clip.get("voice") or "")) for clip in clips if clip.get("voice")
    ]
    voices = sorted({voice for _label, voice in labelled})
    measured["speakers"]["labels_in_dub"] = sorted({label for label, _voice in labelled})
    measured["speakers"]["voices_in_dub"] = voices
    if labelled:
        # One voice per speaker, checked per speaker rather than by counting distinct values: two labels sharing
        # one voice is the Phase 11 defect, and one label using two voices is the long-form defect (15.12).
        per_label: dict[str, dict[str, int]] = {}
        for label, voice in labelled:
            bucket = per_label.setdefault(label, {})
            bucket[voice] = bucket.get(voice, 0) + 1
        purity = sum(max(bucket.values()) / sum(bucket.values()) for bucket in per_label.values()) / len(per_label)
        measured["speakers"]["voice_purity"] = round(purity, 4)
        measured["speakers"]["voice_by_speaker"] = {
            label: max(bucket, key=bucket.get) for label, bucket in per_label.items()
        }
    else:
        measured["speakers"]["voice_purity"] = None

    # "Invented" is relative: a second label in a two-voice programme is correct, a second label in a
    # single-voice one is a hallucination. The fixture says how many speakers there really are.
    reference_counts = measured["speakers"].get("reference_speakers")
    expected = len(reference_counts) if reference_counts else int(audio_meta.get("source_speakers") or 1)
    detected = len(measured["speakers"]["labels_in_dub"]) or 1
    measured["speakers"]["invented_speakers"] = max(0, detected - expected)
    measured["speakers"]["expected_speakers"] = expected

    elapsed = sum(
        float(entry.get("seconds") or 0.0) for entry in result.stages.values() if isinstance(entry, dict)
    )
    sourced = audio_meta["actual_seconds"] / 60.0
    measured["operation"] = {
        "status": "MEASURED",
        "latency_seconds": round(elapsed, 3),
        "real_time_factor": round(elapsed / audio_meta["actual_seconds"], 3) if audio_meta["actual_seconds"] else None,
        "cost_usd_per_minute": LOCAL_COST_PER_MINUTE,
        "cost_note": "local Kokoro synthesis and local PocketSphinx recognition; nothing metered, so 0.00",
        "dubbed_minutes": round(sourced, 3),
    }
    return measured


def _measure_separation(mastered: Path) -> dict:
    """SDR of the separation engine on this programme's own speech, against a known bed.

    These fixtures are speech only, so there is nothing real to separate: the mixture is built here from the
    delivered dub plus a deterministic chordal bed, which is stated in the result rather than implied. What is
    measured is real — the engine is handed a mixture whose speech stem it has never seen and is scored against
    it — and the alternative, reporting the separation gate as unmeasurable, would leave 15.13 unevidenced.
    """
    import numpy as np

    from ..audio import separate
    from ..audio.spectral import as_mono
    from . import metrics as scoring

    samples, rate = scoring.decode_audio(mastered)
    speech = as_mono(samples)
    if speech.size < rate:
        return {"status": "BLOCKED", "reason": "the delivered programme is too short to separate"}
    time_axis = np.arange(speech.size) / rate
    bed = (
        0.12 * np.sin(2 * np.pi * 220.0 * time_axis)
        + 0.08 * np.sin(2 * np.pi * 277.0 * time_axis)
        + 0.06 * np.sin(2 * np.pi * 330.0 * time_axis)
    )
    mixture = speech + bed
    started = time.perf_counter()
    result = separate.separate(mixture, rate)
    elapsed = time.perf_counter() - started
    score = separate.separation_score(result.dialogue, speech)
    return {
        "status": "MEASURED",
        "sdr_db": score["sdr_db"],
        "gain": score["gain"],
        "provider": result.provider,
        "seconds": round(elapsed, 2),
        "artifacts": result.artifacts,
        "mixture": "synthetic chordal bed (220/277/330 Hz) added to this programme's delivered dub; "
        "the delivered dub is the reference speech stem",
    }


def _measure_watermark(context: StageContext, *, source_audio: Path, work_dir: Path) -> dict:
    """Did the mark survive the delivery chain, and does unmarked audio stay unmarked?

    The mark is verified on an AAC encode at the registered bitrate rather than on the WAV it was written into:
    a watermark that only exists in the master is a claim about a file nobody receives. The false-positive rate
    comes from the same detector run over the *source* recording, which carries no mark.
    """
    from ..audio import master as mastering
    from ..audio import watermark as marking
    from . import metrics as scoring

    request = context.payload.get("watermark")
    mixed = context.output("mix") if "mix" in context.outputs else {}
    report = (mixed or {}).get("watermark") or {}
    if not request or not report.get("embedded"):
        return {
            "status": "NOT_APPLICABLE",
            "reason": "this run requested no watermark" if not request else report.get("note") or "not embedded",
        }
    expected = int(context.payload.get("watermark_payload") or 0)
    key = str(context.payload.get("watermark_key") or "dubverse-watermark-v1").encode()
    encoded = work_dir / "watermark-qc.m4a"
    samples, rate = scoring.decode_audio(Path(str(mixed["mastered_path"])))
    mastering.export(samples, encoded, rate, fmt="m4a", bit_rate=128_000)
    recovered_samples, recovered_rate = scoring.decode_audio(encoded)
    found = marking.detect(recovered_samples, recovered_rate, key=key)
    comparison = marking.compare(expected, found)
    control_samples, control_rate = scoring.decode_audio(source_audio)
    control = marking.detect(control_samples, control_rate, key=key)
    return {
        "status": "MEASURED",
        "algorithm": report.get("algorithm"),
        "payload_hex": report.get("payload_hex"),
        "bit_accuracy": comparison["bit_accuracy"],
        "bits": comparison["bits"],
        "bits_correct": comparison["bits_correct"],
        "payload_match": comparison["payload_match"],
        "false_positive_rate": 1.0 if control.detected else 0.0,
        "control_confidence": round(control.confidence, 3),
        "encode": {"codec": "aac", "bit_rate": 128_000, "sample_rate": recovered_rate},
        "detection": found.as_dict(),
    }


def _score_in_common_script(language: str, reference: str, hypothesis: str) -> tuple[str, str, str | None]:
    """Put a reference and a hypothesis in one script before scoring them.

    `hi-Latn` is romanised Hindi, but the recogniser is asked for `hi` and answers in Devanagari — the same
    words in a different script. Scoring one against the other without converting first reports a total
    failure that says nothing about the audio, so the hypothesis is transliterated and the case records that
    it was. Every other language is scored as produced.
    """
    if language != "hi-Latn":
        return reference, hypothesis, None
    try:
        from ..mt.transliterate import to_hinglish

        converted = to_hinglish(hypothesis)
    except Exception as error:
        return reference, hypothesis, f"transliteration unavailable ({error}); scored as produced"
    return reference, converted, "hypothesis transliterated Devanagari to Latin before scoring"


def _translation_engine(context: StageContext) -> str:
    """The name the provider actually reports, not the one the environment asked for."""
    from ..config import load_config

    return load_config().providers.get("mt", "") or "unconfigured"


def _translation_quality(context: StageContext, rows: list[dict]) -> dict:
    """Carry the engine's own flags into the case record.

    `TranslationAdapter.last_outcome` holds the per-segment `qa` findings (language, entities, length, glossary)
    from `mt.pipeline`. Reporting them is the difference between "a provider returned text" and "the text passed
    the checks this repository says it runs".
    """
    from ..adapters import TranslationAdapter, resolve_adapters
    from ..config import load_config

    try:
        adapters = resolve_adapters(load_config())
    except Exception as error:  # pragma: no cover - configuration errors are reported, not raised
        return {"status": "UNKNOWN", "reason": f"{type(error).__name__}: {error}"}
    adapter = adapters.mt
    outcome = getattr(adapter, "last_outcome", None)
    if outcome is None or not isinstance(adapter, TranslationAdapter):
        return {"status": "NOT_REPORTED", "reason": "the adapter exposed no quality outcome for this run"}
    segments = getattr(outcome, "segments", [])
    flagged = [item for item in segments if getattr(item, "status", "") == "flagged"]
    return {
        "status": "REPORTED",
        "provider": getattr(adapter, "name", None),
        "model": getattr(adapter, "model", None),
        "segments": len(segments),
        "flagged": len(flagged),
        "flags": sorted({flag for item in flagged for flag in getattr(item, "flags", []) or []}),
        "candidates": len(rows),
    }


def _status(result: CaseResult) -> str:
    statuses = {entry.get("status") for entry in result.stages.values() if isinstance(entry, dict)}
    if "ERROR" in statuses or "FAILED" in statuses:
        return "FAILED"
    if "BLOCKED" in statuses:
        return "PARTIAL"
    return "COMPLETE"


def evaluate(result: CaseResult, thresholds: dict) -> dict:
    """Apply the pre-registered thresholds. A blocked metric is never a pass."""
    verdicts: dict = {}
    limits = thresholds["metrics"]
    for name, limit in limits.items():
        limit = resolve_limit(limit, result.language)
        if name == "real_time_factor_ja" and result.language != "ja":
            verdicts[name] = {
                "verdict": "NOT_APPLICABLE",
                "threshold": limit,
                "reason": "the Japanese real-time factor is only meaningful on a Japanese case",
            }
            continue
        value = _metric_value(result.metrics, name)
        if value is None:
            preservation = result.metrics.get("asr", {}).get("preservation", {})
            if name in {"number_recall", "name_recall"} and preservation.get("status") == "NOT_APPLICABLE":
                verdicts[name] = {
                    "verdict": "NOT_APPLICABLE",
                    "threshold": limit,
                    "reason": "the reference transcript contains no numbers/names to preserve",
                }
            else:
                verdicts[name] = {
                    "verdict": "BLOCKED",
                    "threshold": limit,
                    "reason": _blocked_reason(result.metrics, name),
                }
            continue
        verdicts[name] = _judge(name, value, limit)
    result.metrics["verdicts"] = verdicts
    states = [row["verdict"] for row in verdicts.values()]
    result.metrics["overall"] = (
        "FAIL"
        if "FAIL" in states
        else "PARTIAL"
        if "BLOCKED" in states
        else "PASS"
    )
    return verdicts


def resolve_limit(limit: dict, language: str) -> dict:
    """Pick the threshold that applies to this language, keeping the rationale attached.

    The brief asks for language-appropriate thresholds; a single English ceiling would either pass a bad
    Japanese transcript or fail a good Hindi one. The per-language value replaces the generic one and the
    `language` key records which branch was used, so a verdict can always be traced back to a number.
    """
    by_language = (limit or {}).get("by_language")
    if not by_language:
        return limit
    key = language if language in by_language else language.split("-")[0]
    if key not in by_language:
        return limit
    resolved = {k: v for k, v in limit.items() if k != "by_language"}
    value = by_language[key]
    if "max" in resolved or set(resolved) <= {"source", "language"}:
        resolved["max"] = value
    else:
        resolved["min"] = value
    resolved["language"] = key
    return resolved


def _blocked_reason(metrics: dict, name: str) -> str:
    """Why a metric has no number, in the product's own words rather than "n/a"."""
    for group in (
        "asr",
        "translation",
        "synthesis",
        "alignment",
        "audio",
        "render",
        "speaker_consistency",
        "operation",
    ):
        reason = (metrics.get(group) or {}).get("reason")
        if reason:
            return str(reason)
    return "the run produced no measurement for this metric (see the stage records in this file)"


def _metric_value(metrics: dict, name: str):
    paths = {
        "cost_usd_per_minute": ("operation", "cost_usd_per_minute"),
        "wer": ("asr", "wer"),
        "cer": ("asr", "cer"),
        "number_recall": ("asr", "preservation", "number_recall"),
        "name_recall": ("asr", "preservation", "name_recall"),
        "tts_lexical_cer": ("synthesis", "lexical", "cer"),
        "alignment_mean_error_ms": ("alignment", "error", "mean_ms"),
        "max_drift_ms": ("alignment", "drift", "max_abs_drift_ms"),
        "integrated_lufs": ("audio", "integrated_lufs"),
        "true_peak_dbtp": ("audio", "true_peak_dbtp"),
        "clipped_samples": ("audio", "clipped_samples"),
        "video_duration_delta_seconds": ("render", "container_duration", "seconds"),
        "real_time_factor": ("operation", "real_time_factor"),
        "real_time_factor_ja": ("operation", "real_time_factor"),
        "segment_duration_error_ms_median": ("timing", "duration_error_ms_median"),
        "segment_duration_error_ms_p95": ("timing", "duration_error_ms_p95"),
        "worst_stretch_ratio": ("timing", "worst_stretch_ratio"),
        "stretched_beyond_bound": ("timing", "stretched_beyond_bound"),
        "speaker_attribution_accuracy": ("speakers", "accuracy"),
        "invented_speakers": ("speakers", "invented_speakers"),
        "voice_purity": ("speakers", "voice_purity"),
        "clicks_per_minute": ("audio", "clicks_per_minute"),
        "defective_segments": ("audio", "defective_segments"),
        "watermark_bit_accuracy": ("watermark", "bit_accuracy"),
        "watermark_false_positive_rate": ("watermark", "false_positive_rate"),
        "separation_sdr_db": ("separation", "sdr_db"),
        "ducking_depth_db": ("audio", "ducking_depth_db"),
    }
    path = paths.get(name)
    if not path:
        return None
    node = metrics
    for key in path:
        if not isinstance(node, dict) or key not in node:
            return None
        node = node[key]
    return node


def _judge(name: str, value, limit: dict) -> dict:
    if name == "video_duration_delta_seconds":
        # Computed downstream against the expected duration; handled by `evaluate_duration`.
        return {"verdict": "BLOCKED", "threshold": limit}
    if "target" in limit:
        tolerance = limit.get("tolerance", 0.0)
        ok = abs(float(value) - float(limit["target"])) <= tolerance
        return {"verdict": "PASS" if ok else "FAIL", "value": value, "threshold": limit}
    if "max" in limit:
        ok = value <= limit["max"] + limit.get("tolerance", 0.0)
    elif "min" in limit:
        ok = value >= limit["min"] - limit.get("tolerance", 0.0)
    else:
        ok = True
    return {"verdict": "PASS" if ok else "FAIL", "value": value, "threshold": limit}


def evaluate_duration(result: CaseResult, thresholds: dict) -> None:
    """The video must be as long as the source; measured after the render."""
    limit = thresholds["metrics"]["video_duration_delta_seconds"]
    render = result.metrics.get("render", {})
    source = result.metrics.get("source", {})
    got = (render.get("container_duration") or {}).get("seconds")
    want = (source.get("container_duration") or {}).get("seconds")
    if got is None or want is None:
        result.metrics["verdicts"]["video_duration_delta_seconds"] = {"verdict": "BLOCKED", "threshold": limit}
        return
    delta = abs(float(got) - float(want))
    result.metrics["verdicts"]["video_duration_delta_seconds"] = {
        "verdict": "PASS" if delta <= limit["max"] else "FAIL",
        "value": round(delta, 3),
        "threshold": limit,
    }
    # `evaluate` ran before this measurement existed, so the overall verdict is recomputed here rather
    # than left saying PARTIAL for a metric that has since been measured.
    states = [row["verdict"] for row in result.metrics["verdicts"].values()]
    result.metrics["overall"] = (
        "FAIL" if "FAIL" in states else "PARTIAL" if "BLOCKED" in states else "PASS"
    )


def persist(result: CaseResult, path: Path) -> Path:
    return write_json(path, result.as_dict())
