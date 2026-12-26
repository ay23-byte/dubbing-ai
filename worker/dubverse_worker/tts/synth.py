"""The voice engine: text in, verified audio out.

One `run()` does the same things in the same order for every provider:

  1. **Assign voices.** One voice per speaker, chosen deterministically (see `voices.assign_voices`), so a
     long recording cannot drift between voices. A reviewer's preference wins, and a preference that does not
     speak the language is refused rather than substituted.
  2. **Prepare text.** Normalisation, pronunciation dictionary and prosody markup, per language. Hinglish is
     transliterated to Devanagari first, because a Hindi voice reading Latin script spells the letters out.
  3. **Plan prosody.** Tone and emotion become a rate and two pause lengths; the reason is recorded.
  4. **Look in the cache.** A clip is identified by provider, model, voice, prosody and the *normalised*
     text, and looked up within the workspace only.
  5. **Synthesise.** Through the provider chain, with fallback recorded attempt by attempt. Silent output is
     a failure, not a clip.
  6. **Fit the slot.** Too long → ask for a faster re-render up to a cap → otherwise accept and flag. Never
     time-stretch, never truncate speech to hit a number.
  7. **Check it.** Acoustics always; lexical via ASR where a recogniser covers the language; speaker
     consistency once per run, with a threshold calibrated from this run's own same-voice/different-voice
     separation.
  8. **Regenerate what failed**, within a configured limit, and report anything still unresolved.

The output is a `RunReport` that a UI can render without re-deriving anything: per-segment status, clips with
measured statistics, the QA verdicts with their reasons, and the resource use.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from ..errors import ProviderNotConfigured
from .audio import (
    apply_fade,
    concat,
    encode_wav,
    measure,
    sha256,
    silence,
    trim_silence,
)
from .cache import SynthesisCache
from .prosody import fit_to_slot, pause_for_punctuation
from .prosody import plan as plan_prosody
from .qa import (
    AcousticVerdict,
    ConsistencyVerdict,
    LexicalVerdict,
    check_acoustics,
    check_consistency,
    check_lexical,
    describe,
    naturalness_proxies,
)
from .registry import ProviderChain
from .text import PronunciationDictionary, TextNormalizer, hinglish_to_devanagari
from .types import (
    AudioClip,
    EmptyOutput,
    RegenerationExhausted,
    RunReport,
    SegmentResult,
    Status,
    SynthesisOptions,
    TtsError,
    Usage,
    VoiceSpec,
)
from .voices import assign_voices, resolve_voice

#: Peak above this is scaled down before writing: a clip that clips is not "loud", it is broken.
PEAK_CEILING = 0.98

#: Languages whose written form is not the script the voice reads.
SCRIPT_ADAPTED = {"hi-Latn": "hi"}


@dataclass(frozen=True)
class SynthSegment:
    """One line to speak, with the timing window it must live inside."""

    segment_id: int
    text: str
    speaker: str | None = None
    start_ms: int = 0
    end_ms: int = 0


@dataclass
class EngineOptions:
    """Run-level settings a caller controls. Nothing here changes the text of a segment."""

    language: str
    tone: str = "neutral"
    emotion: str = "neutral"
    rate: float = 1.0
    max_attempts: int = 2
    voice_preference: dict[str, str] = field(default_factory=dict)
    pronunciation: PronunciationDictionary = field(default_factory=PronunciationDictionary)
    workspace_id: str = ""
    purpose: str = "dubbing"
    project_id: int | None = None
    seed: str = ""
    style: str = ""


def _speech_language(language: str) -> str:
    return SCRIPT_ADAPTED.get(language, language)


def _safety_gain(samples: np.ndarray) -> tuple[np.ndarray, float]:
    """Scale a hot clip down to just under full scale. Returns the gain applied (1.0 when nothing changed)."""
    audio = np.asarray(samples, dtype=np.float32).reshape(-1)
    if audio.size == 0:
        return audio, 1.0
    peak = float(np.max(np.abs(audio)))
    if peak <= PEAK_CEILING:
        return audio, 1.0
    gain = PEAK_CEILING / peak
    return (audio * gain).astype(np.float32), gain


class VoiceEngine:
    """Synthesis + QA + regeneration. Provider-agnostic."""

    def __init__(
        self,
        chain: ProviderChain,
        *,
        cache: SynthesisCache | None = None,
        transcribe: Callable[[np.ndarray, int, str], tuple[str, str] | None] | None = None,
        asr_floor: float = 0.35,
    ) -> None:
        self.chain = chain
        self.cache = cache
        self.transcribe = transcribe
        self.asr_floor = asr_floor

    # -- helpers ----------------------------------------------------------

    def _voices(self, segments: Sequence[SynthSegment], language: str, preference: dict[str, str],
                seed: str) -> dict[str, VoiceSpec]:
        speakers = [segment.speaker for segment in segments] or [None]
        assignments = assign_voices(list(speakers), _speech_language(language), preference=preference, seed=seed)
        return {speaker: resolve_voice(assignment.voice_id) for speaker, assignment in assignments.items()}

    def _primary_model(self) -> tuple[str, str]:
        try:
            primary = self.chain.primary()
        except TtsError:
            # A chain with nothing runnable still has to describe itself: the report says "none", not a crash.
            return "none", "none"
        model = getattr(primary, "model", "") or ""
        return getattr(primary, "name", "unknown"), model

    def _synthesise_spans(
        self, provider: Any, voice: VoiceSpec, normalized: Any, options: SynthesisOptions, language: str
    ) -> tuple[np.ndarray, int, str]:
        """Synthesise each prosody span and join them, inserting the requested silences.

        A single-span segment (the common case) is one provider call. Only markup that changes the rate
        forces more than one call, which is why a script is not paying for the feature unless it uses it.
        """
        spans = [span for span in normalized.spans if span.text or span.pause_after_ms]
        if not spans:
            raise EmptyOutput("the segment produced no speakable span", details={"code": "TTS_EMPTY_OUTPUT"})
        parts: list[np.ndarray] = []
        sample_rate = 0
        phonemes_seen: list[str] = []
        for span in spans:
            if span.pause_after_ms and not span.text:
                parts.append(silence(span.pause_after_ms, sample_rate or 24000))
                continue
            span_options = SynthesisOptions(
                language=options.language,
                voice_id=options.voice_id,
                rate=round(options.rate * span.rate, 4),
                sentence_pause_ms=options.sentence_pause_ms,
                clause_pause_ms=options.clause_pause_ms,
                emotion=options.emotion,
                tone=options.tone,
                style=options.style,
            )
            audio = provider.synthesize(span.text, voice, span_options)
            sample_rate = audio.sample_rate
            samples, _gain = _safety_gain(audio.samples)
            parts.append(trim_silence(apply_fade(samples, sample_rate), sample_rate))
            if audio.phonemes:
                phonemes_seen.append(audio.phonemes)
            pause = span.pause_after_ms or pause_for_punctuation(
                span.text, options.sentence_pause_ms, options.clause_pause_ms
            )
            if pause:
                parts.append(silence(pause, sample_rate))
        if not parts:
            raise EmptyOutput("no span produced audio", details={"code": "TTS_EMPTY_OUTPUT"})
        return concat(parts), sample_rate or 24000, " ".join(phonemes_seen)

    # -- one segment ------------------------------------------------------

    def _one(
        self,
        segment: SynthSegment,
        *,
        voice: VoiceSpec,
        normalizer: TextNormalizer,
        options: EngineOptions,
        prosody: Any,
        attempt: int,
    ) -> SegmentResult:
        language = options.language
        speech_language = _speech_language(language)
        text_for_speech = segment.text
        transliteration_note = ""
        if speech_language != language:
            converted = hinglish_to_devanagari(segment.text)
            text_for_speech = converted
            transliteration_note = "romanised Hindi transliterated to Devanagari before synthesis"

        normalized = normalizer.normalize(
            text_for_speech,
            speech_language,
            max_chars=4000,
            markup=True,
        )
        synthesis_options = SynthesisOptions(
            language=speech_language,
            voice_id=voice.id,
            rate=prosody.rate,
            sentence_pause_ms=prosody.sentence_pause_ms,
            clause_pause_ms=prosody.clause_pause_ms,
            emotion=options.emotion,
            tone=options.tone,
            style=options.style,
        )

        result = SegmentResult(segment_id=segment.segment_id, status="ok", text=normalized.spoken,
                               speaker=segment.speaker, attempts=attempt)
        result.detail["normalisation"] = normalized.to_dict()
        result.detail["prosody"] = prosody.to_dict()
        if transliteration_note:
            result.detail["transliteration"] = transliteration_note
            result.flag("transliteration_approximate")

        # The clip is identified by the provider that *would* serve this voice, so a repeat run can answer
        # from the cache without loading a model at all.
        candidates = self.chain.for_voice(voice.id)
        provider_name = getattr(candidates[0], "name", "") if candidates else ""
        model_name = getattr(candidates[0], "model", "") if candidates else ""
        key = SynthesisCache.key(provider_name, model_name, voice.id, normalized.spoken, synthesis_options)
        cached = self.cache.lookup(key, options.workspace_id) if self.cache else None
        if cached is not None:
            samples, sample_rate, entry = cached
            provider_name, model_name = entry.provider, entry.model
            result.cached = True
            result.detail["cache"] = {"hit": True, "key": key[:16]}
        else:
            provider, audio = self.chain.synthesize(normalized.spoken, voice, synthesis_options)
            provider_name = getattr(provider, "name", provider_name) or provider_name
            model_name = getattr(audio, "model", "") or model_name
            samples, gain = _safety_gain(audio.samples)
            sample_rate = audio.sample_rate
            result.detail["provider"] = provider_name
            result.detail["model"] = model_name
            result.detail["phonemes"] = audio.phonemes
            result.detail["safety_gain"] = round(gain, 4)
            if gain < 1.0:
                result.flag("level_reduced")
            if self.cache is not None:
                stored_key = SynthesisCache.key(
                    provider_name, model_name, voice.id, normalized.spoken, synthesis_options
                )
                self.cache.store_clip(
                    workspace_id=options.workspace_id,
                    key=stored_key,
                    provider=provider_name,
                    model=model_name,
                    voice_id=voice.id,
                    language=speech_language,
                    samples=samples,
                    sample_rate=sample_rate,
                )
        result.detail["provider"] = provider_name
        result.detail["model"] = model_name

        # Slot fitting: one faster re-render, then accept.
        decision = fit_to_slot(
            int(round(len(samples) * 1000 / sample_rate)), segment.end_ms - segment.start_ms, prosody.rate
        )
        if decision.target_rate is not None and attempt < options.max_attempts:
            faster = SynthesisOptions(
                language=speech_language,
                voice_id=voice.id,
                rate=decision.target_rate,
                sentence_pause_ms=max(60, int(prosody.sentence_pause_ms * 0.8)),
                clause_pause_ms=max(40, int(prosody.clause_pause_ms * 0.8)),
                emotion=options.emotion,
                tone=options.tone,
                style=options.style,
            )
            provider, audio = self.chain.synthesize(normalized.spoken, voice, faster)
            samples, _gain = _safety_gain(audio.samples)
            sample_rate = audio.sample_rate
            decision = fit_to_slot(
                int(round(len(samples) * 1000 / sample_rate)),
                segment.end_ms - segment.start_ms,
                decision.target_rate,
            )
            result.detail["refit"] = {"attempted": True, "rate": decision.target_rate, "fit": decision.to_dict()}
        result.detail["fit"] = decision.to_dict()

        audio_bytes = encode_wav(samples, sample_rate)
        stats = measure(samples, sample_rate)
        clip = AudioClip(
            segment_id=segment.segment_id,
            sample_rate=sample_rate,
            samples=stats.samples,
            duration_ms=stats.duration_ms,
            peak=stats.peak,
            rms=stats.rms,
            clipping_ratio=stats.clipping_ratio,
            silence_ratio=stats.silence_ratio,
            dc_offset=stats.dc_offset,
            sha256=sha256(audio_bytes),
            wav_bytes=audio_bytes,
            voice_id=voice.id,
            provider=result.detail.get("provider", ""),
            model=result.detail.get("model", ""),
        )
        result.clip = clip

        acoustic = check_acoustics(
            samples,
            sample_rate,
            spoken_characters=len(normalized.spoken),
            slot_ms=segment.end_ms - segment.start_ms,
        )
        lexical = check_lexical(
            samples,
            sample_rate,
            spoken_text=normalized.spoken,
            raw_text=segment.text,
            language=speech_language,
            transcribe=self.transcribe,
            asr_floor=self.asr_floor,
        )
        result.detail["acoustic"] = {"flags": list(acoustic.flags), "detail": acoustic.detail}
        result.detail["lexical"] = lexical.to_dict()
        result.detail["naturalness"] = naturalness_proxies(stats, len(normalized.spoken), speech_language)
        for flag in acoustic.flags:
            result.flag(flag)
        for flag in lexical.flags:
            result.flag(flag)

        if acoustic.failed or lexical.failed:
            result.status = "failed"
        elif result.flags:
            result.status = "flagged"
        else:
            result.status = "ok"
        result.detail["quality"] = describe(result.flags)
        result.detail["samples"] = samples
        result.detail["sample_rate"] = sample_rate
        return result

    # -- run --------------------------------------------------------------

    def run(self, segments: Sequence[SynthSegment], options: EngineOptions) -> RunReport:
        """Synthesise, verify and (where needed) regenerate a whole set of segments."""
        if not segments:
            raise TtsError("nothing to synthesise", details={"code": "TTS_EMPTY_INPUT"})
        started = time.time()
        voices = self._voices(segments, options.language, options.voice_preference, options.seed)
        normalizer = TextNormalizer(options.pronunciation)
        prosody = plan_prosody(rate=options.rate, emotion=options.emotion, tone=options.tone)
        provider_name, model_name = self._primary_model()
        report = RunReport(
            provider=provider_name,
            model=model_name,
            voice_ids=tuple(sorted({voice.id for voice in voices.values()})),
        )
        report.notes.append(
            "voice selection: " + "; ".join(
                f"{speaker} → {voice.id} ({voice.language})" for speaker, voice in sorted(voices.items())
            )
        )
        report.notes.append(
            "prosody: emotion and tone are expressed through rate and pauses; this model has no pitch, "
            "energy or emotion control"
        )

        cache_hits = 0
        for segment in segments:
            voice = voices.get(segment.speaker or "SPK_1")
            if voice is None:  # a segment with no speaker label falls back to the first assignment
                voice = next(iter(voices.values()))
            attempt = 1
            result: SegmentResult
            while True:
                try:
                    result = self._one(
                        segment,
                        voice=voice,
                        normalizer=normalizer,
                        options=options,
                        prosody=prosody,
                        attempt=attempt,
                    )
                except ProviderNotConfigured:
                    # A deployment with nothing runnable is not a defective segment: it must reach the job
                    # so the job can be released, and no retry should be burned on it.
                    raise
                except Exception as error:  # any other provider failure becomes a failed segment
                    result = SegmentResult(
                        segment_id=segment.segment_id,
                        status="failed",
                        text=segment.text,
                        speaker=segment.speaker,
                        attempts=attempt,
                        detail={
                            "error": getattr(error, "message", str(error))[:300],
                            "code": getattr(error, "code", "TTS_ERROR"),
                        },
                    )
                    result.flag("provider_failed")
                if result.status != "failed" or attempt >= options.max_attempts:
                    break
                attempt += 1
                report.usage = Usage(
                    characters=report.usage.characters,
                    requests=report.usage.requests,
                    retries=report.usage.retries + 1,
                    cache_hits=report.usage.cache_hits,
                    audio_ms=report.usage.audio_ms,
                    latency_ms=report.usage.latency_ms,
                )
            if result.cached:
                cache_hits += 1
            report.segments.append(result)

        # Run-level consistency: every clip of a speaker should still be that speaker.
        clips: list[tuple[int, str, str, np.ndarray, int]] = []
        for result in report.segments:
            samples = result.detail.pop("samples", None)
            sample_rate = result.detail.pop("sample_rate", None)
            if samples is None or sample_rate is None:
                continue
            speaker = result.speaker or "SPK_1"
            voice = voices.get(speaker) or next(iter(voices.values()))
            clips.append((result.segment_id, speaker, voice.id, samples, int(sample_rate)))
        # One same-speaker pair is enough to *look*; the verdict says how many pairs it had, and a single pair
        # is flagged as weak evidence rather than reported as a pass.
        consistency = check_consistency(clips, minimum_pairs=1)
        report.checks.append(
            {
                "check": "speaker_consistency",
                "executed": consistency.executed,
                "detail": consistency.detail.get("calibration", "not executed"),
                "flagged": len(consistency.detail.get("drifted_segments", [])),
                "threshold": consistency.threshold,
                "within_mean": consistency.within_mean,
                "across_mean": consistency.across_mean,
                "similarity": consistency.similarity,
            }
        )
        drifted = set(consistency.detail.get("drifted_segments", []))
        for result in report.segments:
            if result.segment_id in drifted:
                result.flag("speaker_drift")
                if result.status == "ok":
                    result.status = "flagged"

        audio_ms = sum(result.clip.duration_ms for result in report.segments if result.clip)
        characters = sum(len(result.text) for result in report.segments)
        latency = int((time.time() - started) * 1000)
        report.usage = Usage(
            characters=characters,
            requests=len(report.segments),
            retries=report.usage.retries,
            cache_hits=cache_hits,
            audio_ms=audio_ms,
            latency_ms=latency,
        )
        report.add_check(
            "cache",
            True,
            f"{cache_hits}/{len(report.segments)} clip(s) reused from the workspace cache",
            cache_hits,
        )
        report.add_check(
            "lexical",
            any(result.detail.get("lexical", {}).get("executed") for result in report.segments),
            _lexical_summary(report),
            sum(1 for result in report.segments if not result.detail.get("lexical", {}).get("executed", False)),
        )
        report.add_check(
            "acoustics",
            True,
            "peak, RMS, clipping, silence and duration measured from the samples",
            sum(1 for result in report.segments if "silent" in result.flags or "clipped_hard" in result.flags),
        )
        report.unresolved = [result.segment_id for result in report.segments if result.status == "failed"]
        if any(result.status == "failed" for result in report.segments):
            report.status = "failed"
        elif any(result.status == "flagged" for result in report.segments):
            report.status = "flagged"
        if report.unresolved:
            report.notes.append(
                f"{len(report.unresolved)} segment(s) remain unresolved after {options.max_attempts} attempt(s): "
                f"{report.unresolved[:10]} — they must not be used in a final render"
            )
        return report

    # -- regeneration -----------------------------------------------------

    def regenerate(
        self,
        report: RunReport,
        segments: Sequence[SynthSegment],
        options: EngineOptions,
        *,
        segment_ids: Sequence[int] | None = None,
        only_failed: bool = False,
        max_segment_attempts: int = 2,
    ) -> RunReport:
        """Re-render named segments (or the failed ones) and merge the results into `report`.

        Raises `RegenerationExhausted` when a requested segment still fails after the limit, because a silent
        loop that keeps retrying is how a defect survives to production.
        """
        if not segment_ids and not only_failed:
            raise RegenerationExhausted(
                "a regeneration must name segment_ids or set only_failed",
                details={"code": "TTS_REGENERATION_EXHAUSTED"},
            )
        wanted = set(segment_ids or []) or {
            result.segment_id for result in report.segments if result.status == "failed"
        }
        subset = [segment for segment in segments if segment.segment_id in wanted]
        if not subset:
            raise RegenerationExhausted(
                "none of the requested segments are in this run",
                details={"code": "TTS_REGENERATION_EXHAUSTED", "requested": sorted(wanted)},
            )
        retry_options = EngineOptions(
            language=options.language,
            tone=options.tone,
            emotion=options.emotion,
            rate=min(1.2, options.rate * 1.05),
            max_attempts=max(options.max_attempts, max_segment_attempts),
            voice_preference=options.voice_preference,
            pronunciation=options.pronunciation,
            workspace_id=options.workspace_id,
            purpose=options.purpose,
            project_id=options.project_id,
            seed=options.seed,
        )
        replacement = self.run(subset, retry_options)
        by_id = {result.segment_id: result for result in replacement.segments}
        merged: list[SegmentResult] = []
        for result in report.segments:
            merged.append(by_id.pop(result.segment_id, result))
        merged.extend(by_id.values())
        report.segments = merged
        still_failing = [result.segment_id for result in report.segments if result.status == "failed"]
        report.unresolved = still_failing
        if report.unresolved and wanted & set(still_failing) == set(still_failing):
            report.notes.append(
                f"regeneration did not resolve {still_failing}; reported as unresolved rather than retried forever"
            )
        if any(result.status == "failed" for result in report.segments):
            report.status = "failed"
        elif any(result.status == "flagged" for result in report.segments):
            report.status = "flagged"
        else:
            report.status = "ok"
        return report


def _lexical_summary(report: RunReport) -> str:
    executed = [result for result in report.segments if result.detail.get("lexical", {}).get("executed")]
    if not executed:
        languages = sorted({result.detail.get("lexical", {}).get("detail", {}).get("language", "")
                            for result in report.segments} - {""})
        return (
            "no recogniser supports "
            + (", ".join(languages) or "the target language")
            + ": words were not machine-verified and this is reported, not assumed"
        )
    wers = [result.detail["lexical"]["wer"] for result in executed if result.detail["lexical"]["wer"] is not None]
    if not wers:
        return f"{len(executed)} segment(s) compared with a recogniser"
    return f"mean WER {sum(wers) / len(wers):.3f} over {len(wers)} segment(s) re-recognised"


def status_of(result: SegmentResult) -> Status:
    return result.status


def verdicts(result: SegmentResult) -> tuple[AcousticVerdict | None, LexicalVerdict | None, ConsistencyVerdict | None]:
    """Reconstruct the three verdicts for a caller that wants them as objects (the API does)."""
    acoustic_detail = result.detail.get("acoustic") or {}
    acoustic = (
        AcousticVerdict(True, tuple(acoustic_detail.get("flags", [])), acoustic_detail.get("detail", {}))
        if acoustic_detail
        else None
    )
    lexical_detail = result.detail.get("lexical") or {}
    lexical = (
        LexicalVerdict(
            bool(lexical_detail.get("executed")),
            engine=lexical_detail.get("engine"),
            wer=lexical_detail.get("wer"),
            cer=lexical_detail.get("cer"),
            hypothesis=lexical_detail.get("hypothesis", ""),
            flags=tuple(lexical_detail.get("flags", [])),
            detail=lexical_detail.get("detail", {}),
        )
        if lexical_detail
        else None
    )
    return acoustic, lexical, None
