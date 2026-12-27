#!/bin/sh
# Point the engines at the weights that are actually in the image, and only at those.
#
# Two layers, because one was not enough:
#
#   * the image sets ENV defaults for the *standard* layout (`/models/kokoro`, `/models/whisper`), so a tool that
#     bypasses this script — `docker run --entrypoint python … -m dubverse_worker.capabilities`, which is exactly
#     how Phase 13's container job probes the image — sees the same wiring the server does;
#   * this script then repairs those values: an operator's explicit path that exists wins, a genuine file at the
#     mount point is adopted, and a default that points at a file this image does not contain is *unset* so the
#     engines report the missing model instead of a path that cannot be opened.
#
# It never *invents* a model: no download at start-up, no fallback to a smaller checkpoint, no silent
# substitution. If nothing is present the engines report themselves unavailable and the worker refuses work.
set -eu

KOKORO_DIR="${TTS_MODEL_DIR:-/models/kokoro}"
WHISPER_DIR="${WHISPER_MODEL_DIR:-/models/whisper}"

# point <variable> <path that must exist>: keep a working explicit value, adopt the default when it is there,
# otherwise drop a stale/defaulted value so "configured" always means "openable". `-e` rather than `-f` because a
# faster-whisper checkpoint is a *directory* (`/models/whisper/model.bin`), and the provider's own `available()`
# uses the same rule.
point() {
    name="$1"
    target="$2"
    eval "current=\${$name:-}"
    if [ -n "$current" ] && [ -e "$current" ]; then
        return 0
    fi
    if [ -e "$target" ]; then
        export "$name=$target"
        return 0
    fi
    if [ -n "$current" ]; then
        unset "$name"
    fi
    return 0
}

point TTS_KOKORO_MODEL "${KOKORO_DIR}/kokoro-v1.0-q8.onnx"
point TTS_KOKORO_VOICES "${KOKORO_DIR}/voices-v1.0.npz"
point FASTER_WHISPER_MODEL_PATH "${WHISPER_DIR}"

# MODEL_DIR lets the model manifest verify files by directory even when a per-engine variable is unset.
if [ -z "${MODEL_DIR:-}" ]; then
    export MODEL_DIR="/models"
fi

exec "$@"
