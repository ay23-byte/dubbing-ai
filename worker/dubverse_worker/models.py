"""Model provenance: what we load, which revision, which bytes, which licence, which languages.

Phase 12 shipped a worker whose AI engines were optional extras and whose model files were "whatever
`TTS_KOKORO_MODEL` happened to point at". That is not a deployment a customer can trust, because it cannot
answer three questions that a dubbing product must answer before it bills anyone:

   1. **Which weights produced this audio?** A checkpoint downloaded from a mutable branch is not a
      dependency; it is a moving target. Every entry here carries a source, a revision, and — where this
      environment could reach the bytes — a SHA-256. Where it could not, the digest is `null` and the
      status is `unpinned`, which `verify()` reports as unpinned rather than as verified. The container
      evidence job (`.github/workflows/phase13-inference.yml`) resolves those digests and emits them as
      `models.pins.json`; `--apply-pins` folds them back in here.
   2. **May we sell what it makes?** Licence is recorded per entry, separately for the *code* and the
      *weights*, because they are frequently different (MIT code, Apache-2.0 Kokoro weights, GPL-3.0
      espeak-ng used as a phonemiser, a GPL ffmpeg build that obliges us to ship source).
   3. **What languages do the weights actually speak?** The ASR entry lists the 100 codes faster-whisper's
      tokenizer defines, enumerated from the installed runtime rather than copied from a README.

Nothing in this module is allowed to *guess*. A file that exists but whose size or hash disagrees with the
manifest is a `mismatch` — a corrupted or swapped checkpoint — and the readiness report treats that as
blocking, because a wrong model produces confidently wrong audio.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from .errors import WorkerError

#: Manifest locations, in resolution order. The packaged copy is the one that ships in the image.
MANIFEST_NAME = "model_manifest.json"

#: Status vocabulary. `unpinned` is deliberately distinct from `verified`: absence of a digest is absence of
#: evidence, and reporting it as success is exactly the failure mode Phase 13 exists to remove.
VERIFIED = "verified"
UNPINNED = "unpinned"
MISSING = "missing"
MISMATCH = "mismatch"
UNKNOWN = "unknown"
NOT_CONFIGURED = "not_configured"


@dataclass(frozen=True)
class ModelFile:
    """One file that makes up a model, and the digest that pins it."""

    name: str
    role: str = ""
    size_bytes: int | None = None
    sha256: str | None = None
    status: str = UNKNOWN

    @property
    def pinned(self) -> bool:
        return bool(self.sha256) and self.size_bytes is not None

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "role": self.role,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "status": self.status,
        }


@dataclass(frozen=True)
class ModelEntry:
    """One model or system binary, with the facts needed to rebuild and to license it."""

    id: str
    stage: str
    provider: str
    kind: str
    runtime: dict[str, Any] = field(default_factory=dict)
    source: dict[str, Any] = field(default_factory=dict)
    files: tuple[ModelFile, ...] = ()
    licence: dict[str, Any] = field(default_factory=dict)
    languages: tuple[str, ...] = ()
    sample_rate: int | None = None
    env: tuple[str, ...] = ()
    verified_on: str | None = None
    verification: dict[str, Any] = field(default_factory=dict)
    expected_download_bytes: int | None = None

    @property
    def pinned(self) -> bool:
        return bool(self.files) and all(entry.pinned for entry in self.files)

    @property
    def commercial_use(self) -> str:
        return str(self.licence.get("commercial_use", "requires_review"))

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "stage": self.stage,
            "provider": self.provider,
            "kind": self.kind,
            "runtime": dict(self.runtime),
            "source": dict(self.source),
            "files": [entry.as_dict() for entry in self.files],
            "licence": dict(self.licence),
            "languages": list(self.languages),
            "sample_rate": self.sample_rate,
            "env": list(self.env),
            "pinned": self.pinned,
            "commercial_use": self.commercial_use,
            "verified_on": self.verified_on,
            "verification": dict(self.verification),
        }


@dataclass(frozen=True)
class Manifest:
    schema: int
    verified_on: str
    models: tuple[ModelEntry, ...]
    note: str = ""

    def entry(self, model_id: str) -> ModelEntry | None:
        return next((model for model in self.models if model.id == model_id), None)

    def for_stage(self, stage: str) -> tuple[ModelEntry, ...]:
        return tuple(model for model in self.models if model.stage == stage)

    def licences(self) -> list[dict[str, Any]]:
        """Flat licence rows, for docs and for `scripts/license-inventory.mjs`."""
        return [
            {
                "id": model.id,
                "stage": model.stage,
                "provider": model.provider,
                "kind": model.kind,
                "code_licence": model.licence.get("code"),
                "weights_licence": model.licence.get("weights"),
                "commercial_use": model.commercial_use,
                "notes": model.licence.get("notes", ""),
            }
            for model in self.models
        ]


def manifest_path() -> Path:
    return Path(__file__).with_name(MANIFEST_NAME)


@lru_cache(maxsize=1)
def load_manifest() -> Manifest:
    """Read and validate the packaged manifest. A malformed manifest is a packaging bug, not a warning."""
    path = manifest_path()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:  # pragma: no cover - only if the image is broken
        raise WorkerError(f"cannot read the model manifest at {path}: {error}") from error

    entries: list[ModelEntry] = []
    for raw in payload.get("models") or []:
        files = tuple(
            ModelFile(
                name=str(item.get("name")),
                role=str(item.get("role", "")),
                size_bytes=item.get("size_bytes"),
                sha256=(str(item["sha256"]).lower() if item.get("sha256") else None),
                status=str(item.get("status", UNKNOWN)),
            )
            for item in raw.get("files") or []
        )
        entries.append(
            ModelEntry(
                id=str(raw["id"]),
                stage=str(raw.get("stage", "")),
                provider=str(raw.get("provider", "")),
                kind=str(raw.get("kind", "weights")),
                runtime=dict(raw.get("runtime") or {}),
                source=dict(raw.get("source") or {}),
                files=files,
                licence=dict(raw.get("licence") or {}),
                languages=tuple(raw.get("languages") or ()),
                sample_rate=raw.get("sample_rate"),
                env=tuple(raw.get("env") or ()),
                verified_on=raw.get("verified_on"),
                verification=dict(raw.get("verification") or {}),
                expected_download_bytes=raw.get("expected_download_bytes"),
            )
        )
    if not entries:
        raise WorkerError(f"the model manifest at {path} lists no models")
    return Manifest(
        schema=int(payload.get("schema", 1)),
        verified_on=str(payload.get("verified_on", "")),
        models=tuple(entries),
        note=str(payload.get("note", "")),
    )


# --------------------------------------------------------------------------- hashing


def sha256_file(path: str | os.PathLike[str], *, chunk: int = 1 << 20) -> tuple[int, str]:
    """(size, sha256) of a file, streamed so a 3 GB checkpoint does not become a 3 GB allocation."""
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(chunk), b""):
            digest.update(block)
            size += len(block)
    return size, digest.hexdigest()


#: How long a computed digest may be reused. `/ready` is polled every 30 s by every orchestrator, and hashing a
#: 92 MB checkpoint on every poll would be a self-inflicted denial of service.
#:
#: A TTL is used *in addition to* the (path, size, mtime) key because stat-based cache keys are not reliable on
#: every filesystem: this development container rounds timestamps so coarsely that rewriting a file with the same
#: length leaves `st_mtime_ns` unchanged (measured — it is why `worker/tests/test_phase13_locks.py` has a tamper
#: test that would otherwise pass by accident). With a 5-minute bound, a swapped checkpoint is detected within
#: one TTL, and `models verify` (the CLI and the evidence job) always re-hashes from scratch.
DIGEST_TTL_SECONDS = 300.0
_DIGESTS: dict[tuple[str, int, int], tuple[float, str]] = {}


def clear_digest_cache() -> None:
    _DIGESTS.clear()


def cached_digest(
    path: str | os.PathLike[str], *, max_age: float = DIGEST_TTL_SECONDS
) -> tuple[int, str]:
    """(size, sha256), reused for at most `max_age` seconds; `max_age <= 0` always re-hashes."""
    target = Path(path)
    stat = target.stat()
    key = (str(target.resolve()), stat.st_size, stat.st_mtime_ns)
    found = _DIGESTS.get(key)
    now = time.monotonic()
    age = None if found is None else now - found[0]
    # A negative age means the clock was not monotonic between calls (a test clock, a suspended container). Treat
    # it as stale rather than as fresh: re-hashing is cheap next to trusting an unverified checkpoint.
    if found is not None and max_age > 0 and age is not None and 0 <= age <= max_age:
        return key[1], found[1]
    size, digest = sha256_file(target)
    _DIGESTS[key] = (now, digest)
    return size, digest


# --------------------------------------------------------------------------- verification


@dataclass(frozen=True)
class FileCheck:
    path: str
    status: str
    detail: str

    def as_dict(self) -> dict[str, str]:
        return {"path": self.path, "status": self.status, "detail": self.detail}


@dataclass(frozen=True)
class ModelCheck:
    """The verdict for one manifest entry in *this* environment."""

    id: str
    stage: str
    provider: str
    status: str
    detail: str
    files: tuple[FileCheck, ...] = ()
    #: A digest or size disagreement on a file that exists. Blocking: the wrong bytes are worse than none.
    corrupt: bool = False

    @property
    def ok(self) -> bool:
        return self.status in {VERIFIED, NOT_CONFIGURED}

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "stage": self.stage,
            "provider": self.provider,
            "status": self.status,
            "detail": self.detail,
            "corrupt": self.corrupt,
            "files": [entry.as_dict() for entry in self.files],
        }


def check_file(
    path: Path,
    spec: ModelFile,
    *,
    verify_digest: bool = True,
    fresh: bool = False,
) -> FileCheck:
    """Compare one file on disk with its manifest entry."""
    if not path.exists():
        return FileCheck(str(path), MISSING, f"{spec.role or spec.name} is not present at {path}")
    if not spec.pinned:
        size = path.stat().st_size
        return FileCheck(
            str(path),
            UNPINNED,
            f"{spec.name} exists ({size} bytes) but the manifest carries no size/SHA-256 for it",
        )
    if verify_digest:
        size, digest = cached_digest(path, max_age=0.0 if fresh else DIGEST_TTL_SECONDS)
    else:
        stat = path.stat()
        size, digest = stat.st_size, None
    if spec.size_bytes is not None and size != spec.size_bytes:
        return FileCheck(
            str(path), MISMATCH, f"{spec.name} is {size} bytes, the manifest pins {spec.size_bytes}"
        )
    if digest is not None and spec.sha256 and digest != spec.sha256:
        return FileCheck(
            str(path),
            MISMATCH,
            f"{spec.name} hashes to {digest[:16]}…, the manifest pins {spec.sha256[:16]}…",
        )
    if digest is None:  # pragma: no cover - only when digest verification is disabled
        return FileCheck(str(path), UNPINNED, f"{spec.name} size matches; digest not compared")
    return FileCheck(str(path), VERIFIED, f"{spec.name} matches the manifest ({size} bytes)")


def entry_paths(entry: ModelEntry, env: Mapping[str, str] | None = None) -> list[Path]:
    """Where this environment expects the entry's files to be.

    Resolution: an explicit environment variable (`TTS_KOKORO_MODEL`, `FASTER_WHISPER_MODEL_PATH`) wins; a
    directory-valued variable (`MODEL_DIR`) contributes `<dir>/<file>`; an unset environment means the entry
    is simply not configured here, which is a value, not an error.
    """
    source = os.environ if env is None else env
    # Whisper variants share file names but never weights. Compare each configured
    # directory only against the manifest entry for its own model.
    if entry.provider == "faster_whisper" and source.get("FASTER_WHISPER_MODEL"):
        primary_id = "faster-whisper-" + str(source["FASTER_WHISPER_MODEL"])
        if entry.id != primary_id:
            return []
    folder = (source.get("MODEL_DIR") or "").strip()
    paths: list[Path] = []
    for name in entry.env:
        value = (source.get(name) or "").strip()
        if not value:
            continue
        candidate = Path(value)
        # A variable can name a *file* (`TTS_KOKORO_MODEL=…/kokoro-v1.0-q8.onnx`) or a *directory*
        # (`FASTER_WHISPER_MODEL_PATH=/models/whisper`, which is how faster-whisper is given a checkpoint).
        # Treating the directory as if it were a file made `models verify` report
        # "CTranslate2 weights is not present at /models/whisper" for a checkpoint sitting inside it — found by
        # Phase 13's container job, which is why this expands rather than assumes.
        if candidate.is_dir():
            for spec in entry.files:
                paths.append(candidate / spec.name)
        else:
            paths.append(candidate)
    if entry.kind == "weights":
        for spec in entry.files:
            if folder:
                paths.append(Path(folder) / spec.name)
    # De-duplicate while keeping order.
    seen: set[str] = set()
    unique: list[Path] = []
    for path in paths:
        key = str(path)
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def check_entry(
    entry: ModelEntry,
    env: Mapping[str, str] | None = None,
    *,
    verify_digest: bool = True,
    fresh: bool = False,
) -> ModelCheck:
    """Verify one entry against this environment. Never raises: a missing model is a verdict."""
    if entry.kind != "weights" or not entry.files:
        # System binaries (ffmpeg, espeak-ng) are probed by dubverse_worker.capabilities, not hashed.
        return ModelCheck(
            id=entry.id,
            stage=entry.stage,
            provider=entry.provider,
            status=NOT_CONFIGURED,
            detail=f"{entry.kind} entry; probed by the capability matrix rather than hashed",
        )

    paths = entry_paths(entry, env)
    if not paths:
        return ModelCheck(
            id=entry.id,
            stage=entry.stage,
            provider=entry.provider,
            status=NOT_CONFIGURED,
            detail="no path configured for this model (set " + ", ".join(entry.env or ("MODEL_DIR",)) + ")",
        )

    # An entry may be described by two explicit paths (model + voice bank). Map each file to the path that
    # carries it, by filename when possible, else by position for a single-file entry.
    by_name: dict[str, Path] = {}
    for path in paths:
        current = by_name.get(path.name)
        # `MODEL_DIR` and an engine variable can both nominate `model.bin`; the one that actually exists wins, and
        # ties go to the explicit variable (it is resolved first).
        if current is None or (not current.exists() and path.exists()):
            by_name[path.name] = path
    checks: list[FileCheck] = []
    for spec in entry.files:
        path = by_name.get(spec.name)
        if path is None:
            if len(paths) == 1 and len(entry.files) == 1:
                path = paths[0]
            elif len(paths) == len(entry.files):
                path = paths[len(checks)]
            else:
                checks.append(
                    FileCheck(spec.name, NOT_CONFIGURED, f"no configured path ends in {spec.name}")
                )
                continue
        checks.append(check_file(path, spec, verify_digest=verify_digest, fresh=fresh))

    corrupt = any(check.status == MISMATCH for check in checks)
    missing = [check for check in checks if check.status == MISSING]
    unpinned = [check for check in checks if check.status == UNPINNED]
    if corrupt:
        status, detail = MISMATCH, "a file does not match the pinned size/SHA-256; refusing to use it"
    elif missing:
        status, detail = MISSING, "; ".join(check.detail for check in missing)
    elif unpinned:
        status, detail = UNPINNED, "; ".join(check.detail for check in unpinned)
    else:
        status, detail = VERIFIED, "size and SHA-256 match the manifest"
    return ModelCheck(
        id=entry.id,
        stage=entry.stage,
        provider=entry.provider,
        status=status,
        detail=detail,
        files=tuple(checks),
        corrupt=corrupt,
    )


def verify(
    env: Mapping[str, str] | None = None,
    *,
    verify_digest: bool = True,
    fresh: bool = False,
) -> list[ModelCheck]:
    """Verify every weights entry that is configured in this environment."""
    return [
        check_entry(entry, env, verify_digest=verify_digest, fresh=fresh)
        for entry in load_manifest().models
    ]


def summary(checks: Iterable[ModelCheck]) -> dict[str, Any]:
    rows = list(checks)
    counts: dict[str, int] = {}
    for row in rows:
        counts[row.status] = counts.get(row.status, 0) + 1
    return {
        "counts": counts,
        "verified": [row.id for row in rows if row.status == VERIFIED],
        "unpinned": [row.id for row in rows if row.status == UNPINNED],
        "missing": [row.id for row in rows if row.status == MISSING],
        "mismatch": [row.id for row in rows if row.status == MISMATCH],
        "corrupt": [row.id for row in rows if row.corrupt],
    }


def licence_inventory() -> list[dict[str, Any]]:
    return load_manifest().licences()


# --------------------------------------------------------------------------- pin emission


def _hf_resolve(repo_id: str) -> dict[str, Any]:
    """Resolve a Hugging Face repo to an immutable revision plus per-file size and SHA-256.

    Requires egress to huggingface.co, which the audit host does not have. That is why this lives behind an
    explicit flag: a job that cannot reach the hub must fail loudly rather than emit empty pins.
    """
    try:
        from huggingface_hub import HfApi
    except ImportError as error:  # pragma: no cover - present in the ASR lock
        raise WorkerError("huggingface_hub is not installed; install worker/requirements-asr.txt") from error
    api = HfApi()
    info = api.model_info(repo_id, files_metadata=True)
    files = []
    for sibling in info.siblings or []:
        path = getattr(sibling, "rfilename", None)
        if not path:
            continue
        size = getattr(sibling, "size", None)
        lfs = getattr(sibling, "lfs", None)
        digest = None
        if isinstance(lfs, dict):
            digest = lfs.get("sha256")
        elif lfs is not None:
            digest = getattr(lfs, "sha256", None)
        files.append({"name": path, "size_bytes": size, "sha256": digest, "status": VERIFIED})
    return {"repo_id": repo_id, "revision": getattr(info, "sha", None), "files": files}


def emit_pins(destination: str | os.PathLike[str], *, only: Iterable[str] | None = None) -> dict[str, Any]:
    """Resolve the unpinned entries and write them to `destination`. Requires hub egress."""
    wanted = {name for name in only} if only else None
    results: dict[str, Any] = {}
    for entry in load_manifest().models:
        if entry.pinned or entry.kind != "weights":
            continue
        if wanted is not None and entry.id not in wanted:
            continue
        locator = str(entry.source.get("locator") or "")
        if not locator or "/" not in locator:
            continue
        results[entry.id] = _hf_resolve(locator)
    payload = {"generated_on": os.environ.get("PHASE13_DATE", ""), "entries": results}
    Path(destination).write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return payload


#: Files a CTranslate2 Whisper model needs at inference time. Downloading only these keeps the image from
#: carrying `model.safetensors`, the OpenVINO exports and the rest of a convenience repo.
ASR_ALLOW_PATTERNS = ("config.json", "model.bin", "tokenizer.json", "vocabulary.txt", "preprocessor_config.json")


def verify_whisper_pins(path: Path, model: str) -> None:
    """Verify a locally provisioned, immutable Whisper checkpoint without network access."""
    manifest_path = path / "asr-pins.json"
    try:
        pins = json.loads(manifest_path.read_text(encoding="utf-8"))
        revision = pins.get("revision")
        if not isinstance(revision, str) or len(revision) != 40 or any(c not in "0123456789abcdef" for c in revision):
            raise ValueError("Whisper checkpoint must be provisioned at a pinned Hugging Face commit SHA")
        if pins.get("model") != f"Systran/faster-whisper-{model}":
            raise ValueError("Whisper checkpoint identity does not match the configured model")
        files = {item["name"]: item for item in pins["files"]}
        for name in ("config.json", "model.bin", "tokenizer.json"):
            if name not in files:
                raise ValueError(f"Whisper checkpoint is missing a digest for {name}")
        for name in ASR_ALLOW_PATTERNS:
            if name in files or (path / name).exists():
                item = files.get(name, {})
                spec = ModelFile(name=name, size_bytes=item.get("size_bytes"), sha256=item.get("sha256"))
                if not spec.pinned or check_file(path / name, spec).status != VERIFIED:
                    raise ValueError(f"Whisper checkpoint digest mismatch or missing pin: {name}")
    except (OSError, KeyError, TypeError, json.JSONDecodeError) as error:
        raise ValueError("Whisper checkpoint needs a valid asr-pins.json from the pinned model fetcher") from error


def fetch_asr(
    model: str,
    destination: str | os.PathLike[str],
    *,
    revision: str | None = None,
) -> dict[str, Any]:
    """Download a faster-whisper checkpoint into `destination`, then hash what arrived.

    `revision` is a hub commit SHA when it is known; without one the download follows the repository's default
    branch, which is why the resulting digests are written next to the files and can be folded into the
    manifest with `--apply-pins`. The caller (the image build or the evidence job) decides whether an unpinned
    fetch is acceptable — this function never pretends it pinned anything.
    """
    try:
        from huggingface_hub import snapshot_download
    except ImportError as error:  # pragma: no cover - present in the ASR lock
        raise WorkerError("huggingface_hub is not installed; install worker/requirements-asr.txt") from error

    # `--fetch-asr small` is the common case; a full repo id is accepted for a fine-tune or a mirror.
    repo_id = model if "/" in model else f"Systran/faster-whisper-{model}"
    target = Path(destination)
    target.mkdir(parents=True, exist_ok=True)
    snapshot_download(
        repo_id=repo_id,
        revision=revision,
        local_dir=str(target),
        allow_patterns=list(ASR_ALLOW_PATTERNS),
    )
    files = []
    for name in ASR_ALLOW_PATTERNS:
        path = target / name
        if path.exists():
            size, digest = sha256_file(path)
            files.append({"name": name, "size_bytes": size, "sha256": digest, "status": VERIFIED})
    if not (target / "model.bin").exists():
        raise WorkerError(f"the checkpoint for {repo_id} arrived without model.bin in {target}")
    payload = {
        "model": repo_id,
        "revision": revision,
        "revision_status": "pinned by the caller" if revision else "unpinned — default branch at fetch time",
        "destination": str(target),
        "files": files,
        "total_bytes": sum(item["size_bytes"] or 0 for item in files),
    }
    (target / "asr-pins.json").write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return payload


def apply_pins(source: str | os.PathLike[str], destination: str | os.PathLike[str] | None = None) -> Path:
    """Fold an emitted pins file back into the manifest. Pure text surgery on parsed JSON, nothing clever."""
    pins = json.loads(Path(source).read_text(encoding="utf-8")).get("entries") or {}
    path = Path(destination) if destination else manifest_path()
    manifest = json.loads(path.read_text(encoding="utf-8"))
    for model in manifest.get("models") or []:
        found = pins.get(model.get("id"))
        if not found:
            continue
        model.setdefault("source", {})["revision"] = found.get("revision")
        model["source"]["revision_status"] = "verified — resolved from the hub API in the evidence job"
        files = [
            {
                "name": item["name"].rsplit("/", 1)[-1],
                "role": item.get("role", ""),
                "size_bytes": item.get("size_bytes"),
                "sha256": (item.get("sha256") or "").lower() or None,
                "status": VERIFIED if item.get("sha256") else UNPINNED,
            }
            for item in found.get("files") or []
            if item.get("name") in {"model.bin", "config.json", "tokenizer.json", "vocabulary.txt"}
        ]
        if files:
            model["files"] = files
            model.pop("size_status", None)
            model["expected_download_bytes"] = sum(
                item["size_bytes"] or 0 for item in files if item.get("size_bytes")
            )
    path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    load_manifest.cache_clear()
    return path


# --------------------------------------------------------------------------- CLI


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - exercised by the evidence job
    import argparse

    parser = argparse.ArgumentParser(prog="python -m dubverse_worker.models", description=__doc__)
    parser.add_argument("command", choices=("verify", "list", "licences"), nargs="?", default="verify")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--emit-pins", metavar="PATH")
    parser.add_argument("--apply-pins", metavar="PATH")
    parser.add_argument("--fetch-asr", metavar="REPO_OR_SIZE", help="download a faster-whisper checkpoint")
    parser.add_argument("--destination", metavar="PATH", help="where --fetch-asr writes (default: /models/whisper)")
    parser.add_argument("--revision", metavar="SHA", help="hub revision for --fetch-asr")
    parser.add_argument("--no-digest", action="store_true")
    args = parser.parse_args(argv)

    if args.fetch_asr:
        payload = fetch_asr(
            args.fetch_asr,
            args.destination or "/models/whisper",
            revision=args.revision,
        )
        print(json.dumps(payload, indent=2))
        return 0
    if args.apply_pins:
        print(f"applied {apply_pins(args.apply_pins)}")
        return 0
    if args.emit_pins:
        payload = emit_pins(args.emit_pins)
        print(f"wrote {args.emit_pins} ({len(payload)} entries)")
        return 0
    if args.command == "licences":
        payload: Any = licence_inventory()
        print(json.dumps(payload, indent=2))
        return 0
    if args.command == "list":
        print(json.dumps([model.as_dict() for model in load_manifest().models], indent=2))
        return 0

    # The CLI always re-hashes: a verification command that answers from a cache is not a verification.
    checks = verify(verify_digest=not args.no_digest, fresh=True)
    print(json.dumps({"summary": summary(checks), "checks": [check.as_dict() for check in checks]}, indent=2))
    # Fail closed on corruption only. A missing or unpinned model is reported by readiness and by the
    # evidence job's own gates; making this command exit non-zero for them would break `models verify`
    # in a transcribe-only deployment that legitimately has no TTS weights.
    return 1 if any(check.corrupt for check in checks) else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
