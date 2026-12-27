"""The worker image's dependency contract.

The Phase 12 deploy workflow tried to build the worker image for the first time and failed:

    pip install -r requirements.lock.txt  ->  exit code 1

Two independent causes, both invisible until something actually built the image:

1. `requirements.lock.txt` is a freeze of the *development* virtualenv, so it drags pytest, ruff, httpx and
   pgserver into a production image.
2. It was frozen on Python 3.11 while the Dockerfile said `python:3.12-slim`; `pocketsphinx==5.1.1` has no cp312
   wheel, so pip fell back to the source distribution and asked for a compiler a slim image does not have.

Phase 13 then had to answer the follow-on question: the image still contained **no AI engine at all** — no
onnxruntime, no CTranslate2, no Kokoro — and the synthesis extras were not installable (`mojimoji==0.1.8`
exists on no index). The locks and the Dockerfile now carry the engines, so this module grew guards for the new
contract as well:

  * three pinned closures (runtime, ASR, TTS) installed into one interpreter, with `pip check` in the image;
  * ffmpeg, ffprobe, espeak-ng and libgomp1 present as system dependencies;
  * a GPU target that adds the CUDA libraries CTranslate2 dlopens — and that is never described as verified;
  * an entrypoint that points the engines at weights that are *present* and never invents one.

The module stays offline: it reads the lock files and the Dockerfile as text.
"""

from __future__ import annotations

import re
from pathlib import Path

WORKER = Path(__file__).resolve().parents[1]
ROOT = WORKER.parent

PINS = re.compile(r"^([A-Za-z0-9_.\-]+)==([A-Za-z0-9_.\-+]+)$")

#: Packages that belong to the developer's environment, never to a running worker.
DEV_ONLY = {"pytest", "ruff", "iniconfig", "pluggy", "httpx", "pgserver", "pgserver-tools"}

#: The three closures the image installs. Order matters only for the comment above the install line.
LOCKS = ("requirements.runtime.lock.txt", "requirements.asr.lock.txt", "requirements.tts.lock.txt")


def read_pins(name: str) -> dict[str, str]:
    pins: dict[str, str] = {}
    for line in (WORKER / name).read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        match = PINS.match(line)
        assert match, f"{name}: {line!r} is not an exact pin (rule R9)"
        pins[match.group(1).lower().replace("_", "-")] = match.group(2)
    return pins


def dockerfile() -> str:
    return (WORKER / "Dockerfile").read_text(encoding="utf-8")


def test_the_runtime_lock_is_pinned_and_has_no_development_tools():
    runtime = read_pins("requirements.runtime.lock.txt")
    assert runtime, "the runtime lock is empty"
    leaked = DEV_ONLY & set(runtime)
    assert not leaked, f"development-only packages in the image lock: {sorted(leaked)}"


def test_the_engine_locks_are_pinned_and_free_of_development_tools():
    for name in ("requirements.asr.lock.txt", "requirements.tts.lock.txt"):
        pins = read_pins(name)
        assert pins, f"{name} is empty"
        leaked = DEV_ONLY & set(pins)
        assert not leaked, f"development-only packages in {name}: {sorted(leaked)}"


def test_the_runtime_lock_agrees_with_the_development_lock():
    """Two locks must not disagree about a version: that is how an image runs different code than the tests."""
    runtime = read_pins("requirements.runtime.lock.txt")
    dev = read_pins("requirements.lock.txt")
    mismatched = {
        name: (version, dev[name]) for name, version in runtime.items() if name in dev and dev[name] != version
    }
    assert not mismatched, f"runtime and development locks disagree: {mismatched}"
    # Every runtime pin must appear in the development lock: a package that the developer venv does not have is
    # a package the test suite has never exercised.
    unknown = sorted(set(runtime) - set(dev))
    assert not unknown, f"runtime lock pins packages the development environment lacks: {unknown}"


def test_the_engine_locks_agree_with_the_runtime_lock_on_shared_pins():
    """The three closures are installed into one interpreter, so a shared pin must be the same version in all."""
    runtime = read_pins("requirements.runtime.lock.txt")
    for name in ("requirements.asr.lock.txt", "requirements.tts.lock.txt"):
        pins = read_pins(name)
        mismatched = {
            package: (version, runtime[package])
            for package, version in pins.items()
            if package in runtime and runtime[package] != version
        }
        assert not mismatched, f"{name} and the runtime lock disagree about a shared pin: {mismatched}"


def test_the_two_engine_locks_agree_with_each_other():
    """onnxruntime, numpy, protobuf and friends appear in both closures; two versions would be a broken image."""
    asr = read_pins("requirements.asr.lock.txt")
    tts = read_pins("requirements.tts.lock.txt")
    shared = set(asr) & set(tts)
    # numpy is deliberately absent from the TTS lock: kokoro-onnx needs it, the runtime lock supplies it (2.4.6,
    # the same version the ASR lock pins), and duplicating it would create a second place to get it wrong.
    assert {"onnxruntime", "protobuf", "flatbuffers"} <= shared, f"expected shared pins are missing: {sorted(shared)}"
    mismatched = {name: (tts[name], asr[name]) for name in shared if tts[name] != asr[name]}
    assert not mismatched, f"ASR and TTS locks disagree: {mismatched}"


def test_the_runtime_lock_covers_every_declared_runtime_dependency():
    """`requirements.txt` is the intent; the lock is the realisation. Every name in the former must be in the latter."""
    declared = {
        line.split("=", 1)[0].split("[", 1)[0].strip().lower().replace("_", "-")
        for line in (WORKER / "requirements.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith(("#", "-"))
    }
    missing = sorted(declared - set(read_pins("requirements.runtime.lock.txt")))
    assert not missing, f"declared runtime dependencies missing from the image lock: {missing}"


def test_the_tts_extras_file_pins_only_versions_that_exist():
    """The Phase 12 blocker, as a test: `mojimoji==0.1.8` is on no index, and the old note named a beta that does
    not exist either. Every direct dependency here must be exactly the version the lock resolves."""
    text = (WORKER / "requirements-tts.txt").read_text(encoding="utf-8")
    pins = read_pins("requirements.tts.lock.txt")
    direct: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.split("#", 1)[0].strip()
        if not stripped:
            continue
        match = PINS.match(stripped)
        assert match, f"requirements-tts.txt: {stripped!r} is not an exact pin"
        direct[match.group(1).lower().replace("_", "-")] = match.group(2)
    assert direct["mojimoji"] == "0.0.13", "mojimoji 0.0.13 is the only published release the engine can use"
    # The file's comments are *allowed* to quote the version that never existed (they explain the blocker); no
    # requirement line may pin it.
    pin_lines = [line.split("#", 1)[0].strip() for line in text.splitlines()]
    assert not [
        line for line in pin_lines if line.startswith(("mojimoji==0.1.8", "mojimoji==0.1.3b1"))
    ], "an unpublished mojimoji version is back in the requirements (not just the comments)"
    disagreeing = {name: (version, pins.get(name)) for name, version in direct.items() if pins.get(name) != version}
    assert not disagreeing, f"requirements-tts.txt disagrees with the lock: {disagreeing}"


def test_the_asr_extras_file_pins_only_versions_that_are_in_the_lock():
    text = (WORKER / "requirements-asr.txt").read_text(encoding="utf-8")
    pins = read_pins("requirements.asr.lock.txt")
    for line in text.splitlines():
        stripped = line.split("#", 1)[0].strip()
        if not stripped:
            continue
        match = PINS.match(stripped)
        assert match, f"requirements-asr.txt: {stripped!r} is not an exact pin"
        name = match.group(1).lower().replace("_", "-")
        assert pins.get(name) == match.group(2), f"requirements-asr.txt pins {name} at a version the lock lacks"


def test_the_image_installs_all_three_locks_on_a_python_that_has_wheels_for_them():
    text = dockerfile()
    for lock in LOCKS:
        assert lock in text, f"the image does not install {lock}"
        assert f"pip install --no-cache-dir -r {lock}" in text, f"{lock} is copied but not installed"
    assert "pip check" in text, "the image must prove the three closures are mutually consistent"
    assert "pip install --no-cache-dir -r requirements.lock.txt" not in text, "the development lock is in the image"

    base = re.search(r"^FROM \$\{PYTHON_IMAGE\} AS runtime", text, re.MULTILINE)
    assert base, "the worker image must build on the pinned PYTHON_IMAGE stage"
    assert "ARG PYTHON_IMAGE=python:3.11-slim" in text, (
        "3.11 is the interpreter all three locks were frozen from; moving it requires re-freezing and re-checking "
        "that pocketsphinx, av, ctranslate2 and onnxruntime publish wheels for the new interpreter"
    )
    assert "USER worker" in text, "the image must not run as root"
    assert "HEALTHCHECK" in text
    # The GPU stage must drop back to the unprivileged user before it runs anything.
    gpu = text.split("FROM models AS gpu", 1)[1]
    assert "USER worker" in gpu, "the GPU stage must not run as root"
    assert gpu.index("USER root") < gpu.index("USER worker")


def test_the_image_carries_the_media_and_phonemiser_binaries():
    """Task 13.14/13.15: ffmpeg *and* ffprobe, plus espeak-ng and the OpenMP runtime the engines link against."""
    text = dockerfile()
    apt = re.search(r"apt-get install -y --no-install-recommends \\\n(.*?)&& rm -rf /var/lib/apt/lists/\*", text, re.S)
    assert apt, "the image installs no system packages"
    installed = set(apt.group(1).replace("\\", " ").split())
    for package in ("ffmpeg", "espeak-ng", "libgomp1", "ca-certificates"):
        assert package in installed, f"{package} is missing from the image"
    # `ffprobe` ships in the ffmpeg package; it is *proven* to run by the evidence workflow, which probes the
    # rendered file with it and records the stream list. The guard here is that the job is wired to do so.
    workflow = (ROOT / ".github" / "workflows" / "phase13-inference.yml").read_text(encoding="utf-8")
    assert "--require render" in workflow, "the evidence job must require the render stage"
    assert "--require asr" in workflow and "--require tts" in workflow


def test_the_gpu_target_installs_the_cuda_runtime_and_never_claims_verification():
    text = dockerfile()
    assert "FROM models AS gpu" in text
    assert "requirements.cuda.lock.txt" in text
    cuda = read_pins("requirements.cuda.lock.txt")
    assert {"nvidia-cublas-cu12", "nvidia-cudnn-cu12"} <= set(cuda)
    assert "LD_LIBRARY_PATH" in text, "CTranslate2 dlopens cuBLAS/cuDNN; without the path it finds nothing"
    # The Dockerfile must say, in the file itself, that GPU inference is unverified.
    gpu_block = text.split("FROM models AS gpu", 1)[1].lower()
    assert "unverified" in gpu_block, "the GPU stage must state that inference on it has never been verified"


def test_the_entrypoint_points_at_present_weights_and_invents_none():
    script = (WORKER / "docker-entrypoint.sh").read_text(encoding="utf-8")
    assert "TTS_KOKORO_MODEL" in script and "FASTER_WHISPER_MODEL_PATH" in script
    for forbidden in ("curl", "wget", "pip install", "http://", "https://"):
        assert forbidden not in script, f"the entrypoint must not fetch or install anything ({forbidden})"
    # Every export is guarded by a file test, so a variable is only set when the weights are genuinely present.
    lines = [line.strip() for line in script.splitlines()]
    for index, line in enumerate(lines):
        guarded = ("export TTS_KOKORO_MODEL=", "export TTS_KOKORO_VOICES=", "export FASTER_WHISPER_MODEL_PATH=")
        if line.startswith(guarded):
            guard = " ".join(lines[max(0, index - 1) : index + 1])
            assert "-f " in guard, f"unguarded export: {line}"
    assert dockerfile().count("worker-entrypoint") >= 2, "the entrypoint must be installed and used as ENTRYPOINT"


def test_the_models_argument_is_opt_in_and_verified():
    text = dockerfile()
    assert "ARG FETCH_MODELS=0" in text, "baking weights into the image must be opt-in"
    assert "fetch_models --download" in text
    assert "fetch_models --check" in text, "a baked model must be verified in the same layer that fetched it"
    assert "model_manifest.json" in (WORKER / "dubverse_worker" / "tts" / "fetch_models.py").read_text(
        encoding="utf-8"
    )


def test_the_deploy_workflow_cannot_deploy_from_a_tag_push():
    """A pushed tag may build images; only a human may migrate or deploy a database."""
    workflow = (ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
    lines = workflow.splitlines()
    for job in ("migrate", "deploy", "smoke"):
        start = lines.index(f"  {job}:")
        block: list[str] = []
        for line in lines[start + 1 :]:
            if line.startswith("  ") and not line.startswith("    "):
                break  # next top-level job
            block.append(line)
        assert any("github.event_name == 'workflow_dispatch'" in line for line in block), (
            f"{job} must be reachable only from a manual dispatch, not from a tag push"
        )


def _cpu_stage_environment() -> dict[str, str]:
    """The ENV block of the `cpu` stage, parsed as a mapping."""
    text = (WORKER / "Dockerfile").read_text(encoding="utf-8")
    start = text.index("FROM models AS cpu")
    end = text.index("FROM models AS gpu")
    block = text[start:end]
    env: dict[str, str] = {}
    for statement in re.finditer(r"^ENV ((?:.|\n)*?)(?=\n[A-Z]|\n\n|\n#)", block, re.MULTILINE):
        for token in statement.group(1).replace("\\\n", " ").split():
            if "=" in token:
                name, value = token.split("=", 1)
                env[name] = value
    return env


def test_the_image_wires_the_models_it_bakes():
    """A baked checkpoint the engine cannot find is a very expensive way to ship nothing.

    Phase 13's own container job found this: the image downloaded faster-whisper and stored it in
    `/models/whisper`, set `WHISPER_MODEL_DIR` — a name no Python module reads — and the capability matrix then
    reported ASR unavailable *inside an image that contained the model*. The wiring variables are now declared in
    the stage's ENV, so a tool that bypasses the entrypoint sees them too.
    """
    env = _cpu_stage_environment()
    assert env.get("FASTER_WHISPER_MODEL_PATH") == "/models/whisper"
    assert env.get("TTS_KOKORO_MODEL", "").endswith("kokoro-v1.0-q8.onnx")
    assert env.get("TTS_KOKORO_VOICES", "").endswith("voices-v1.0.npz")
    # the size label the provider reports comes from the build arg, not from a hard-coded default
    assert env.get("FASTER_WHISPER_MODEL") == "${WHISPER_MODEL}"


def test_the_gpu_target_wires_the_same_models():
    text = (WORKER / "Dockerfile").read_text(encoding="utf-8")
    gpu = text[text.index("FROM models AS gpu"):]
    for variable in ("TTS_KOKORO_MODEL", "TTS_KOKORO_VOICES", "FASTER_WHISPER_MODEL_PATH"):
        assert f"{variable}=" in gpu, f"the gpu target does not set {variable}"


def test_every_model_variable_the_image_sets_is_read_somewhere():
    """No variable that nothing reads. `WHISPER_MODEL_DIR` was exactly that kind of dead letter."""
    names = {name for name in _cpu_stage_environment() if "MODEL" in name or "VOICES" in name}
    assert names, "the cpu stage sets no model variables at all"
    sources = [path.read_text(encoding="utf-8") for path in (WORKER / "dubverse_worker").rglob("*.py")]
    sources.append((WORKER / "docker-entrypoint.sh").read_text(encoding="utf-8"))
    haystack = "\n".join(sources)
    unread = sorted(name for name in names if name not in haystack)
    assert not unread, f"{unread} are set by the image but read by nobody"


def test_the_entrypoint_adopts_a_present_model_and_drops_a_missing_one(tmp_path):
    """The entrypoint is the second layer: it repairs a default that does not match what is actually mounted."""
    import os
    import subprocess

    script = WORKER / "docker-entrypoint.sh"
    kokoro = tmp_path / "kokoro"
    kokoro.mkdir()
    (kokoro / "kokoro-v1.0-q8.onnx").write_bytes(b"onnx")
    (kokoro / "voices-v1.0.npz").write_bytes(b"npz")
    whisper = tmp_path / "whisper"
    whisper.mkdir()
    (whisper / "model.bin").write_bytes(b"ct2")

    def run(**env):
        merged = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "TTS_MODEL_DIR": str(kokoro),
            "WHISPER_MODEL_DIR": str(whisper),
        }
        merged.update(env)
        completed = subprocess.run(
            ["/bin/sh", str(script), "env"],
            env={k: v for k, v in merged.items() if v is not None},
            capture_output=True,
            text=True,
            check=True,
        )
        return dict(line.split("=", 1) for line in completed.stdout.splitlines() if "=" in line)

    adopted = run()
    assert adopted["TTS_KOKORO_MODEL"] == str(kokoro / "kokoro-v1.0-q8.onnx")
    assert adopted["TTS_KOKORO_VOICES"] == str(kokoro / "voices-v1.0.npz")
    assert adopted["FASTER_WHISPER_MODEL_PATH"] == str(whisper)

    # an operator's working path wins over the default layout
    explicit = run(TTS_KOKORO_MODEL=str(whisper / "model.bin"))
    assert explicit["TTS_KOKORO_MODEL"] == str(whisper / "model.bin")

    # a stale default must not survive: "configured" has to mean "openable"
    empty = tmp_path / "nothing-here"
    empty.mkdir()
    stale = run(TTS_MODEL_DIR=str(empty), TTS_KOKORO_MODEL="/models/kokoro/kokoro-v1.0-q8.onnx")
    assert "TTS_KOKORO_MODEL" not in stale, "a default pointing at an absent file was kept"
