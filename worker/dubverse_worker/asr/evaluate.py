"""The ASR evaluation harness.

Run it against a manifest of authorised recordings and it produces measured artifacts — no hand-written
numbers anywhere:

    python -m dubverse_worker.asr.evaluate \
        --provider pocketsphinx \
        --json docs/phase03/asr-evaluation.json \
        --markdown docs/phase03/ASR_EVALUATION.md

For every item it records: the reference transcript (from the recording's own `.txt`), the hypothesis,
WER/CER with S/D/I counts, the timestamp invariants (monotonic, inside the source duration), the number
of chunks and the real-time factor. Items that cannot be executed here (no network for the audio, no
weights for the engine) are written out as `not_executable` with the exact reason — they are never
silently skipped and never replaced by a guess.
"""

from __future__ import annotations

import argparse
import json
import platform
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ..media.extract import extract_audio, read_wav, write_wav
from ..media.probe import probe_media
from ..media.signatures import verify_signature
from .metrics import hinglish_note, normalise_text, primary_metric, score_transcript, units
from .segmenter import DEFAULT_POLICY
from .transcribe import transcribe_file, verify_timings
from .types import AsrSegment

FIXTURE_DIR = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "audio"
MANIFEST_PATH = FIXTURE_DIR / "manifest.json"


# ------------------------------------------------------------------ manifest


@dataclass(frozen=True)
class Item:
    id: str
    language: str
    measures: tuple[str, ...]
    file: str | None = None
    reference_file: str | None = None
    reference_text: str | None = None
    speakers: int | None = None
    conditions: tuple[str, ...] = ()
    license: str = ""
    source: str = ""
    status: str = "executable"
    reason: str | None = None
    chunk_seconds: float | None = None
    diarize: bool = False
    notes: str = ""
    generate: dict | None = None

    def as_record(self) -> dict:
        return {
            "id": self.id,
            "language": self.language,
            "measures": list(self.measures),
            "file": self.file,
            "speakers": self.speakers,
            "conditions": list(self.conditions),
            "license": self.license,
            "source": self.source,
            "status": self.status,
            "reason": self.reason,
            "notes": self.notes,
        }


def load_manifest(path: Path = MANIFEST_PATH) -> tuple[dict, list[Item]]:
    payload = json.loads(path.read_text())
    items = [
        Item(
            id=entry["id"],
            language=entry["language"],
            measures=tuple(entry["measures"]),
            file=entry.get("file"),
            reference_file=entry.get("reference_file"),
            reference_text=entry.get("reference_text"),
            speakers=entry.get("speakers"),
            conditions=tuple(entry.get("conditions", [])),
            license=entry.get("license", ""),
            source=entry.get("source", ""),
            status=entry.get("status", "executable"),
            reason=entry.get("reason"),
            chunk_seconds=entry.get("chunk_seconds"),
            diarize=bool(entry.get("diarize", False)),
            notes=entry.get("notes", ""),
            generate=entry.get("generate"),
        )
        for entry in payload["items"]
    ]
    return payload, items


# ------------------------------------------------------------------ derived cases


def build_silence(path: Path, seconds: float = 3.0, sample_rate: int = 16_000) -> Path:
    """Digital silence: the honest way to test "no speech" without a placeholder transcript."""
    return write_wav(path, np.zeros(int(seconds * sample_rate), dtype=np.float32), sample_rate)


def build_noise(path: Path, seconds: float = 3.0, sample_rate: int = 16_000, seed: int = 20260101) -> Path:
    """Deterministic white noise at -30 dBFS: a hostile input the pipeline must survive."""
    rng = np.random.default_rng(seed)
    samples = rng.normal(0.0, 0.03, int(seconds * sample_rate)).astype(np.float32).clip(-1.0, 1.0)
    return write_wav(path, samples, sample_rate)


def build_concatenation(path: Path, parts: list[tuple[Path, float, float]], gap_seconds: float = 0.6) -> Path:
    """Join real speech excerpts with real silence between them (for chunking and diarization cases)."""
    pieces: list[np.ndarray] = []
    rate = 16_000
    for source, start, end in parts:
        with tempfile.TemporaryDirectory() as scratch:
            extracted = extract_audio(source, Path(scratch) / "part.wav")
            samples, rate = read_wav(extracted.path)
        first, last = int(start * rate), int(end * rate)
        pieces.append(samples[first:last])
        pieces.append(np.zeros(int(gap_seconds * rate), dtype=np.float32))
    return write_wav(path, np.concatenate(pieces), rate)


# ------------------------------------------------------------------ scoring helpers


def _alignment_sample(reference: str, hypothesis: str, language: str, limit: int = 14) -> list[dict]:
    """A short readable diff, so a reviewer can see *why* the WER is what it is."""
    ref = units(reference, language=language)
    hyp = units(hypothesis, language=language)

    n, m = len(ref), len(hyp)
    costs = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        costs[i][0] = i
    for j in range(1, m + 1):
        costs[0][j] = j
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            costs[i][j] = min(
                costs[i - 1][j - 1] + (0 if ref[i - 1] == hyp[j - 1] else 1),
                costs[i - 1][j] + 1,
                costs[i][j - 1] + 1,
            )

    ops: list[dict] = []
    i, j = n, m
    while (i > 0 or j > 0) and len(ops) < limit:
        if i > 0 and j > 0 and costs[i][j] == costs[i - 1][j - 1] + (0 if ref[i - 1] == hyp[j - 1] else 1):
            if ref[i - 1] != hyp[j - 1]:
                ops.append({"op": "sub", "reference": ref[i - 1], "hypothesis": hyp[j - 1]})
            i, j = i - 1, j - 1
        elif i > 0 and costs[i][j] == costs[i - 1][j] + 1:
            ops.append({"op": "del", "reference": ref[i - 1], "hypothesis": None})
            i -= 1
        else:
            ops.append({"op": "ins", "reference": None, "hypothesis": hyp[j - 1]})
            j -= 1
    return list(reversed(ops))


def _diarization_purity(segments: list[AsrSegment], boundary: float) -> dict | None:
    """Purity against a construction-known boundary: speech before it is one speaker, after another."""
    first = [segment.speaker for segment in segments if segment.end <= boundary + 0.05]
    second = [segment.speaker for segment in segments if segment.start >= boundary - 0.05]
    if not first or not second:
        return None

    def majority(labels: list[str | None]) -> str | None:
        counts: dict[str | None, int] = {}
        for label in labels:
            counts[label] = counts.get(label, 0) + 1
        return max(counts, key=counts.get)

    first_label, second_label = majority(first), majority(second)
    labelled = [(label, first_label) for label in first] + [(label, second_label) for label in second]
    correct = sum(1 for label, expected in labelled if label == expected)
    return {
        "segments_before_boundary": len(first),
        "segments_after_boundary": len(second),
        "labels": sorted({str(label) for label in first + second}),
        "purity": round(correct / len(labelled), 4),
        "speakers_expected": 2,
    }


# ------------------------------------------------------------------ execution


def resolve_source(item: Item, work_dir: Path) -> tuple[Path, float | None]:
    """Return the file for an item plus, for constructed cases, the known speaker boundary."""
    if item.generate:
        kind = item.generate.get("kind")
        target = work_dir / f"{item.id}.wav"
        if kind == "silence":
            return build_silence(target, seconds=float(item.generate.get("seconds", 3.0))), None
        if kind == "noise":
            return build_noise(target, seconds=float(item.generate.get("seconds", 3.0))), None
        if kind == "concat":
            parts = [
                (FIXTURE_DIR / part["file"], float(part["start"]), float(part["end"]))
                for part in item.generate["parts"]
            ]
            gap = float(item.generate.get("gap_seconds", 0.6))
            path = build_concatenation(target, parts, gap_seconds=gap)
            first_span = float(item.generate["parts"][0]["end"]) - float(item.generate["parts"][0]["start"])
            return path, first_span
        raise ValueError(f"unknown generated fixture kind {kind!r}")

    return FIXTURE_DIR / (item.file or ""), None


def run_item(item: Item, provider, work_dir: Path, *, base_dir: Path | None = None) -> dict:
    """Execute one manifest item and return its measured record."""
    record: dict = {"item": item.as_record(), "outcome": "executed"}
    if item.status != "executable":
        record["outcome"] = "not_executable"
        return record

    base = base_dir or FIXTURE_DIR
    source, boundary = resolve_source(item, work_dir)
    record["source_file"] = str(source.name)
    record["source_bytes"] = source.stat().st_size
    record["signature"] = verify_signature(source).as_record()

    probe = probe_media(source)
    record["probe"] = probe.as_record()

    extracted = extract_audio(source, work_dir / f"{item.id}.16k.wav")
    record["extraction"] = extracted.as_record()
    record["extraction"]["container_duration_seconds"] = round(probe.duration_seconds, 3)
    record["extraction"]["duration_delta_seconds"] = round(extracted.duration_seconds - probe.duration_seconds, 3)

    started = time.perf_counter()
    report = transcribe_file(
        extracted.path,
        provider,
        language=item.language if item.language not in {"hinglish", "hi-Latn"} else "hi",
        diarize=item.diarize,
        max_speakers=item.speakers or 2,
        chunk_seconds=item.chunk_seconds or 45.0,
        policy=DEFAULT_POLICY,
        work_dir=work_dir,
    )
    wall = time.perf_counter() - started

    result = report.result
    segments = list(result.segments)
    record["transcription"] = {
        "provider": result.provider,
        "model": result.model,
        "language": result.language,
        "language_probability": result.language_probability,
        "chunks": result.chunks,
        "chunked": result.chunked,
        "segments": len(segments),
        "words": sum(len(segment.words) for segment in segments),
        "speech_seconds": round(report.speech_seconds, 3),
        "silent_ratio": round(report.silent_ratio, 4),
        "wall_seconds": round(wall, 3),
        "realtime_factor": round(wall / max(1e-6, result.duration_seconds), 4),
        "hypothesis": normalise_text(result.text, language=item.language),
        "raw_hypothesis": result.text,
        "vad_detector": report.vad_detector,
        "timings": {name: round(value, 3) for name, value in report.timings.items()},
    }

    if report.diarization is not None:
        record["diarization"] = report.diarization.as_record()

    record["timestamps"] = verify_timings(segments, result.duration_seconds)
    record["segments"] = [segment.as_record() for segment in segments]

    reference = item.reference_text
    if reference is None and item.reference_file:
        reference_path = base / item.reference_file
        reference = reference_path.read_text().strip() if reference_path.is_file() else None

    if reference and "wer" in item.measures:
        score = score_transcript(reference, result.text, language=item.language)
        record["reference"] = reference
        record["score"] = score.as_record()
        record["score"]["primary_metric"] = primary_metric(item.language)
        record["score"]["alignment_sample"] = _alignment_sample(reference, result.text, item.language)
        note = hinglish_note(item.language)
        if note:
            record["score"]["caveat"] = note
    else:
        record["reference"] = reference
        record["score"] = None

    if boundary is not None and item.speakers and item.speakers > 1:
        # The concatenation cases are built with a known speaker change at the first gap.
        record["diarization_check"] = _diarization_purity(segments, boundary=boundary)

    return record


def evaluate(provider_name: str, *, work_dir: Path | None = None, only: str | None = None) -> dict:
    """Run the whole manifest with one provider and return the artifact payload."""
    from ..errors import ProviderNotConfigured
    from .registry import create_asr_provider

    manifest, items = load_manifest()
    payload: dict = {
        "generated_by": "worker/dubverse_worker/asr/evaluate.py",
        "manifest": manifest.get("description", ""),
        "provider_requested": provider_name,
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "machine": platform.machine(),
        },
        "items": [],
        "providers": {},
    }

    config = _provider_config(provider_name)

    provider = None
    try:
        provider = create_asr_provider(config, env={"ASR_PROVIDER": provider_name})
        payload["provider_status"] = {"configured": True, "reason": "ready", "model": getattr(provider, "model", None)}
    except ProviderNotConfigured as error:
        payload["provider_status"] = {"configured": False, "reason": error.message, "code": error.code}
        payload["items"] = [
            {
                "item": item.as_record(),
                "outcome": "not_executable",
                "reason": f"provider not configured: {error.message}",
            }
            for item in items
        ]
        return payload

    assert provider is not None
    with tempfile.TemporaryDirectory(prefix="asr-eval-") as scratch:
        scratch_dir = Path(work_dir or scratch)
        scratch_dir.mkdir(parents=True, exist_ok=True)

        for item in items:
            if only and item.id != only:
                continue
            started = time.perf_counter()
            try:
                record = run_item(item, provider, scratch_dir)
            except Exception as error:
                record = {
                    "item": item.as_record(),
                    "outcome": "failed",
                    "error": f"{type(error).__name__}: {error}",
                    "error_code": getattr(error, "code", None),
                    "details": getattr(error, "details", None),
                }
            record["elapsed_seconds"] = round(time.perf_counter() - started, 3)
            payload["items"].append(record)
            print(f"  {item.id:<28} {record['outcome']:<14} {_summary(record)}", flush=True)

    payload["providers"] = provider_matrix()
    return payload


def _summary(record: dict) -> str:
    score = record.get("score")
    timings = record.get("timestamps") or {}
    transcription = record.get("transcription") or {}
    if score:
        return (
            f"WER={score['wer']:.3f} CER={score['cer']:.3f} "
            f"segs={transcription.get('segments')} mono={timings.get('monotonic')}"
        )
    return f"segs={transcription.get('segments')} mono={timings.get('monotonic')} {record.get('reason', '')}".strip()


def _provider_config(name: str):
    """A config with exactly one ASR provider named, bypassing the spend-cap tripwire.

    The tripwire exists to stop a *deployment* enabling a metered provider without a cap (rule R7). The
    harness must still be able to *attempt* each engine to record why it cannot run, and the hosted
    provider's own check then fails closed with `SPEND_CAP_REQUIRED`.
    """
    import dataclasses

    from ..config import load_config

    base = load_config({})
    return dataclasses.replace(
        base,
        providers={**base.providers, "asr": name},
        provider_keys={**base.provider_keys, "asr": ""},
    )


def provider_matrix() -> dict:
    """What each engine can do *here*, by attempting to construct it. Evidence, not documentation."""
    from ..errors import ProviderNotConfigured
    from .registry import asr_capability, create_asr_provider

    matrix: dict[str, dict] = {}
    for name in ("pocketsphinx", "faster_whisper", "hosted_whisper"):
        config = _provider_config(name)
        capability = asr_capability(config, env={"ASR_PROVIDER": name})
        try:
            create_asr_provider(config, env={"ASR_PROVIDER": name})
            matrix[name] = {**capability.as_record(), "constructed": True}
        except ProviderNotConfigured as error:
            matrix[name] = {**capability.as_record(), "constructed": False, "error": error.message}
    return matrix


# ------------------------------------------------------------------ markdown


def render_markdown(payload: dict) -> str:
    lines: list[str] = []
    lines.append("# Phase 03 — measured ASR results\n")
    lines.append(
        "Generated by `worker/dubverse_worker/asr/evaluate.py`. Every number below was produced by running "
        "the pipeline on the file named in the row; nothing here is hand-entered.\n"
    )
    lines.append(f"- engine requested: `{payload['provider_requested']}`")
    status = payload.get("provider_status", {})
    lines.append(f"- engine configured: `{status.get('configured')}` — {status.get('reason')}")
    environment = payload.get("environment", {})
    lines.append(f"- environment: Python {environment.get('python')} on {environment.get('platform')}\n")

    lines.append("## Engine availability in this environment\n")
    lines.append("| engine | configured | available | languages | reason |")
    lines.append("| --- | --- | --- | --- | --- |")
    for name, entry in payload.get("providers", {}).items():
        lines.append(
            f"| `{name}` | {entry['configured']} | {entry['available']} | {entry['languages']} | {entry['reason']} |"
        )
    lines.append("")

    lines.append("## Per-recording results\n")
    lines.append(
        "| item | language | outcome | segments | WER | CER | monotonic | within duration | chunks | RTF |"
    )
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for record in payload["items"]:
        item = record["item"]
        transcription = record.get("transcription") or {}
        timings = record.get("timestamps") or {}
        score = record.get("score") or {}
        lines.append(
            "| `{id}` | {lang} | {outcome} | {segs} | {wer} | {cer} | {mono} | {within} | {chunks} | {rtf} |".format(
                id=item["id"],
                lang=item["language"],
                outcome=record["outcome"],
                segs=transcription.get("segments", "—"),
                wer=f"{score['wer']:.3f}" if score else "—",
                cer=f"{score['cer']:.3f}" if score else "—",
                mono=timings.get("monotonic", "—"),
                within=timings.get("within_duration", "—"),
                chunks=transcription.get("chunks", "—"),
                rtf=f"{transcription['realtime_factor']:.2f}" if transcription else "—",
            )
        )
    lines.append("")

    for record in payload["items"]:
        item = record["item"]
        lines.append(f"### `{item['id']}` — {item['language']}\n")
        lines.append(f"- source: `{item['source']}` · licence: {item['license']}")
        lines.append(f"- conditions: {', '.join(item['conditions']) or 'n/a'} · speakers: {item['speakers']}")
        if record["outcome"] != "executed":
            lines.append(f"- **not executed here:** {record.get('reason') or record.get('error')}\n")
            continue

        transcription = record["transcription"]
        timings = record["timestamps"]
        lines.append(
            f"- decoded {transcription['segments']} segments / {transcription['words']} words in "
            f"{transcription['wall_seconds']} s (RTF {transcription['realtime_factor']}); "
            f"speech {transcription['speech_seconds']} s of {record['extraction']['duration_seconds']} s"
        )
        lines.append(
            f"- timestamps: monotonic={timings['monotonic']}, within_duration={timings['within_duration']}, "
            f"problems={len(timings['problems'])}"
        )
        score = record.get("score")
        if score:
            words = score["words"]
            lines.append(
                f"- WER {score['wer']:.3f} (S{words['substitutions']}/D{words['deletions']}/I{words['insertions']} "
                f"over {words['reference_units']} reference units), CER {score['cer']:.3f}, "
                f"primary metric `{score['primary_metric']}`"
            )
            lines.append(f"- reference: “{record['reference']}”")
            lines.append(f"- hypothesis: “{transcription['raw_hypothesis']}”")
            if score.get("caveat"):
                lines.append(f"- caveat: {score['caveat']}")
        else:
            lines.append("- no reference transcript for this fixture; measured timings only")
            if transcription.get("raw_hypothesis"):
                lines.append(f"- hypothesis: “{transcription['raw_hypothesis']}”")

        if record.get("diarization_check"):
            check = record["diarization_check"]
            lines.append(
                f"- diarization: {check['labels']} purity {check['purity']:.3f} over "
                f"{check['segments_before_boundary'] + check['segments_after_boundary']} segments "
                f"(expected {check['speakers_expected']} speakers by construction)"
            )
        if record.get("diarization"):
            lines.append(f"- diarizer: {record['diarization']}")
        lines.append("")

    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the Phase 03 ASR evaluation harness")
    parser.add_argument(
        "--provider",
        default="pocketsphinx",
        help="ASR engine: pocketsphinx, faster_whisper, hosted_whisper",
    )
    parser.add_argument("--json", default="docs/phase03/asr-evaluation.json")
    parser.add_argument("--markdown", default="docs/phase03/ASR_EVALUATION.md")
    parser.add_argument("--only", default=None, help="run a single manifest item id")
    parser.add_argument("--work-dir", default=None)
    args = parser.parse_args(argv)

    payload = evaluate(args.provider, work_dir=Path(args.work_dir) if args.work_dir else None, only=args.only)

    json_path = Path(args.json)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")

    markdown_path = Path(args.markdown)
    markdown_path.parent.mkdir(parents=True, exist_ok=True)
    markdown_path.write_text(render_markdown(payload))

    executed = [record for record in payload["items"] if record["outcome"] == "executed"]
    scored = [record for record in executed if record.get("score")]
    print(f"\nwrote {json_path} and {markdown_path}")
    print(f"executed {len(executed)} item(s); {len(scored)} scored against a reference transcript")
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    raise SystemExit(main())
