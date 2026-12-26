# Media worker image.
#
# Build:  docker build -f worker/Dockerfile -t dubverse-worker:dev .
# Run:    docker run --env-file .env.local -p 8081:8081 dubverse-worker:dev
#
# Licence note (rule R8): the `ffmpeg` package in Debian is built with GPL components (libx264).
# That is acceptable for internal/dev use, but a commercial distribution must use an LGPL build
# (`--disable-gpl`, no libx264/libx265) or a licensed build — see docs/ARCHITECTURE.md §2.3.
# Replace the apt line with a COPY of an LGPL ffmpeg before shipping.

FROM python:3.12-slim AS base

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
COPY worker/requirements.txt worker/requirements.lock.txt ./
RUN pip install --no-cache-dir -r requirements.lock.txt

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
