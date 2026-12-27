#!/bin/sh
# Point the engines at the weights that are actually in the image, and only at those.
#
# Why a shell entrypoint instead of ENV: whether the CPU image carries weights at all is a *build* decision
# (`--build-arg FETCH_MODELS=1`). A Dockerfile cannot conditionally set an environment variable, and hard-coding
# `TTS_KOKORO_MODEL=/models/kokoro/kokoro-v1.0-q8.onnx` would make `available()` return true-by-path-existence on
# an image that does not contain the file — the exact class of lie Phase 13 removes. So the entrypoint looks, and
# sets a variable only when the file is genuinely there. An operator's explicit value always wins.
#
# It also never *invents* a model: no download at start-up, no fallback to a smaller checkpoint, no silent
# substitution. If nothing is present the engines report themselves unavailable and the worker refuses work.
set -eu

KOKORO_DIR="${TTS_MODEL_DIR:-/models/kokoro}"
WHISPER_DIR="${WHISPER_MODEL_DIR:-/models/whisper}"

if [ -z "${TTS_KOKORO_MODEL:-}" ] && [ -f "${KOKORO_DIR}/kokoro-v1.0-q8.onnx" ]; then
    export TTS_KOKORO_MODEL="${KOKORO_DIR}/kokoro-v1.0-q8.onnx"
fi
if [ -z "${TTS_KOKORO_VOICES:-}" ] && [ -f "${KOKORO_DIR}/voices-v1.0.npz" ]; then
    export TTS_KOKORO_VOICES="${KOKORO_DIR}/voices-v1.0.npz"
fi
if [ -z "${FASTER_WHISPER_MODEL_PATH:-}" ] && [ -f "${WHISPER_DIR}/model.bin" ]; then
    export FASTER_WHISPER_MODEL_PATH="${WHISPER_DIR}"
fi

# MODEL_DIR lets the model manifest verify files by directory even when a per-engine variable is unset.
if [ -z "${MODEL_DIR:-}" ]; then
    export MODEL_DIR="/models"
fi

exec "$@"
