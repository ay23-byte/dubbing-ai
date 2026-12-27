"""The worker image's dependency contract.

The Phase 12 deploy workflow tried to build the worker image for the first time and failed:

    pip install -r requirements.lock.txt  ->  exit code 1

Two independent causes, both invisible until something actually built the image:

1. `requirements.lock.txt` is a freeze of the *development* virtualenv, so it drags pytest, ruff, httpx and
   pgserver into a production image.
2. It was frozen on Python 3.11 while the Dockerfile said `python:3.12-slim`; `pocketsphinx==5.1.1` has no cp312
   wheel, so pip fell back to the source distribution and asked for a compiler a slim image does not have.

This module is the guard for both, and it is offline: it reads the lock files and the Dockerfile as text.
"""

from __future__ import annotations

import re
from pathlib import Path

WORKER = Path(__file__).resolve().parents[1]
ROOT = WORKER.parent

PINS = re.compile(r"^([A-Za-z0-9_.\-]+)==([A-Za-z0-9_.\-+]+)$")

#: Packages that belong to the developer's environment, never to a running worker.
DEV_ONLY = {"pytest", "ruff", "iniconfig", "pluggy", "httpx", "pgserver", "pgserver-tools"}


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


def test_the_runtime_lock_is_pinned_and_has_no_development_tools():
    runtime = read_pins("requirements.runtime.lock.txt")
    assert runtime, "the runtime lock is empty"
    leaked = DEV_ONLY & set(runtime)
    assert not leaked, f"development-only packages in the image lock: {sorted(leaked)}"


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


def test_the_runtime_lock_covers_every_declared_runtime_dependency():
    """`requirements.txt` is the intent; the lock is the realisation. Every name in the former must be in the latter."""
    declared = {
        line.split("=", 1)[0].split("[", 1)[0].strip().lower().replace("_", "-")
        for line in (WORKER / "requirements.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith(("#", "-"))
    }
    missing = sorted(declared - set(read_pins("requirements.runtime.lock.txt")))
    assert not missing, f"declared runtime dependencies missing from the image lock: {missing}"


def test_the_image_installs_the_runtime_lock_on_a_python_that_has_wheels_for_it():
    dockerfile = (WORKER / "Dockerfile").read_text(encoding="utf-8")
    assert "requirements.runtime.lock.txt" in dockerfile
    assert "pip install --no-cache-dir -r requirements.runtime.lock.txt" in dockerfile
    # The development lock must not be installed in the image.
    assert "pip install --no-cache-dir -r requirements.lock.txt" not in dockerfile

    base = re.search(r"^FROM python:(\d+)\.(\d+)-slim", dockerfile, re.MULTILINE)
    assert base, "the worker image must pin a slim Python base image"
    # 3.11 is the interpreter the runtime lock was frozen from. Moving to 3.12 requires re-freezing the lock
    # (and re-checking that pocketsphinx and av publish wheels for it).
    assert base.group(0) == "FROM python:3.11-slim", (
        "the base image moved; re-freeze worker/requirements.runtime.lock.txt for the new interpreter and "
        "confirm every pin has a wheel for it"
    )
    assert "USER worker" in dockerfile, "the image must not run as root"
    assert "HEALTHCHECK" in dockerfile


def test_the_synthesis_extras_are_not_silently_included():
    """They are ~200 MB and, as of this release, not installable as written — so the image must not claim them."""
    dockerfile = (WORKER / "Dockerfile").read_text(encoding="utf-8")
    lock = read_pins("requirements.runtime.lock.txt")
    assert not {"kokoro-onnx", "onnxruntime"} & set(lock)
    assert "requirements-tts" in dockerfile, "the Dockerfile must state why synthesis extras are absent"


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
