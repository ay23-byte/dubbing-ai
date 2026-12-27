# Media worker image.
#
# Build:  docker build -f worker/Dockerfile -t dubverse-worker:dev .
# Run:    docker run --env-file .env.local -p 8081:8081 dubverse-worker:dev
#
# Licence note (rule R8): the `ffmpeg` package in Debian is built with GPL components (libx264).
# That is acceptable for internal/dev use, but a commercial distribution must use an LGPL build
# (`--disable-gpl`, no libx264/libx265) or a licensed build — see docs/ARCHITECTURE.md §2.3.
# Replace the apt line with a COPY of an LGPL ffmpeg before shipping.

# Python 3.11, not 3.12: the runtime lock in this directory was frozen from a 3.11 interpreter, and every pin
# in it has a cp311 manylinux wheel. On 3.12 `pocketsphinx==5.1.1` falls back to its source distribution, which
# needs a compiler and cmake that a slim image does not carry — that is exactly how the Phase 12 deploy build
# failed (run 52116390219, job "Build and push images"). `worker/tests/test_container_lock.py` keeps these two
# facts from drifting apart again.
FROM python:3.11-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    WORKER_PORT=8081 \
    WORK_DIR=/work

# ffmpeg + ffprobe are the only system dependencies the pipeline needs.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Dependencies first so a code change does not invalidate the layer.
#
# The *runtime* lock, not the development lock: pytest, ruff, httpx, pgserver and iniconfig belong to the
# developer's virtualenv and must not ship in an image that runs customer media.
COPY worker/requirements.txt worker/requirements.runtime.lock.txt ./
RUN pip install --no-cache-dir -r requirements.runtime.lock.txt

COPY worker/dubverse_worker ./dubverse_worker
COPY db ./db

RUN useradd --create-home --uid 10001 worker \
 && mkdir -p /work \
 && chown -R worker:worker /work /app
USER worker

EXPOSE 8081

# Readiness, not liveness: an orchestrator must not route work to an unconfigured worker.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8081/ready', timeout=4).status==200 else 1)"

ENTRYPOINT ["python", "-m", "dubverse_worker"]

# NOTE — synthesis extras are deliberately not in this image.
#
# `worker/requirements-tts.txt` (kokoro-onnx, onnxruntime, misaki, …) is an optional ~200 MB install that a
# transcribe/translate-only deployment must not carry. It is also, as of this release, **not installable as
# written** (`mojimoji==0.1.8` does not exist on PyPI; the newest published version is 0.1.3b1), so it cannot be
# added to this Dockerfile honestly until that file is resolved and lock-verified. A deployment that renders
# speech needs either a worker image built from a correct extras lock or a hosted TTS provider. Recorded as P-11
# in docs/PHASE_12_RELEASE_REPORT.md rather than papered over here.
