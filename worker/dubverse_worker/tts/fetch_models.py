"""Fetch and verify the local models, without trusting a download.

The engine refuses to run on a model it cannot identify: a wrong or truncated checkpoint produces
plausible-looking noise, and "the voice sounds odd today" is not a bug report anyone can act on. This module
is the only place a model file is allowed to appear, and it writes a provenance record next to it.

Two facts about this sandbox shaped the design, and they are recorded rather than worked around:

* Hugging Face and GitHub release assets are not reachable here, so the Kokoro weights are assembled from the
  **npm** packages that mirror them (`kokoro-q8-shards` for the q8 ONNX, `kokoro-js` for the voice tensors).
  `--assemble` documents and performs that concatenation; `--check` verifies the result against the digests
  recorded in `PROVENANCE.json`, which is what every later run relies on.
* espeak-ng is a **phonemiser dependency** (GPL-3.0), not part of the synthesis path's output licence. It is
  installed as a Python wheel (`espeakng-loader`); nothing links it into shipped audio.

Usage::

    python -m dubverse_worker.tts.fetch_models --check            # verify, exit 1 if unusable
    python -m dubverse_worker.tts.fetch_models --assemble        # build the ONNX from shards + verify
    python -m dubverse_worker.tts.fetch_models --plan            # print what would be needed
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

#: Where the models live by default. Overridable so a container can mount a read-only volume.
DEFAULT_ROOT = Path(os.environ.get("TTS_MODEL_DIR", "/home/user/models/kokoro"))

#: The Kokoro v1.0 q8 ONNX, 92.4 MB, split into six parts for CDN delivery by `kokoro-q8-shards@1.0.0`.
SHARD_COUNT = 6

#: Files the engine needs, with the digest recorded when this deployment assembled them. The digests are of
#: the *final* files; `check` recomputes them and fails loudly on any difference.
EXPECTED: dict[str, dict[str, str | int]] = {
    "kokoro-v1.0-q8.onnx": {
        "sha256": "",  # filled in by `--assemble`, which is the moment the file legitimately comes into being
        "bytes": 92_400_000,
        "licence": "Apache-2.0",
        "source": "npm kokoro-q8-shards@1.0.0 (parts 0-5 concatenated)",
    },
    "voices-v1.0.npz": {
        "sha256": "",
        "bytes": 20_000_000,
        "licence": "Apache-2.0",
        "source": "npm kokoro-js@1.2.1 package/voices/*.bin (54 tensors)",
    },
}

PROVENANCE = "PROVENANCE.json"


@dataclass(frozen=True)
class ModelCheck:
    """The verdict for one file."""

    name: str
    present: bool
    digest: str
    bytes: int
    expected_digest: str
    ok: bool
    detail: str

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "present": self.present,
            "digest": self.digest,
            "bytes": self.bytes,
            "expected_digest": self.expected_digest,
            "ok": self.ok,
            "detail": self.detail,
        }


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def load_provenance(root: Path) -> dict:
    path = root / PROVENANCE
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def check(root: Path | None = None) -> list[ModelCheck]:
    """Verify the model directory. A digest that does not match the recorded one is a hard failure."""
    root = Path(root or DEFAULT_ROOT)
    provenance = load_provenance(root)
    results: list[ModelCheck] = []
    for name, spec in EXPECTED.items():
        path = root / name
        recorded = (provenance.get("files", {}).get(name, {}) or {}).get("sha256") or str(spec["sha256"])
        if not path.exists():
            results.append(
                ModelCheck(name, False, "", 0, recorded, False, f"{path} is missing; run --assemble")
            )
            continue
        digest = sha256_file(path)
        size = path.stat().st_size
        if not recorded:
            results.append(
                ModelCheck(
                    name, True, digest, size, recorded, False,
                    "present but no digest was ever recorded for it; re-run --assemble so it can be verified",
                )
            )
            continue
        ok = digest == recorded
        results.append(
            ModelCheck(
                name,
                True,
                digest,
                size,
                recorded,
                ok,
                "digest matches the recorded provenance" if ok else "digest does not match the recorded provenance",
            )
        )
    return results


def assemble(root: Path | None = None, *, workdir: Path | None = None) -> dict:
    """Build the model files from their npm packages, then record digests.

    Requires the two packages to have been unpacked already (`npm pack` + `tar -xzf`); this function does not
    reach the network, because a fetch that silently downloads something different is the failure mode this
    module exists to prevent. `--plan` prints the exact commands.
    """
    root = Path(root or DEFAULT_ROOT)
    workdir = Path(workdir or root / "shards")
    root.mkdir(parents=True, exist_ok=True)
    parts = sorted(workdir.glob("kokoro-v1.0-q8.onnx.part*"))
    if len(parts) != SHARD_COUNT:
        raise SystemExit(
            f"expected {SHARD_COUNT} shards in {workdir}, found {len(parts)}; see --plan for how to obtain them"
        )
    target = root / "kokoro-v1.0-q8.onnx"
    with open(target, "wb") as out:
        for part in parts:
            out.write(part.read_bytes())
    provenance = {
        "assembled_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "tool": "worker/dubverse_worker/tts/fetch_models.py",
        "files": {
            name: {
                "sha256": sha256_file(root / name) if (root / name).exists() else "",
                "bytes": (root / name).stat().st_size if (root / name).exists() else 0,
                "licence": spec["licence"],
                "source": spec["source"],
            }
            for name, spec in EXPECTED.items()
        },
    }
    (root / PROVENANCE).write_text(json.dumps(provenance, indent=2) + "\n", encoding="utf-8")
    return provenance


def write_npz(path: Path, arrays: dict[str, object]) -> None:
    """Write an `.npz` whose bytes depend only on the tensors it contains.

    `numpy.savez` stamps every zip member with the current wall-clock time, so the *same* 54 voice tensors
    produce a different file — and therefore a different SHA-256 — on every run. A pinned digest is only worth
    something if the artefact can be reproduced, and the image build refuses anything that does not match the
    pin, so this writer emits a canonical archive instead: members in sorted order, a fixed timestamp, no
    compression. `numpy.load` reads it exactly like a `savez` archive.

    Found the hard way: the first Phase 13 container build failed with
    `voices-v1.0.npz: digest bca610b8… is not the digest pinned in model_manifest.json (774702d9…)` — the
    tensors were identical, the archive metadata was not. `worker/tests/test_phase13_locks.py` now asserts that
    two writes of the same tensors are byte-identical.
    """
    import io
    import zipfile

    import numpy as np

    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as archive:
        for name in sorted(arrays):
            buffer = io.BytesIO()
            np.lib.format.write_array(buffer, np.asarray(arrays[name]), allow_pickle=False)
            info = zipfile.ZipInfo(f"{name}.npy", date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_STORED
            info.external_attr = 0o644 << 16
            archive.writestr(info, buffer.getvalue())


#: Builds `voices-v1.0.npz` from the `.bin` tensors `kokoro-js` ships. Kept as a literal script because the
#: transformation is trivial and a reader should be able to check it without running anything.
VOICES_SCRIPT = """\
import numpy as np, pathlib
# The npm files are headerless little-endian float32, not .npy: 522240 bytes = 510 x 1 x 256 x 4. `np.load`
# refuses them ("Failed to interpret file as a pickle"), which is why this reads with `fromfile` and reshapes.
voices = {
    path.stem: np.fromfile(path, dtype="<f4").reshape(510, 1, 256)
    for path in sorted(pathlib.Path("package/voices").glob("*.bin"))
}
# Write the archive by hand: `np.savez` stamps each member with the current time, so two runs over
# identical tensors produce different bytes (and a different pinned digest). Sorted members, fixed
# timestamp, no compression -> reproducible.
import io, zipfile
with zipfile.ZipFile("voices-v1.0.npz", "w", compression=zipfile.ZIP_STORED) as archive:
    for name in sorted(voices):
        buffer = io.BytesIO()
        np.lib.format.write_array(buffer, np.asarray(voices[name]), allow_pickle=False)
        info = zipfile.ZipInfo(f"{name}.npy", date_time=(1980, 1, 1, 0, 0, 0))
        info.compress_type = zipfile.ZIP_STORED
        info.external_attr = 0o644 << 16
        archive.writestr(info, buffer.getvalue())
print(f"{len(voices)} voices")                      # 54 tensors, float32 510x1x256
"""


#: The two npm packages the Kokoro weights are mirrored in. A version is an immutable artefact id, which is
#: why fetching from npm is a defensible way to obtain these files at image-build time — and why the digests in
#: `model_manifest.json` are re-checked immediately afterwards.
NPM_ARTIFACTS: tuple[dict[str, str], ...] = (
    {
        "name": "kokoro-q8-shards",
        "version": "1.0.0",
        "tarball": "https://registry.npmjs.org/kokoro-q8-shards/-/kokoro-q8-shards-1.0.0.tgz",
    },
    {
        "name": "kokoro-js",
        "version": "1.2.1",
        "tarball": "https://registry.npmjs.org/kokoro-js/-/kokoro-js-1.2.1.tgz",
    },
)


def _extract(tarball: Path, destination: Path) -> None:
    """Extract an npm tarball, refusing any member that would escape `destination`."""
    import tarfile

    destination.mkdir(parents=True, exist_ok=True)
    root = destination.resolve()
    with tarfile.open(tarball, "r:gz") as archive:
        for member in archive.getmembers():
            target = (destination / member.name).resolve()
            if not str(target).startswith(str(root)):
                raise SystemExit(f"refusing tar member outside the destination: {member.name}")
            if member.issym() or member.islnk():
                continue
        archive.extractall(destination)


def download(root: Path | None = None, *, workdir: Path | None = None) -> dict:
    """Obtain the Kokoro files from the npm registry, assemble them, and verify the pinned digests.

    This is the one function in the repository allowed to reach the network for weights, and it happens at
    **image build time** so that the running container needs no egress at all. It has three defences against
    serving the wrong checkpoint:

      1. the npm package versions are pinned in `NPM_ARTIFACTS` and never resolved with a range;
      2. `assemble()` records what it produced;
      3. the result is compared with the SHA-256 in `worker/dubverse_worker/model_manifest.json`, which is the
         digest the runtime verifies on every readiness probe. A mismatch aborts the build.
    """
    import tempfile
    import urllib.request

    root = Path(root or DEFAULT_ROOT)
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="kokoro-fetch-") as tmp:
        staged = Path(tmp)
        for artifact in NPM_ARTIFACTS:
            tarball = staged / f"{artifact['name']}-{artifact['version']}.tgz"
            with urllib.request.urlopen(artifact["tarball"], timeout=120) as response:
                tarball.write_bytes(response.read())
            _extract(tarball, staged / artifact["name"])

        shard_dir = staged / "shards"
        shard_dir.mkdir(parents=True, exist_ok=True)
        # The package names its parts `package/kokoro-q8.part<N>.bin`; `assemble()` concatenates
        # `kokoro-v1.0-q8.onnx.part*` in lexical order, so rename while staging (part10 would sort before
        # part2 otherwise — there are six parts today, and this stays correct if that changes).
        shards = sorted(
            (staged / "kokoro-q8-shards" / "package").glob("kokoro-q8.part*.bin"),
            key=lambda path: int("".join(ch for ch in path.stem if ch.isdigit()) or 0),
        )
        if len(shards) != SHARD_COUNT:
            raise SystemExit(f"expected {SHARD_COUNT} shards in the npm package, found {len(shards)}")
        for index, shard in enumerate(shards):
            (shard_dir / f"kokoro-v1.0-q8.onnx.part{index}").write_bytes(shard.read_bytes())

        import numpy as np

        voices_dir = staged / "kokoro-js" / "package" / "voices"
        # Headerless little-endian float32, 510 x 1 x 256 per voice. Verified byte-for-byte against the voice
        # bank this repository has been synthesising with since Phase 05 (see docs/PHASE_13_REPORT.md §2.1).
        voices = {
            path.stem: np.fromfile(path, dtype="<f4").reshape(510, 1, 256)
            for path in sorted(voices_dir.glob("*.bin"))
        }
        if not voices:
            raise SystemExit(f"the kokoro-js package at {voices_dir} carries no voice tensors")
        write_npz(root / "voices-v1.0.npz", voices)

        provenance = assemble(root, workdir=shard_dir)

    failures = []
    for name in EXPECTED:
        path = root / name
        digest = sha256_file(path) if path.exists() else ""
        recorded = (provenance.get("files", {}).get(name, {}) or {}).get("sha256", "")
        if not digest or (recorded and digest != recorded):
            failures.append(f"{name}: digest {digest or 'missing'} does not match {recorded or 'nothing recorded'}")
        expected = _manifest_digest(name)
        if expected and digest and digest != expected:
            failures.append(f"{name}: digest {digest} is not the digest pinned in model_manifest.json ({expected})")
    if failures:
        raise SystemExit("refusing to install unverified model files: " + "; ".join(failures))
    return provenance


def _manifest_digest(name: str) -> str:
    """The SHA-256 the runtime verifies, from `model_manifest.json` (empty when the manifest is unreachable)."""
    try:
        from ..models import load_manifest

        for entry in load_manifest().models:
            for spec in entry.files:
                if spec.name == name and spec.sha256:
                    return spec.sha256
    except Exception:  # pragma: no cover - the manifest ships beside this module
        return ""
    return ""


def record(root: Path | None = None) -> dict:
    """Record digests for model files that already exist.

    This is the step that converts "a file is here" into "this is the file, and here is its hash". It never
    downloads and never overwrites existing digests without saying so: a changed digest under an unchanged
    name is exactly the case an operator needs to see, so the previous value is kept in `history`.
    """
    root = Path(root or DEFAULT_ROOT)
    previous = load_provenance(root)
    files: dict[str, dict] = {}
    for name, spec in EXPECTED.items():
        path = root / name
        if not path.exists():
            files[name] = {"sha256": "", "bytes": 0, "licence": spec["licence"], "source": spec["source"],
                           "note": "missing"}
            continue
        digest = sha256_file(path)
        old = (previous.get("files", {}).get(name, {}) or {}).get("sha256") or ""
        entry = {
            "sha256": digest,
            "bytes": path.stat().st_size,
            "licence": spec["licence"],
            "source": spec["source"],
            "recorded_at": datetime.now(UTC).isoformat(timespec="seconds"),
        }
        if old and old != digest:
            entry["history"] = [{"sha256": old, "replaced_at": entry["recorded_at"]}]
        files[name] = entry
    provenance = {
        "tool": "worker/dubverse_worker/tts/fetch_models.py",
        "note": (
            "Hugging Face and GitHub release assets are unreachable from this build environment; the npm "
            "registry is, and both files were assembled from it. `--check` re-verifies these digests."
        ),
        "files": files,
    }
    (root / PROVENANCE).write_text(json.dumps(provenance, indent=2) + "\n", encoding="utf-8")
    return provenance


def plan() -> list[str]:
    """The exact commands, including the ones this sandbox cannot run for you."""
    return [
        "# Kokoro-82M v1.0 q8 ONNX (Apache-2.0), assembled from the npm mirror:",
        "mkdir -p /home/user/models/kokoro/shards && cd /home/user/models/kokoro/shards",
        "npm pack kokoro-q8-shards@1.0.0 && tar -xzf kokoro-q8-shards-1.0.0.tgz",
        "cp package/kokoro-v1.0-q8.onnx.part* .   # six parts, catenated in numeric order",
        "python -m dubverse_worker.tts.fetch_models --assemble",
        "",
        "# Voice tensors (Apache-2.0), assembled from kokoro-js@1.2.1 package/voices/*.bin:",
        "npm pack kokoro-js@1.2.1 && tar -xzf kokoro-js-1.2.1.tgz",
        "python -c " + repr(VOICES_SCRIPT),
        "",
        "# espeak-ng phonemiser data (GPL-3.0, phonemisation only):",
        "pip install espeakng-loader",
        "",
        "# Piper voices are published on Hugging Face, which is unreachable from this sandbox, so Piper is",
        "# reported not_executable rather than installed from an unverifiable mirror.",
    ]


def install_note() -> str:
    return (
        "espeak-ng (via espeakng-loader) is used for phonemisation only, under GPL-3.0. "
        "Kokoro weights and voices are Apache-2.0; see docs/phase05/models.md for the full record."
    )


def _which(name: str) -> str | None:
    return shutil.which(name)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fetch, assemble and verify the local TTS models.")
    parser.add_argument("--check", action="store_true", help="verify digests (default)")
    parser.add_argument(
        "--download",
        action="store_true",
        help="fetch the pinned npm artefacts, assemble them, and verify against model_manifest.json",
    )
    parser.add_argument("--assemble", action="store_true", help="concatenate the ONNX shards and record digests")
    parser.add_argument(
        "--record",
        action="store_true",
        help="record digests of model files that a previous --assemble produced (never downloads anything)",
    )
    parser.add_argument("--plan", action="store_true", help="print the commands needed to obtain the models")
    parser.add_argument("--root", default=str(DEFAULT_ROOT))
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)

    if args.plan:
        print("\n".join(plan()))
        return 0
    if args.download:
        try:
            download(Path(args.root))
        except SystemExit:
            raise
        except Exception as error:
            print(f"download failed: {type(error).__name__}: {error}", file=sys.stderr)
            return 2
        print(f"downloaded, assembled and verified {args.root} against model_manifest.json")
    if args.record:
        provenance = record(Path(args.root))
        print(f"recorded digests for {args.root} in {PROVENANCE}")
        if args.json:
            print(json.dumps(provenance, indent=2))
    if args.assemble:
        provenance = assemble(Path(args.root))
        print(f"assembled into {args.root}; digests recorded in {PROVENANCE}")
        if args.json:
            print(json.dumps(provenance, indent=2))
    results = check(Path(args.root))
    ok = all(result.ok for result in results)
    if args.json:
        print(json.dumps({"ok": ok, "files": [result.to_dict() for result in results]}, indent=2))
    else:
        for result in results:
            print(f"{'ok ' if result.ok else 'FAIL'} {result.name}: {result.detail}")
        print(install_note())
        for tool in ("npm", "pip"):
            if not _which(tool):
                print(f"note: {tool} is not on PATH in this environment", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    raise SystemExit(main())


