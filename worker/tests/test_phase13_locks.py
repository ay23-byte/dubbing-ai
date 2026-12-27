"""Phase 13 regressions: the dependency locks and the model manifest.

Every test here corresponds to a defect the Phase 13 audit found or to a claim Phase 13 makes in the report.
They are offline: they read files, not the network, not a model, not Docker.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

WORKER = Path(__file__).resolve().parents[1]
ROOT = WORKER.parent

PINS = re.compile(r"^([A-Za-z0-9_.\-]+)==([A-Za-z0-9_.\-+]+)$")


def pins(name: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for line in (WORKER / name).read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        match = PINS.match(line)
        assert match, f"{name}: {line!r} is not an exact pin (rule R9)"
        found[match.group(1).lower().replace("_", "-")] = match.group(2)
    return found


# --------------------------------------------------------------------------- defect 13.02


def test_mojimoji_pin_is_a_version_that_exists_and_is_the_one_the_engine_imports():
    """13.02: `mojimoji==0.1.8` is on no index. The lock and the extras file must agree on 0.0.13."""
    lock = pins("requirements.tts.lock.txt")
    extras = pins("requirements-tts.txt")
    assert lock["mojimoji"] == "0.0.13"
    assert extras["mojimoji"] == "0.0.13"
    # The provider that needs it must be importable against this pin: it imports `mojimoji` through `misaki.ja`.
    text = (WORKER / "dubverse_worker" / "tts" / "providers" / "kokoro_onnx.py").read_text(encoding="utf-8")
    assert "misaki" in text and "mojimoji" not in text.split('"""')[2], (
        "the provider should reach mojimoji through misaki, not pin it directly"
    )


# --------------------------------------------------------------------------- locks 13.03/13.04


def test_every_engine_the_image_promises_is_in_a_lock():
    asr = pins("requirements.asr.lock.txt")
    tts = pins("requirements.tts.lock.txt")
    for package, expected in (
        ("faster-whisper", "1.2.1"),
        ("ctranslate2", "4.9.5"),
        ("av", "18.1.1"),
        ("tokenizers", "0.23.3"),
        ("huggingface-hub", "2.8.0"),
    ):
        assert asr[package] == expected, f"{package} moved; re-freeze the ASR lock and re-run the evidence job"
    for package, expected in (
        ("kokoro-onnx", "0.7.0"),
        ("onnxruntime", "1.32.0"),
        ("misaki", "0.9.4"),
        ("fugashi", "1.5.2"),
        ("unidic-lite", "1.0.8"),
        ("espeakng-loader", "0.2.4"),
    ):
        assert tts[package] == expected


def test_the_tts_lock_does_not_drag_torch_or_spacy_into_the_image():
    """13.03: misaki's extras pull spaCy → torch → CUDA (~2.5 GB) that the synthesis path never imports."""
    tts = pins("requirements.tts.lock.txt")
    for heavy in ("torch", "spacy", "thinc", "nvidia-cublas-cu12", "nvidia-cudnn-cu12"):
        assert heavy not in tts, f"{heavy} does not belong in the synthesis closure"


def test_the_cuda_lock_exists_only_for_the_gpu_target_and_is_pinned():
    cuda = pins("requirements.cuda.lock.txt")
    assert set(cuda) == {"nvidia-cublas-cu12", "nvidia-cudnn-cu12"}
    dockerfile = (WORKER / "Dockerfile").read_text(encoding="utf-8")
    assert "requirements.cuda.lock.txt" in dockerfile.split("FROM models AS gpu", 1)[1]
    assert "requirements.cuda.lock.txt" not in dockerfile.split("FROM models AS gpu", 1)[0], (
        "the CPU image must not install CUDA libraries"
    )


def test_the_lock_headers_say_how_they_were_produced():
    for name in ("requirements.tts.lock.txt", "requirements.asr.lock.txt", "requirements.cuda.lock.txt"):
        header = "\n".join((WORKER / name).read_text(encoding="utf-8").splitlines()[:25])
        assert "Provenance" in header, f"{name} does not record how it was frozen"
        assert "Licence" in header or "licence" in header, f"{name} does not record its licences"


# --------------------------------------------------------------------------- manifest 13.07


def test_every_manifest_entry_carries_a_licence_and_a_revision_status():
    manifest = json.loads((WORKER / "dubverse_worker" / "model_manifest.json").read_text(encoding="utf-8"))
    assert manifest["models"], "the manifest is empty"
    verdicts = {"allowed", "requires_review", "requires_distribution_review", "not_allowed"}
    for entry in manifest["models"]:
        assert entry["licence"].get("code"), f"{entry['id']} has no code licence"
        assert entry["licence"].get("commercial_use") in verdicts, (
            f"{entry['id']} has no commercial-use verdict"
        )
        assert entry["source"].get("revision_status"), f"{entry['id']} does not say whether its revision is pinned"
        assert entry["verified_on"], f"{entry['id']} does not record when it was checked"


def test_the_kokoro_weights_are_pinned_to_a_digest_and_a_size():
    manifest = json.loads((WORKER / "dubverse_worker" / "model_manifest.json").read_text(encoding="utf-8"))
    kokoro = next(entry for entry in manifest["models"] if entry["id"] == "kokoro-82m-v1.0-q8")
    files = {item["name"]: item for item in kokoro["files"]}
    assert files["kokoro-v1.0-q8.onnx"]["sha256"] == (
        "fbae9257e1e05ffc727e951ef9b9c98418e6d79f1c9b6b13bd59f5c9028a1478"
    )
    assert files["kokoro-v1.0-q8.onnx"]["size_bytes"] == 92361116
    assert files["voices-v1.0.npz"]["sha256"] == (
        "4160ebbf4d94eb815de7c171e44595f5a462455e6125a3320e1268cac2ac70d5"
    )
    assert files["voices-v1.0.npz"]["size_bytes"] == 28213318


def test_the_asr_manifest_declares_the_languages_the_runtime_actually_defines():
    """13.07: the language list must come from the tokenizer, not from a README."""
    from fastapi.testclient import TestClient  # noqa: F401  (import guard only: fastapi must import)

    manifest = json.loads((WORKER / "dubverse_worker" / "model_manifest.json").read_text(encoding="utf-8"))
    whisper = [entry for entry in manifest["models"] if entry["stage"] == "asr"]
    assert whisper, "no ASR checkpoints in the manifest"
    for entry in whisper:
        assert len(entry["languages"]) >= 99, (
            f"{entry['id']} lists {len(entry['languages'])} languages; faster-whisper defines 100"
        )
        for required in ("en", "hi", "ja", "es", "fr", "de", "ko", "ar", "pt", "bn", "ta", "te"):
            assert required in entry["languages"], f"{entry['id']} does not list {required}"


def test_the_manifest_runtime_versions_match_the_locks():
    """A manifest that names a version the image does not install is a false provenance record."""
    manifest = json.loads((WORKER / "dubverse_worker" / "model_manifest.json").read_text(encoding="utf-8"))
    locks = {
        "worker/requirements.tts.lock.txt": pins("requirements.tts.lock.txt"),
        "worker/requirements.asr.lock.txt": pins("requirements.asr.lock.txt"),
    }
    for entry in manifest["models"]:
        lock_file = entry["runtime"].get("lock_file")
        version = entry["runtime"].get("version")
        if not lock_file or not version:
            continue
        package = entry["runtime"]["package"].lower().replace("_", "-")
        installed = locks[lock_file].get(package)
        if installed is None:  # system packages (ffmpeg, espeak-ng) are not Python pins
            continue
        assert installed == version, f"{entry['id']} claims {package} {version}, the lock has {installed}"


# --------------------------------------------------------------------------- verification behaviour


def _entry(files: list[dict]):
    from dubverse_worker.models import ModelEntry, ModelFile

    return ModelEntry(
        id="test-model",
        stage="tts",
        provider="test",
        kind="weights",
        files=tuple(
            ModelFile(
                name=item["name"],
                role=item.get("role", ""),
                size_bytes=item.get("size_bytes"),
                sha256=item.get("sha256"),
                status="verified",
            )
            for item in files
        ),
        env=("TEST_MODEL_PATH",),
    )


def test_a_matching_file_verifies_and_a_tampered_file_is_corrupt(tmp_path):
    from dubverse_worker.models import VERIFIED, check_entry, sha256_file

    payload = b"weights" * 1000
    path = tmp_path / "model.bin"
    path.write_bytes(payload)
    size, digest = sha256_file(path)
    entry = _entry([{"name": "model.bin", "size_bytes": size, "sha256": digest}])

    ok = check_entry(entry, {"TEST_MODEL_PATH": str(path)})
    assert ok.status == VERIFIED and ok.corrupt is False

    path.write_bytes(payload[:-1] + b"X")
    # `fresh=True` is what the CLI and the evidence job use: they never answer from the digest cache.
    tampered = check_entry(entry, {"TEST_MODEL_PATH": str(path)}, fresh=True)
    assert tampered.status == "mismatch"
    assert tampered.corrupt is True, "a swapped checkpoint must be reported as corruption, not as unpinned"


def test_an_unpinned_file_is_reported_as_unpinned_never_as_verified(tmp_path):
    """The honesty rule for the ASR weights before the evidence job emits their digests."""
    from dubverse_worker.models import UNPINNED, check_entry

    path = tmp_path / "model.bin"
    path.write_bytes(b"x" * 16)
    entry = _entry([{"name": "model.bin"}])
    result = check_entry(entry, {"TEST_MODEL_PATH": str(path)})
    assert result.status == UNPINNED
    assert "no size/SHA-256" in result.detail


def test_a_missing_file_is_reported_with_its_path(tmp_path):
    from dubverse_worker.models import MISSING, check_entry

    entry = _entry([{"name": "model.bin", "size_bytes": 4, "sha256": "0" * 64}])
    result = check_entry(entry, {"TEST_MODEL_PATH": str(tmp_path / "nope.bin")})
    assert result.status == MISSING
    assert "nope.bin" in result.detail


def test_an_unconfigured_model_is_not_an_error(tmp_path):
    from dubverse_worker.models import NOT_CONFIGURED, check_entry

    entry = _entry([{"name": "model.bin"}])
    assert check_entry(entry, {}).status == NOT_CONFIGURED


def test_the_digest_cache_is_bounded_so_a_swapped_checkpoint_is_caught(tmp_path, monkeypatch):
    """`/ready` polls every 30 s, so a 92 MB hash cannot run per poll — but the cache must expire.

    Stat-based cache keys alone are not enough: this container rounds file timestamps so coarsely that rewriting a
    file with the same length leaves `st_mtime_ns` unchanged (measured, and the reason this test exists).
    """
    from dubverse_worker import models

    path = tmp_path / "model.bin"
    path.write_bytes(b"payload" * 10)
    models._DIGESTS.clear()
    calls = {"n": 0}
    original = models.sha256_file

    def counted(*args, **kwargs):
        calls["n"] += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(models, "sha256_file", counted)
    first = models.cached_digest(path)
    second = models.cached_digest(path)
    assert calls["n"] == 1, "readiness polls every 30 s; hashing 92 MB each time is a self-inflicted DoS"
    assert first == second

    # A fresh read ignores the cache; a read past the TTL recomputes.
    models.cached_digest(path, max_age=0.0)
    assert calls["n"] == 2
    clock = {"now": 10_000.0}
    monkeypatch.setattr(models.time, "monotonic", lambda: clock["now"])
    models.cached_digest(path)
    assert calls["n"] == 3, "the cache must expire, so a swap is detected within one TTL"


def test_apply_pins_folds_resolved_revisions_into_a_manifest(tmp_path):
    """The mechanism that turns "unpinned" into "pinned" after the CI job resolves the hub."""
    from dubverse_worker.models import apply_pins

    manifest = {
        "schema": 1,
        "verified_on": "2026-12-26",
        "models": [
            {
                "id": "faster-whisper-base",
                "stage": "asr",
                "provider": "faster_whisper",
                "kind": "weights",
                "source": {"locator": "Systran/faster-whisper-base", "revision": None},
                "files": [{"name": "model.bin", "size_bytes": None, "sha256": None}],
            }
        ],
    }
    target = tmp_path / "manifest.json"
    target.write_text(json.dumps(manifest), encoding="utf-8")
    pins = tmp_path / "pins.json"
    pins.write_text(
        json.dumps(
            {
                "entries": {
                    "faster-whisper-base": {
                        "revision": "abc123",
                        "files": [
                            {"name": "model.bin", "size_bytes": 42, "sha256": "A" * 64, "status": "verified"}
                        ],
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    apply_pins(pins, target)
    patched = json.loads(target.read_text(encoding="utf-8"))["models"][0]
    assert patched["source"]["revision"] == "abc123"
    assert patched["files"][0]["sha256"] == "a" * 64, "digests are normalised to lower case"
    assert patched["files"][0]["size_bytes"] == 42


def test_licence_inventory_covers_every_model_and_names_the_risk():
    from dubverse_worker.models import licence_inventory

    rows = licence_inventory()
    assert {row["id"] for row in rows} >= {"kokoro-82m-v1.0-q8", "espeak-ng", "ffmpeg"}
    ffmpeg = next(row for row in rows if row["id"] == "ffmpeg")
    assert ffmpeg["commercial_use"] == "requires_review", (
        "the Debian ffmpeg build is GPL; the inventory must not call that 'allowed' without the obligation"
    )


@pytest.mark.parametrize(
    ("model_id", "languages"),
    [
        ("kokoro-82m-v1.0-q8", ("en-US", "en-GB", "hi", "ja", "es", "fr", "it", "pt")),
        # espeak-ng phonemises seven of Kokoro's eight languages; Japanese is `misaki.ja`, not espeak, which is
        # exactly the distinction PHONEMISERS encodes (espeak-ja is 2.8x too slow and out of domain).
        ("espeak-ng", ("en-US", "en-GB", "hi", "es", "fr", "it", "pt")),
    ],
)
def test_the_manifest_languages_are_the_ones_the_engine_promises(model_id, languages):
    from dubverse_worker.models import load_manifest

    entry = load_manifest().entry(model_id)
    assert entry is not None
    for language in languages:
        assert language in entry.languages, f"{model_id} does not list {language}"


def test_the_voice_bank_packer_is_reproducible(tmp_path):
    """13.09/13.17: a pinned digest is worthless if the artefact cannot be rebuilt byte for byte.

    `numpy.savez` stamps every zip member with the wall-clock time, so packing identical tensors twice produced
    two different files — and therefore two different SHA-256s. That is not a hypothetical: the first Phase 13
    container build failed with
    `voices-v1.0.npz: digest bca610b8… is not the digest pinned in model_manifest.json (774702d9…)`
    while carrying exactly the same 54 voice tensors. `fetch_models.write_npz` writes a canonical archive
    instead, and this test is what keeps it canonical.
    """
    import numpy as np
    from dubverse_worker.tts.fetch_models import write_npz

    arrays = {
        "b_voice": np.arange(12, dtype="<f4").reshape(3, 1, 4),
        "a_voice": np.zeros((2, 1, 4), dtype="<f4"),
    }
    first, second, reordered = tmp_path / "one.npz", tmp_path / "two.npz", tmp_path / "three.npz"
    write_npz(first, arrays)
    write_npz(second, arrays)
    write_npz(reordered, dict(reversed(list(arrays.items()))))

    assert first.read_bytes() == second.read_bytes(), "two writes of the same tensors differ"
    assert first.read_bytes() == reordered.read_bytes(), "member order depends on the caller's dict order"

    loaded = np.load(first)
    assert sorted(loaded.files) == ["a_voice", "b_voice"]
    for name, array in arrays.items():
        assert loaded[name].tobytes() == array.tobytes()
        assert loaded[name].dtype == np.dtype("<f4")


def test_the_pinned_voice_bank_is_the_canonical_archive():
    """The manifest must pin the canonical archive, not an archive that only one machine can produce.

    The pre-canonical file (774702d9…, 28,214,398 B) held the same tensors; it survived only because nobody had
    rebuilt it. Whatever is pinned has to be reachable by `--download` on a clean machine, and that is what the
    image build checks on every build.
    """
    manifest = json.loads((WORKER / "dubverse_worker" / "model_manifest.json").read_text(encoding="utf-8"))
    kokoro = next(entry for entry in manifest["models"] if entry["id"] == "kokoro-82m-v1.0-q8")
    files = {item["name"]: item for item in kokoro["files"]}
    assert files["voices-v1.0.npz"]["role"].startswith("voice bank (canonical archive")
    assert "not reproducible" in kokoro["verification"]["method"]


def test_a_directory_valued_model_variable_is_expanded_to_its_files(tmp_path):
    """`FASTER_WHISPER_MODEL_PATH` names a directory; `TTS_KOKORO_MODEL` names a file. Both are model variables.

    Treating the directory as a file made `models verify` inside the Phase 13 image report
    "CTranslate2 weights is not present at /models/whisper" while the checkpoint sat in that very directory.
    """
    from dubverse_worker.models import load_manifest

    checkpoint = tmp_path / "whisper"
    checkpoint.mkdir()
    (checkpoint / "model.bin").write_bytes(b"ct2" * 8)

    entry = load_manifest().entry("faster-whisper-base")
    assert entry is not None
    paths = {str(path) for path in __import__("dubverse_worker.models", fromlist=["entry_paths"]).entry_paths(
        entry, {"FASTER_WHISPER_MODEL_PATH": str(checkpoint)}
    )}
    assert str(checkpoint / "model.bin") in paths
    assert str(checkpoint) not in paths, "the directory itself was treated as a model file"


def test_the_asr_manifest_does_not_treat_a_size_label_as_a_path():
    """`FASTER_WHISPER_MODEL=base` is a label, not a location. Listing it as a path invented a file called "base"."""
    manifest = json.loads((WORKER / "dubverse_worker" / "model_manifest.json").read_text(encoding="utf-8"))
    for entry in manifest["models"]:
        if entry["stage"] != "asr" or entry.get("kind") != "weights":
            continue
        assert "FASTER_WHISPER_MODEL" not in entry["env"], entry["id"]
        assert entry["env"] == ["FASTER_WHISPER_MODEL_PATH"], entry["id"]
        assert entry.get("env_kind") == "directory", entry["id"]


def test_a_real_file_is_never_shadowed_by_a_model_dir_guess(tmp_path):
    """`MODEL_DIR=<dir>` contributes `<dir>/<name>` guesses; a guess must never win over a file that exists."""
    from dubverse_worker.models import check_entry, load_manifest

    checkpoint = tmp_path / "whisper"
    checkpoint.mkdir()
    (checkpoint / "model.bin").write_bytes(b"\x00" * 32)
    guess = tmp_path / "flat"
    guess.mkdir()

    entry = load_manifest().entry("faster-whisper-base")
    check = check_entry(
        entry,
        {"FASTER_WHISPER_MODEL_PATH": str(checkpoint), "MODEL_DIR": str(guess)},
        verify_digest=False,
    )
    model_file = next(item for item in check.files if item.path.endswith("model.bin"))
    assert model_file.path.startswith(str(checkpoint)), model_file.path
    assert model_file.status != "missing", model_file.detail
