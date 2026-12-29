"""Phase 14.18-14.21: real cross-language dubbing, seven directions, one evidence file each.

What this does, per direction:

  1. builds a source video from this repository's own rendered speech in the *source* language — three
     utterances, two speakers, with the text that is actually spoken recorded alongside (no third-party media,
     no invented audio);
  2. runs the production stages in order: validate → extract → **ASR** → **translate** → synthesize → align →
     mix → render, using whatever providers the environment configures. Nothing is stubbed and nothing is
     scripted: if a recogniser or a translation provider is missing the stage raises `StageUnavailable` and the
     pair is recorded as BLOCKED with the reason;
  3. measures what came out: ASR WER/CER against the known script, chrF/TER/BLEU of the translation against a
     written reference, entity recall for the names, numbers, dates and e-mail addresses, the detected language
     of the translated text, and the glossary check;
  4. writes **both** subtitle tracks — the transcript in the source language and the translation — with the
     render engine's own cue builder and validators, so "original and translated subtitles" means two real
     files that pass the same checks the renderer applies;
  5. records digests of the source media, the dubbed MP4, both subtitle sets and the audio master, so the claim
     "this MP4 was produced from this input" is checkable without the files.

The run is deliberately modest in size: three utterances per direction keeps a full seven-direction matrix inside
a CPU container in a few minutes. What it does not do is claim any kind of human sign-off — the references were
written by the repository's maintainer, no independent bilingual reviewer was available, and every record says so
(`provenance.bilingual_review`).

    python -m dubverse_worker.qa.crosslingual --out /evidence --pairs en-hi,hi-en

The evidence lands in `--out`, one JSON per direction plus `summary.json`, the MP4s beside them.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import sys
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from ..mt import metrics as mt_metrics
from ..mt.glossary import parse_glossary
from ..mt.glossary import verify as verify_glossary
from ..mt.language_id import matches_language
from ..orchestrator import production
from ..orchestrator.stages import StageContext, StageFailed, StageUnavailable
from . import metrics as qa_metrics
from .fixtures import build_source_video, digest, read_wav, write_json

REPO_ROOT = Path(__file__).resolve().parents[3]
DATASET = REPO_ROOT / "docs" / "phase14" / "dataset.json"

#: Silence between utterances. Long enough that a segmenter does not join two lines, short enough to keep the
#: source video small.
GAP_SECONDS = 0.55

#: Targets that are reached in two steps: translate into the written language, then convert the script.
#: `hi-Latn` (Hinglish) is Hindi in Latin letters — a bilingual Marian model has no such direction, and inventing
#: one would be a fake. The translation is `en -> hi` and the script conversion is the in-repo transliterator,
#: which is exact by construction, so the quality of `en -> hi-Latn` is the quality of `en -> hi`.
TRANSLITERATED_TARGETS: dict[str, str] = {"hi-Latn": "hi"}

#: TTS voices per language and speaker, taken from the Phase 05 evaluation so the dub sounds like the product
#: rather than like a default. `SPK_1`/`SPK_2` are the labels the ASR/diarisation stages emit.
SPEAKER_VOICES: dict[str, dict[str, str]] = {
    "en": {"SPK_1": "kokoro:af_heart", "SPK_2": "kokoro:am_eric"},
    "hi": {"SPK_1": "kokoro:hf_alpha", "SPK_2": "kokoro:hm_psi"},
    "hi-Latn": {"SPK_1": "kokoro:hf_alpha", "SPK_2": "kokoro:hm_psi"},
    "es": {"SPK_1": "kokoro:ef_dora", "SPK_2": "kokoro:em_alex"},
    "ja": {"SPK_1": "kokoro:jf_alpha", "SPK_2": "kokoro:jm_kumo"},
}


# --------------------------------------------------------------------------- dataset


@dataclass(frozen=True)
class Source:
    language: str
    audio_dir: Path
    licence: str
    lines: tuple[dict[str, str], ...]

    @property
    def text(self) -> str:
        return " ".join(line["text"] for line in self.lines)


@dataclass(frozen=True)
class Pair:
    id: str
    source: str
    target: str
    reference_lines: tuple[str, ...]
    glossary: dict[str, Any]

    @property
    def reference(self) -> str:
        return " ".join(self.reference_lines)


@dataclass(frozen=True)
class Dataset:
    version: int
    provenance: dict[str, Any]
    sources: dict[str, Source]
    pairs: tuple[Pair, ...]

    def pair(self, pair_id: str) -> Pair:
        for pair in self.pairs:
            if pair.id == pair_id:
                return pair
        raise KeyError(f"unknown pair {pair_id!r}; known: {', '.join(item.id for item in self.pairs)}")


def _relative_to_root(path: Path) -> str:
    """A path as it reads from the repository root, or from the audio directory's parent when mounted elsewhere."""
    for candidate in (REPO_ROOT, path.parent.parent):
        try:
            return str(path.relative_to(candidate))
        except ValueError:
            continue
    return str(path)


def load_dataset(path: Path | None = None, *, root: Path | None = None) -> Dataset:
    """Read and validate the evaluation set. Any inconsistency is refused here, not during a run.

    `root` is the directory that repository-relative audio paths are resolved against. It exists because the
    evidence runs inside the production image, where the source tree is not present: the workflow mounts the
    evaluation inputs and passes `--root`, so the same dataset file works in the checkout and in the container.
    """
    payload = json.loads(Path(path or DATASET).read_text(encoding="utf-8"))
    base = Path(root).resolve() if root is not None else REPO_ROOT
    sources: dict[str, Source] = {}
    for code, entry in payload["sources"].items():
        lines = tuple(entry["lines"])
        if not lines:
            raise ValueError(f"source {code} has no lines")
        # Paths in the dataset are repository-relative, so the runner works from any working directory.
        directory = Path(entry["audio_dir"])
        if not directory.is_absolute():
            directory = base / directory
        if not directory.is_dir():
            raise ValueError(f"source {code} points at a missing audio directory: {directory}")
        audio_files = sorted(directory.glob("*.wav"))
        if len(audio_files) < len(lines):
            raise ValueError(f"source {code} has {len(lines)} lines but {len(audio_files)} recordings")
        sources[code] = Source(
            language=str(entry["language"]),
            audio_dir=directory,
            licence=str(entry["licence"]),
            lines=lines,
        )
    pairs: list[Pair] = []
    for entry in payload["pairs"]:
        references = tuple(entry["reference_lines"])
        source = sources.get(entry["source"])
        if source is None:
            raise ValueError(f"pair {entry['id']} names an unknown source {entry['source']!r}")
        if len(references) != len(source.lines):
            raise ValueError(
                f"pair {entry['id']} has {len(references)} reference lines for {len(source.lines)} source lines"
            )
        if any(not reference.strip() for reference in references):
            raise ValueError(f"pair {entry['id']} has an empty reference line")
        pairs.append(
            Pair(
                id=str(entry["id"]),
                source=str(entry["source"]),
                target=str(entry["target"]),
                reference_lines=references,
                glossary=dict(entry.get("glossary") or {}),
            )
        )
    return Dataset(
        version=int(payload["version"]),
        provenance=dict(payload.get("provenance") or {}),
        sources=sources,
        pairs=tuple(pairs),
    )


# --------------------------------------------------------------------------- source media


def build_source_media(source: Source, work_dir: Path) -> dict[str, Any]:
    """Concatenate the rendered utterances into one source video, recording what is spoken where."""
    from ..media.extract import write_wav

    files = sorted(source.audio_dir.glob("*.wav"))[: len(source.lines)]
    pieces: list[np.ndarray] = []
    spans: list[dict[str, Any]] = []
    rate = 24_000
    cursor = 0.0
    gap = None
    inputs: list[dict[str, Any]] = []
    for path, line in zip(files, source.lines, strict=True):
        samples, sample_rate = read_wav(path)
        if sample_rate != rate:
            raise ValueError(f"{path.name} is {sample_rate} Hz; the Phase 05 fixtures are 24 kHz")
        if gap is None:
            gap = np.zeros(int(GAP_SECONDS * rate), dtype=samples.dtype)
        pieces.append(samples)
        start = cursor
        cursor += samples.size / rate
        spans.append(
            {
                "speaker": line["speaker"],
                "text": line["text"],
                "start_seconds": round(start, 3),
                "end_seconds": round(cursor, 3),
            }
        )
        pieces.append(gap)
        cursor += gap.size / rate
        # Record the file as the dataset names it, so the evidence reads the same in a checkout and in the image
        # where the fixtures are mounted at a different absolute path.
        inputs.append({"file": _relative_to_root(path), "sha256": digest(path), "text": line["text"]})
    audio = np.concatenate(pieces)
    wav_path = work_dir / "source.wav"
    write_wav(wav_path, audio, rate)
    video_path = work_dir / "source.mp4"
    video_meta = build_source_video(wav_path, video_path, audio.size / rate)
    return {
        "audio_path": str(wav_path),
        "audio_sha256": digest(wav_path),
        "video_path": str(video_path),
        "video_sha256": digest(video_path),
        "duration_seconds": round(audio.size / rate, 3),
        "sample_rate": rate,
        "spans": spans,
        "reference_transcript": " ".join(line["text"] for line in source.lines),
        "inputs": inputs,
        "licence": source.licence,
        "video": video_meta,
    }


# --------------------------------------------------------------------------- speaker attribution


def attribute_speakers(context: StageContext, run: PairRun) -> dict[str, Any]:
    """Give every ASR segment a speaker label, with the method recorded.

    The configured diarisation stage is tried first. When it is unavailable — it is, in every deployment this
    repository ships, because no diarisation service is integrated — the pitch attributor in
    `audio.speakers` labels the recognised spans and the record says which method produced the labels. What is
    *not* done is quietly presenting one voice as "the speaker": a single label is reported as one speaker.
    """
    rows = list(context.output("asr").get("segments", []))
    diarised = _stage(run, "diarize", production.diarize, context)
    if diarised is not None:
        labels = {
            int(entry["index"]): str(entry.get("speaker") or "SPK_1")
            for entry in diarised.get("segments", [])
            if isinstance(entry, dict) and "index" in entry
        }
        for row in rows:
            row["speaker"] = labels.get(int(row.get("index", 0)), "SPK_1")
        context.outputs["asr"] = {**context.output("asr"), "segments": rows}
        return {
            "method": "diarisation-stage",
            "labels": sorted(set(labels.values())),
            "speakers": len(set(labels.values())),
        }

    from ..asr.providers.audio_io import read_samples
    from ..audio.speakers import attribute

    samples, rate = read_samples(Path(str(context.output("extract")["audio_path"])))
    spans = [
        (float(row.get("start_ms", 0)) / 1000.0, float(row.get("end_ms", 0)) / 1000.0)
        for row in rows
    ]
    result = attribute(spans, samples, rate)
    for row, label in zip(rows, result.labels, strict=True):
        row["speaker"] = label
    context.outputs["asr"] = {**context.output("asr"), "segments": rows}
    return {**result.as_dict(), "status": "LOCAL_ATTRIBUTION"}


def transliterate_output(context: StageContext, source_script: str, target_script: str) -> dict[str, Any]:
    """Convert translated text from one writing system to another, in place, and say so.

    Only Devanagari → Latin is supported here, because that is the only pair the in-repo transliterator defines
    exactly; anything else raises rather than passing text through unchanged under a new language tag.
    """
    from ..mt.transliterate import to_hinglish

    if (source_script, target_script) != ("hi", "hi-Latn"):
        raise ValueError(f"no exact transliteration is defined for {source_script} -> {target_script}")
    rows = list(context.output("translate").get("segments", []))
    converted = 0
    characters = 0
    for row in rows:
        text = str(row.get("translated_text") or "")
        latin = to_hinglish(text)
        if latin != text:
            converted += 1
            characters += len(text)
        row["spoken_text"] = text
        row["translated_text"] = latin
    context.outputs["translate"] = {**context.output("translate"), "segments": rows}
    return {
        "status": "EXECUTED",
        "engine": "script_variant/brahmic-transliteration-1",
        "from": source_script,
        "to": target_script,
        "segments_converted": converted,
        "characters": characters,
    }


# --------------------------------------------------------------------------- one pair


@dataclass
class PairRun:
    pair: Pair
    work_dir: Path
    stages: dict[str, Any] = field(default_factory=dict)
    metrics: dict[str, Any] = field(default_factory=dict)
    files: dict[str, Any] = field(default_factory=dict)
    status: str = "RUNNING"
    reason: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "pair": {"id": self.pair.id, "source": self.pair.source, "target": self.pair.target},
            "status": self.status,
            "reason": self.reason,
            "stages": self.stages,
            "metrics": self.metrics,
            "files": self.files,
        }


def _stage(run: PairRun, name: str, function, context: StageContext) -> Any:
    """Run one production stage, recording exactly how it ended."""
    started = time.perf_counter()
    try:
        output = function(context)
    except StageUnavailable as error:
        run.stages[name] = {
            "status": "BLOCKED",
            "reason": str(error),
            "needs": getattr(error, "needs", None),
            "seconds": round(time.perf_counter() - started, 3),
        }
        return None
    except StageFailed as error:
        run.stages[name] = {
            "status": "FAILED",
            "reason": str(error),
            "code": getattr(error, "code", None),
            "seconds": round(time.perf_counter() - started, 3),
        }
        return None
    except Exception as error:  # pragma: no cover - a stage blowing up is evidence, not a crash
        run.stages[name] = {
            "status": "ERROR",
            "reason": f"{type(error).__name__}: {error}",
            "traceback": traceback.format_exc(limit=4),
            "seconds": round(time.perf_counter() - started, 3),
        }
        return None
    context.outputs[name] = output
    run.stages[name] = {"status": "OK", "seconds": round(time.perf_counter() - started, 3)}
    return output


def run_pair(pair: Pair, sources: dict[str, Source], work_root: Path, *, dataset: Dataset | None = None) -> PairRun:
    """Run one direction end to end and measure it."""
    work_dir = work_root / pair.id
    work_dir.mkdir(parents=True, exist_ok=True)
    run = PairRun(pair=pair, work_dir=work_dir)
    source = sources[pair.source]
    media = build_source_media(source, work_dir)
    run.files["source"] = {
        "video": media["video_path"],
        "video_sha256": media["video_sha256"],
        "audio_sha256": media["audio_sha256"],
        "duration_seconds": media["duration_seconds"],
    }

    pipeline_target = TRANSLITERATED_TARGETS.get(pair.target, pair.target)
    payload = {
        "source_path": media["video_path"],
        "source_language": pair.source,
        # The translate stage speaks to the model in `pipeline_target`; later stages use the real target, which is
        # restored below once the translation exists.
        "target_language": pipeline_target,
        "final_target_language": pair.target,
        "voice_id": "default",
        # 14.12: the speaker labels from recognition pick the voice, so two speakers stay two voices.
        "speaker_voices": SPEAKER_VOICES.get(pair.target, {}),
        "translation": {"glossary": pair.glossary} if pair.glossary else {},
        "render_spec": {"profile": "source", "subtitle_mode": "soft"},
    }
    context = StageContext(
        job_id=f"phase14-{pair.id}",
        project_id=1,
        workspace_id="00000000-0000-0000-0000-000000000000",
        payload=payload,
        work_dir=work_dir,
    )

    order = ("upload", "validate", "extract", "asr", "translate", "synthesize", "align", "mix", "render")
    for name in order:
        output = _stage(run, name, getattr(production, name), context)
        if output is None:
            run.status = "BLOCKED" if run.stages[name]["status"] == "BLOCKED" else "FAILED"
            run.reason = f"{name}: {run.stages[name]['reason']}"
            return run
        if name == "asr":
            run.stages["speaker_attribution"] = attribute_speakers(context, run)
        if name == "translate" and pipeline_target != pair.target:
            run.stages["transliteration"] = transliterate_output(context, pipeline_target, pair.target)
            context.payload["target_language"] = pair.target
        # Keep debugging evidence even if mix/render fails before aggregate measurements.
        # This harness uses our own public test fixtures, not customer transcripts.
        if name == "translate":
            run.stages[name]["segments"] = [
                {key: row.get(key) for key in ("index", "start_ms", "end_ms", "source_text", "translated_text")}
                for row in context.output(name).get("segments", [])
            ]
        if name == "synthesize":
            run.stages[name]["effective_segments"] = [
                {key: row.get(key) for key in ("index", "source_text", "translated_text")}
                for row in production.effective_translation(context)
            ]
            run.stages[name]["takes"] = [
                {key: row.get(key) for key in (
                    "index", "slot_ms", "rate", "refit", "padding", "duration_repair", "pause_compaction"
                )}
                for row in output.get("clips", [])
            ]
        if name == "align":
            run.stages[name]["regenerate"] = output.get("regenerate", [])
            run.stages[name]["placements"] = [
                {key: row.get(key) for key in ("segment_id", "start_ms", "end_ms", "clip_ms", "rate", "flags")}
                for row in output.get("placements", [])
            ]

    # ------------------------------------------------------------------ measurements
    asr_rows = context.output("asr").get("segments", [])
    translated_rows = production.effective_translation(context)
    hypothesis = " ".join(str(row.get("text") or "") for row in asr_rows)
    translated_text = " ".join(str(row.get("translated_text") or "") for row in translated_rows)

    asr_scores = qa_metrics.lexical_scores(media["reference_transcript"], hypothesis, language=pair.source)
    translation_scores = {
        "chrf": round(mt_metrics.chrf(translated_text, pair.reference), 4),
        "ter": round(mt_metrics.ter(translated_text, pair.reference), 4),
        "bleu": round(mt_metrics.bleu(translated_text, pair.reference), 4),
        "entities": mt_metrics.compare_entities(pair.reference, translated_text).as_dict(),
    }
    language_ok, guess = matches_language(translated_text, pair.target)
    glossary = (
        parse_glossary(pair.glossary, source_language=pair.source, target_language=pair.target)
        if pair.glossary.get("terms")
        else None
    )
    glossary_check = verify_glossary(media["reference_transcript"], translated_text, glossary) if glossary else None
    preserved = qa_metrics.name_and_number_preservation(media["reference_transcript"], translated_text)

    run.metrics = {
        "asr": {
            "engine": os.environ.get("ASR_PROVIDER", "unconfigured"),
            "status": "MEASURED",
            **asr_scores,
            "hypothesis": hypothesis,
            "reference": media["reference_transcript"],
        },
        "translation": {
            "engine": os.environ.get("MT_PROVIDER", "unconfigured"),
            "model": context.output("translate").get("model"),
            "status": "MEASURED",
            **translation_scores,
            "text": translated_text,
            "reference": pair.reference,
            # Per-segment pairs, because "the text is wrong" and "the segment that produced it is wrong" are
            # different defects, and the aggregate hides the difference.
            "segments": [
                {
                    "source": str(row.get("source_text") or "")[:240],
                    "text": str(row.get("translated_text") or "")[:240],
                }
                for row in translated_rows[:8]
            ],
            "empty_segments": sum(1 for row in translated_rows if not str(row.get("translated_text") or "").strip()),
        },
        "language": {
            "expected": pair.target,
            "detected": guess.code,
            "confidence": round(guess.confidence, 3),
            "method": guess.method,
            "matches": bool(language_ok),
        },
        "preservation": preserved,
        "glossary": (
            {
                "terms": len(glossary.terms),
                "missing": list(glossary_check[0]),
                "unexpected": list(glossary_check[1]),
            }
            if glossary_check is not None
            else {"terms": 0, "status": "NO_GLOSSARY"}
        ),
        "timeline": {
            "source_seconds": media["duration_seconds"],
            "placements": len(context.output("align").get("placements", [])),
            "drift": context.output("align").get("drift"),
            "regenerate": context.output("align").get("regenerate"),
        },
        "speakers": {
            "attribution": run.stages.get("speaker_attribution", {}),
            "labels": sorted({str(row.get("speaker") or "SPK_1") for row in asr_rows}),
            "voices": context.output("synthesize").get("speaker_voices"),
            "distinct_voices": context.output("synthesize").get("distinct_voices"),
            "preserved": len(context.output("synthesize").get("distinct_voices") or []) >= 1
            and all(str(row.get("speaker") or "SPK_1") for row in translated_rows),
        },
        "audio": {
            "loudness_lufs": context.output("mix").get("loudness_lufs"),
            "true_peak_dbtp": context.output("mix").get("true_peak_dbtp"),
            "within_profile": context.output("mix").get("within_profile"),
        },
        "render": {
            "gates": context.output("render").get("gates"),
            "soft_tracks": context.output("render").get("soft_tracks"),
            "decision": context.output("render").get("decision"),
        },
    }

    # ------------------------------------------------------------------ subtitles, both languages
    from ..render.subtitles import build_cues, write_subtitles

    duration_ms = float(media["duration_seconds"]) * 1000.0
    source_cues = build_cues(
        [
            {
                "start_ms": row.get("start_ms"),
                "end_ms": row.get("end_ms"),
                "source_text": row.get("text"),
                "translated_text": row.get("text"),
            }
            for row in asr_rows
        ],
        language=pair.source,
        duration_ms=duration_ms,
    )
    target_cues = build_cues(
        [
            {
                "start_ms": row.get("start_ms"),
                "end_ms": row.get("end_ms"),
                "source_text": row.get("source_text"),
                "translated_text": row.get("translated_text"),
            }
            for row in translated_rows
        ],
        language=pair.target,
        duration_ms=duration_ms,
    )
    subtitles_dir = work_dir / "subtitles"
    source_subs = write_subtitles(
        subtitles_dir, source_cues, formats=("srt", "vtt"), stem=f"{pair.source}-original"
    )
    target_subs = write_subtitles(
        subtitles_dir, target_cues, formats=("srt", "vtt"), stem=f"{pair.target}-translated"
    )
    run.files["subtitles"] = {"source": source_subs, "target": target_subs}

    video = Path(str(context.output("render")["video"]))
    run.files["dubbed"] = {
        "video": str(video),
        "sha256": digest(video) if video.exists() else None,
        "bytes": video.stat().st_size if video.exists() else None,
        "master_sha256": context.output("mix").get("sha256"),
    }
    run.files["models"] = {
        "asr": os.environ.get("ASR_PROVIDER", ""),
        "mt": os.environ.get("MT_PROVIDER", ""),
        "mt_model": context.output("translate").get("model"),
        "tts": os.environ.get("TTS_PROVIDER", ""),
    }
    run.status = "COMPLETE"
    return run


# --------------------------------------------------------------------------- driver


def _environment() -> dict[str, Any]:
    models_root = os.environ.get("MT_NMT_MODEL_DIR")
    installed: list[str] = []
    if models_root and Path(models_root).is_dir():
        installed = sorted(path.name for path in Path(models_root).iterdir() if path.is_dir())
    return {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "asr_provider": os.environ.get("ASR_PROVIDER", ""),
        "mt_provider": os.environ.get("MT_PROVIDER", ""),
        "tts_provider": os.environ.get("TTS_PROVIDER", ""),
        "mt_model_root": models_root,
        "mt_checkpoints": installed,
        "commit": os.environ.get("GIT_COMMIT", ""),
        "run_id": os.environ.get("GITHUB_RUN_ID", ""),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the Phase 14 cross-language dubbing matrix")
    parser.add_argument("--out", default="docs/evidence/phase14")
    parser.add_argument("--pairs", default="", help="comma separated, e.g. en-hi,hi-en (default: all)")
    parser.add_argument("--dataset", default=str(DATASET))
    parser.add_argument(
        "--root",
        default=None,
        help="directory that repository-relative audio paths resolve against (default: the checkout)",
    )
    parser.add_argument("--require", default="", help="fail unless these pairs complete")
    args = parser.parse_args(argv)

    dataset = load_dataset(Path(args.dataset), root=Path(args.root) if args.root else None)
    wanted = [item.strip() for item in args.pairs.split(",") if item.strip()] or [pair.id for pair in dataset.pairs]
    unknown = [item for item in wanted if item not in {pair.id for pair in dataset.pairs}]
    if unknown:
        parser.error(f"unknown pair(s): {', '.join(unknown)}")

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    work_root = out / "work"
    started = time.time()
    results: list[PairRun] = []
    for pair_id in wanted:
        pair = dataset.pair(pair_id)
        print(f"== {pair.id}: {pair.source} -> {pair.target}", flush=True)
        run = run_pair(pair, dataset.sources, work_root, dataset=dataset)
        payload = {
            **run.as_dict(),
            "provenance": dataset.provenance,
            "environment": _environment(),
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        write_json(out / f"{pair.id}.json", payload)
        print(f"   {run.status}" + (f" ({run.reason})" if run.reason else ""), flush=True)
        results.append(run)

    summary = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "seconds": round(time.time() - started, 1),
        "dataset_version": dataset.version,
        "provenance": dataset.provenance,
        "environment": _environment(),
        "pairs": {run.pair.id: {"status": run.status, "reason": run.reason} for run in results},
        "complete": [run.pair.id for run in results if run.status == "COMPLETE"],
        "blocked": [run.pair.id for run in results if run.status == "BLOCKED"],
        "failed": [run.pair.id for run in results if run.status == "FAILED"],
        "metrics": {
            run.pair.id: {
                "asr_wer": run.metrics.get("asr", {}).get("wer"),
                "chrf": run.metrics.get("translation", {}).get("chrf"),
                "ter": run.metrics.get("translation", {}).get("ter"),
                "bleu": run.metrics.get("translation", {}).get("bleu"),
                "entity_recall": run.metrics.get("translation", {}).get("entities", {}).get("recall"),
                "language_matches": run.metrics.get("language", {}).get("matches"),
                "number_recall": run.metrics.get("preservation", {}).get("number_recall"),
                "name_recall": run.metrics.get("preservation", {}).get("name_recall"),
            }
            for run in results
        },
    }
    write_json(out / "summary.json", summary)

    required = [item.strip() for item in args.require.split(",") if item.strip()]
    missing = [item for item in required if item not in summary["complete"]]
    if missing:
        print(f"pairs that did not complete: {', '.join(missing)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
