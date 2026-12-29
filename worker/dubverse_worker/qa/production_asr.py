"""Second-pass local recognition of generated speech before export.

This is separate checkpoint inference, not a claim of algorithmic independence:
both checkpoints are from the Whisper family. Only configured local weights
are accepted. The production worker never downloads models in a job.
"""
from __future__ import annotations

import os
from pathlib import Path

from ..asr.providers.faster_whisper_provider import FasterWhisperProvider
from ..media.extract import read_wav


def required(env=None) -> bool:
    source = os.environ if env is None else env
    return str(source.get("QA_ASR_REQUIRED", "false")).lower() in {"1", "true", "yes"}


def provider(env=None) -> FasterWhisperProvider:
    source = os.environ if env is None else env
    path = str(source.get("QA_ASR_MODEL_PATH") or "")
    model = str(source.get("QA_ASR_MODEL") or "")
    primary = str(source.get("FASTER_WHISPER_MODEL_PATH") or "")
    if not path or not model:
        raise ValueError("QA_ASR_MODEL and QA_ASR_MODEL_PATH must name a local verification checkpoint")
    if primary and Path(primary).resolve() == Path(path).resolve():
        raise ValueError("QA ASR must use a separate checkpoint directory")
    if source.get("ASR_PROVIDER") == "faster_whisper" and model == (source.get("FASTER_WHISPER_MODEL") or "small"):
        raise ValueError("QA ASR must use a different Whisper checkpoint from primary recognition")
    from ..models import verify_whisper_pins

    verify_whisper_pins(Path(path), model)
    engine = FasterWhisperProvider(model_size=model, model_path=path, device="cpu", compute_type="int8")
    ok, detail = engine.available()
    if not ok:
        raise ValueError(detail)
    return engine


def probe(env=None) -> str:
    engine = provider(env)
    return f"second-pass local ASR: {engine.model}"


def verify_clips(segments: list[dict], clips: list[dict], language: str, engine, *, checkpoint=lambda: None) -> dict:
    """Use real decoded audio and the intended normalised words, never a canned transcript."""
    from ..tts.qa import check_lexical
    from ..tts.text import normalize

    if not segments or len(segments) != len(clips):
        raise ValueError("lexical verification requires every translated segment and its audio clip")
    records = []
    for position, (segment, clip) in enumerate(zip(segments, clips, strict=True)):
        checkpoint()
        if clip.get("index") != int(segment.get("index", position)):
            raise ValueError("lexical verification received mismatched clip ordering")
        text = str(segment.get("translated_text") or "").strip()
        if not text:
            raise ValueError("lexical verification received an empty translation")
        path = Path(clip["path"])
        samples, rate = read_wav(path)
        # Whisper uses ISO language codes; region and transliteration qualifiers are not model codes.
        spoken_language = str(clip.get("spoken_as") or language)
        asr_language = spoken_language.split("-")[0]
        intended = str(segment.get("spoken_text") or text)
        if language == "hi-Latn" and spoken_language == "hi" and not segment.get("spoken_text"):
            from ..tts.text import hinglish_to_devanagari

            intended = hinglish_to_devanagari(text)
        spoken = normalize(intended, spoken_language).spoken

        def transcribe(_samples, _rate, _language, path=path, asr_language=asr_language):
            result = engine.transcribe(path, language=asr_language)
            hypothesis = " ".join(part.text for part in result.segments).strip()
            return hypothesis, engine.model

        verdict = check_lexical(
            samples, rate, spoken_text=spoken, raw_text=intended, language=spoken_language, transcribe=transcribe
        )
        records.append({"index": position, **verdict.to_dict(),
                        "passed": verdict.executed and bool(verdict.hypothesis.strip()) and not verdict.failed})
    return {"executed": True, "passed": all(record["passed"] for record in records),
            "engine": engine.model, "segments": records}
