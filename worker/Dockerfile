# Media worker image — the one that actually runs models.
#
# Phase 12 shipped this image without a single AI engine in it: `requirements.runtime.lock.txt` has no
# onnxruntime, no CTranslate2 and no Kokoro, and the file ended with a note explaining that the synthesis extras
# were "not installable as written". Phase 13 fixes that, and this Dockerfile is where the fix is delivered:
#
#   * three independent, pinned closures — runtime, ASR (faster-whisper/CTranslate2) and TTS (Kokoro + misaki) —
#     installed into the *same* interpreter, verified together with `pip check` in CI;
#   * ffmpeg **and** ffprobe, plus espeak-ng, as system dependencies, both verified by the evidence job;
#   * an optional build step that bakes the checked-in model manifest's weights into `/models`, so the running
#     container needs no egress and no "download on first request" surprise;
#   * an optional `gpu` target that adds the CUDA runtime libraries CTranslate2 dlopens, on the same base image.
#
# Build (CPU, default — this is the image CI tests):
#   docker build -f worker/Dockerfile -t dubverse-worker:cpu .
# Build with models baked in (weights verified against worker/dubverse_worker/model_manifest.json):
#   docker build -f worker/Dockerfile --target cpu \
#     --build-arg FETCH_MODELS=1 --build-arg WHISPER_MODEL=small -t dubverse-worker:cpu-models .
# Build the GPU variant (built in CI; GPU *inference* is unverified — no GPU here):
#   docker build -f worker/Dockerfile --target gpu -t dubverse-worker:gpu .
#
# Licence note (rule R8): Debian's `ffmpeg` is built with GPL components (libx264/libx265). That obliges the
# distributor to offer corresponding source. docs/PHASE_13_REPORT.md §6 records the obligation and the
# licence-compliant LGPL packaging option (`--disable-gpl`, no libx264/libx265, `mpeg4`/`aac` encoders or a
# separately licensed build). espeak-ng is GPL-3.0 and is used as a *phonemiser*: it is an unmodified separate
# program invoked through its shared library, and no espeak voice is ever delivered to a customer.

ARG PYTHON_IMAGE=python:3.11-slim

# Python 3.11, not 3.12: every pin in the three locks resolves to a cp311 manylinux wheel (or is pure Python), and
# `pocketsphinx==5.1.1` — still in the runtime lock — publishes cp311 wheels only. Moving the interpreter requires
# re-freezing all three locks; `worker/tests/test_container_lock.py` fails if this line and the locks drift apart.
FROM ${PYTHON_IMAGE} AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    WORKER_PORT=8081 \
    WORK_DIR=/work \
    MODEL_DIR=/models

# ffmpeg + ffprobe: the renderer resolves both and refuses with MEDIA_TOOLCHAIN_MISSING if either is absent.
# espeak-ng: the phonemiser Kokoro needs for six of its eight languages (the espeakng-loader wheel ships its own
# copy, but having the system binary makes the datapath debuggable inside the container).
# libgomp1: OpenMP runtime that CTranslate2 and onnxruntime link against.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ffmpeg \
      ca-certificates \
      espeak-ng \
      libgomp1 \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Dependencies first so a code change does not invalidate the layer.
#
# The *runtime* lock, not the development lock: pytest, ruff, httpx and pgserver belong to the developer's
# virtualenv and must not ship in an image that runs customer media.
COPY worker/requirements.txt \
     worker/requirements.runtime.lock.txt \
     worker/requirements.asr.lock.txt \
     worker/requirements.tts.lock.txt \
     worker/requirements.mt.lock.txt \
     ./

# The three closures are installed into one interpreter. They were frozen independently and agree on every
# shared pin (numpy 2.4.6, onnxruntime 1.32.0, protobuf, flatbuffers, packaging, typing_extensions); the evidence
# workflow runs `pip check` and imports each engine afterwards, so "they agree" is a tested claim, not a hope.
ARG INSTALL_ASR=1
ARG INSTALL_TTS=1
# Translation needs CTranslate2 (shared with ASR) plus SentencePiece: ~40 MB. The OPUS-MT checkpoints are
# *not* baked here — they are mounted at MT_NMT_MODEL_DIR and verified by `python -m dubverse_worker.mt.fetch_nmt
# --check` before a run, so the image stays one image for every language and every direction.
ARG INSTALL_MT=1
RUN pip install --no-cache-dir -r requirements.runtime.lock.txt \
 && if [ "$INSTALL_ASR" = "1" ]; then pip install --no-cache-dir -r requirements.asr.lock.txt; fi \
 && if [ "$INSTALL_TTS" = "1" ]; then pip install --no-cache-dir -r requirements.tts.lock.txt; fi \
 && if [ "$INSTALL_MT" = "1" ]; then pip install --no-cache-dir -r requirements.mt.lock.txt; fi \
 && pip check

COPY worker/dubverse_worker ./dubverse_worker
COPY worker/docker-entrypoint.sh /usr/local/bin/worker-entrypoint
COPY db ./db

RUN chmod 0755 /usr/local/bin/worker-entrypoint \
 && useradd --create-home --uid 10001 worker \
 && mkdir -p /work /models \
 && chown -R worker:worker /work /models /app

# ---------------------------------------------------------------------------------------------------------------------
# Models: the default build bakes nothing and needs a mounted cache; FETCH_MODELS=1 bakes verified weights in.
# ---------------------------------------------------------------------------------------------------------------------
FROM runtime AS models

# The weights are fetched from pinned artefacts (npm package versions, hub revisions) and verified against
# worker/dubverse_worker/model_manifest.json before the layer is accepted. A digest mismatch fails the build.
ARG FETCH_MODELS=0
ARG WHISPER_MODEL=
ARG WHISPER_REVISION=

RUN if [ "$FETCH_MODELS" = "1" ]; then \
      python -m dubverse_worker.tts.fetch_models --download --root /models/kokoro && \
      python -m dubverse_worker.tts.fetch_models --check --root /models/kokoro; \
    fi \
 && if [ "$FETCH_MODELS" = "1" ] && [ -n "$WHISPER_MODEL" ]; then \
      if [ -n "$WHISPER_REVISION" ]; then \
        python -m dubverse_worker.models --fetch-asr "$WHISPER_MODEL" \
          --destination /models/whisper --revision "$WHISPER_REVISION"; \
      else \
        python -m dubverse_worker.models --fetch-asr "$WHISPER_MODEL" --destination /models/whisper; \
      fi; \
    fi \
 && chown -R worker:worker /models

# ---------------------------------------------------------------------------------------------------------------------
# CPU worker (default target). Records what it can do; claims no work it cannot do.
# ---------------------------------------------------------------------------------------------------------------------
FROM models AS cpu

# The engine variables are set *here*, not only in the entrypoint, because a tool that bypasses the entrypoint
# (`docker run --entrypoint python … -m dubverse_worker.capabilities`) has to see the same wiring the server sees.
# Phase 13's container job caught exactly that: the capability matrix reported "ASR unavailable" for an image with
# a Whisper checkpoint baked into it, because `--entrypoint python` skipped the script that exported the path.
#
# This does not create a "true by path existence" lie: `faster-whisper` and Kokoro both check that the file is
# actually there before they claim availability, so an image built with FETCH_MODELS=0 reports the exact missing
# path instead of pretending. `TTS_MODEL_DIR`/`WHISPER_MODEL_DIR` remain the mount points the entrypoint reads, so
# weights mounted somewhere else still work.
ARG WHISPER_MODEL=base
ENV TTS_MODEL_DIR=/models/kokoro \
    WHISPER_MODEL_DIR=/models/whisper \
    TTS_KOKORO_MODEL=/models/kokoro/kokoro-v1.0-q8.onnx \
    TTS_KOKORO_VOICES=/models/kokoro/voices-v1.0.npz \
    FASTER_WHISPER_MODEL_PATH=/models/whisper \
    FASTER_WHISPER_MODEL=${WHISPER_MODEL} \
    FASTER_WHISPER_DEVICE=cpu \
    FASTER_WHISPER_COMPUTE_TYPE=int8 \
    WORKER_WARMUP=1

USER worker

EXPOSE 8081

# Readiness, not liveness: an orchestrator must not route work to an unconfigured worker. Phase 13's readiness
# report additionally verifies model digests and reports whether GPU inference has ever been verified here.
HEALTHCHECK --interval=30s --timeout=10s --start-period=40s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8081/ready', timeout=8).status==200 else 1)"

ENTRYPOINT ["/usr/local/bin/worker-entrypoint"]
CMD ["python", "-m", "dubverse_worker"]

# ---------------------------------------------------------------------------------------------------------------------
# GPU worker (optional target). Same interpreter, same locks; adds the CUDA libraries CTranslate2 dlopens.
#
# HONESTY: this image builds on a machine with no GPU, and no transcription has ever been executed on one here.
# It is offered so a customer with hardware can promote it after running the same evidence command; it is
# described as *unverified* in docs/PHASE_13_REPORT.md, in the capability matrix (`/ready` → accelerator) and in
# the deployment docs. Nothing in this repository claims GPU inference works.
# ---------------------------------------------------------------------------------------------------------------------
FROM models AS gpu

# No GPU has ever run this image: no transcription on this stage is verified, and `/ready` says so
# ("accelerator": cpu-only/absent → `gpu_inference: unverified`) unless GPU_INFERENCE_VERIFIED=1 is set *after* a
# real transcription succeeded on the host. Do not promote it on the strength of a successful build.
USER root
COPY worker/requirements.cuda.lock.txt ./
RUN pip install --no-cache-dir -r requirements.cuda.lock.txt
ARG WHISPER_MODEL=base
ENV LD_LIBRARY_PATH=/usr/local/lib/python3.11/site-packages/nvidia/cublas/lib:/usr/local/lib/python3.11/site-packages/nvidia/cudnn/lib \
    TTS_MODEL_DIR=/models/kokoro \
    WHISPER_MODEL_DIR=/models/whisper \
    TTS_KOKORO_MODEL=/models/kokoro/kokoro-v1.0-q8.onnx \
    TTS_KOKORO_VOICES=/models/kokoro/voices-v1.0.npz \
    FASTER_WHISPER_MODEL_PATH=/models/whisper \
    FASTER_WHISPER_MODEL=${WHISPER_MODEL} \
    FASTER_WHISPER_DEVICE=cuda \
    FASTER_WHISPER_COMPUTE_TYPE=float16 \
    WORKER_WARMUP=1 \
    CUDA_VISIBLE_DEVICES=0
USER worker

EXPOSE 8081

HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8081/ready', timeout=8).status==200 else 1)"

ENTRYPOINT ["/usr/local/bin/worker-entrypoint"]
CMD ["python", "-m", "dubverse_worker"]
