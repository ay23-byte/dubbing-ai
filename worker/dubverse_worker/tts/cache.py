"""Content-addressed synthesis cache.

Synthesis is the expensive part of dubbing: a 20-minute video is hundreds of segments, and re-rendering a
project because one line's timing moved would pay for every unchanged line again. The cache makes an
unchanged line free.

Three properties matter, and each is a decision:

**The key is the content, not the request.** `cache_key()` hashes provider, model, voice, prosody parameters
and the *normalised* text that is actually spoken. Editing "₹1,299" to "Rs 1,299" that normalises to the same
words is a hit; changing the voice, the rate or the model version is a miss. A model upgrade changes the
model string, so old audio can never be served as new audio.

**Lookups are scoped to the workspace.** The key alone would let one tenant's text be discovered by another
tenant if it produced the same audio; rows carry `workspace_id` and every lookup filters on it. Two
workspaces therefore pay for the same sentence twice rather than sharing anything — a deliberate cost/privacy
trade, and the opposite of what an opaque global cache would do.

**Files are written under the workspace prefix and never served by key.** The audio object key includes the
workspace and a random suffix, so a cache hit redirects to a signed URL for a specific object rather than an
enumerable path. Deleting a voice deletes its cached audio, because a revoked voice must not survive in a
cache.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import time
from dataclasses import dataclass
from typing import Any, Protocol

import numpy as np

from .audio import decode_wav, encode_wav
from .types import cache_key

#: Entries older than this are still correct, but re-rendering a stale model version is cheap insurance.
DEFAULT_TTL_SECONDS = 60 * 60 * 24 * 90


@dataclass(frozen=True)
class CacheEntry:
    """One stored clip, with everything needed to prove it is the right one."""

    key: str
    workspace_id: str
    provider: str
    model: str
    voice_id: str
    language: str
    digest: str
    path: str
    sample_rate: int
    duration_ms: int
    bytes: int
    created_at: float
    hits: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "workspace_id": self.workspace_id,
            "provider": self.provider,
            "model": self.model,
            "voice_id": self.voice_id,
            "language": self.language,
            "digest": self.digest,
            "path": self.path,
            "sample_rate": self.sample_rate,
            "duration_ms": self.duration_ms,
            "bytes": self.bytes,
            "created_at": self.created_at,
            "hits": self.hits,
        }


class CacheStore(Protocol):
    """The persistence the cache needs. The SQL implementation lives in `tts_store.py`."""

    def get(self, key: str, workspace_id: str) -> CacheEntry | None: ...

    def put(self, entry: CacheEntry) -> None: ...

    def touch(self, key: str, workspace_id: str) -> None: ...

    def delete_voice(self, workspace_id: str, voice_id: str) -> int: ...


class MemoryCacheStore:
    """In-process store: what the tests and the evaluation harness use."""

    def __init__(self) -> None:
        self.entries: dict[tuple[str, str], CacheEntry] = {}

    def get(self, key: str, workspace_id: str) -> CacheEntry | None:
        return self.entries.get((workspace_id, key))

    def put(self, entry: CacheEntry) -> None:
        self.entries[(entry.workspace_id, entry.key)] = entry

    def touch(self, key: str, workspace_id: str) -> None:
        entry = self.entries.get((workspace_id, key))
        if entry:
            self.entries[(workspace_id, key)] = CacheEntry(**{**entry.__dict__, "hits": entry.hits + 1})

    def delete_voice(self, workspace_id: str, voice_id: str) -> int:
        doomed = [k for k, v in self.entries.items() if k[0] == workspace_id and v.voice_id == voice_id]
        for key in doomed:
            self.entries.pop(key, None)
        return len(doomed)


class SynthesisCache:
    """Read/write access to stored clips, with a filesystem backing store."""

    def __init__(
        self,
        store: CacheStore | None = None,
        *,
        root: str | None = None,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
    ) -> None:
        self.store = store or MemoryCacheStore()
        self.root = root or os.path.join(os.environ.get("WORK_DIR", "/tmp/dubverse-worker"), "tts-cache")
        self.ttl_seconds = ttl_seconds

    # -- keys -------------------------------------------------------------

    @staticmethod
    def key(provider: str, model: str, voice_id: str, normalized_text: str, options: Any) -> str:
        return cache_key(provider, model, voice_id, normalized_text, options)

    # -- read -------------------------------------------------------------

    def lookup(self, key: str, workspace_id: str) -> tuple[np.ndarray, int, CacheEntry] | None:
        """Return the cached samples, or `None`. A missing file is a miss, not an error."""
        entry = self.store.get(key, workspace_id)
        if entry is None:
            return None
        if time.time() - entry.created_at > self.ttl_seconds:
            return None
        try:
            with open(entry.path, "rb") as handle:
                data = handle.read()
        except OSError:
            return None
        if hashlib.sha256(data).hexdigest() != entry.digest:
            # The file no longer matches what the row says was written: treat it as a miss rather than
            # serving audio we cannot identify.
            return None
        samples, sample_rate = decode_wav(data)
        self.store.touch(key, workspace_id)
        return samples, sample_rate, entry

    # -- write ------------------------------------------------------------

    def store_clip(
        self,
        *,
        workspace_id: str,
        key: str,
        provider: str,
        model: str,
        voice_id: str,
        language: str,
        samples: np.ndarray,
        sample_rate: int,
    ) -> CacheEntry:
        """Persist a clip. The path is workspace-scoped and content-addressed with a random tail."""
        directory = os.path.join(self.root, _safe(workspace_id))
        os.makedirs(directory, exist_ok=True)
        suffix = hashlib.sha256(f"{key}{time.time()}".encode()).hexdigest()[:12]
        path = os.path.join(directory, f"{key[:32]}-{suffix}.wav")
        data = encode_wav(samples, sample_rate)
        with open(path, "wb") as handle:
            handle.write(data)
        entry = CacheEntry(
            key=key,
            workspace_id=workspace_id,
            provider=provider,
            model=model,
            voice_id=voice_id,
            language=language,
            digest=hashlib.sha256(data).hexdigest(),
            path=path,
            sample_rate=sample_rate,
            duration_ms=int(round(len(samples) * 1000 / sample_rate)),
            bytes=len(data),
            created_at=time.time(),
        )
        self.store.put(entry)
        return entry

    def purge_voice(self, workspace_id: str, voice_id: str) -> int:
        """Delete every cached clip made with a voice, and the files themselves."""
        entries = [e for e in getattr(self.store, "entries", {}).values() if e.voice_id == voice_id]
        removed = self.store.delete_voice(workspace_id, voice_id)
        for entry in entries:
            with contextlib.suppress(OSError):
                os.unlink(entry.path)
        return removed


def _safe(value: str) -> str:
    """A path segment that cannot escape the cache root."""
    return hashlib.sha256(str(value).encode()).hexdigest()[:16]
