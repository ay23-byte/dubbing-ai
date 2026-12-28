"""Storage backends the worker can actually reach (Phase 17.10 / 17.21).

Until now the retention sweep took a `storage` argument that nothing in the repository could supply: the
API uploads through Supabase Storage, and the worker only ever wrote local files. A sweep function with no
backend is a promise, not a control. This module supplies two backends behind one three-method interface
(`put`, `get`, `delete`) so the sweeps and the remote-media fetcher have something real to call:

* `LocalStorageBackend` — a directory tree. Used by the restore/retention drills and by single-host
  installs, and the reason the drills can prove deletion without a cloud account.
* `SupabaseStorageBackend` — the Storage HTTP API with the service-role key. No SDK dependency: three
  endpoints, `httpx` already present for the pipeline.

Two rules hold for both: an object key may not escape its bucket (no `..`, no absolute paths), and a
missing object is reported as `StorageNotFound` so callers can distinguish "already gone" from "failed".
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path, PurePosixPath
from urllib.parse import quote


class StorageError(RuntimeError):
    """A storage operation failed."""


class StorageNotFound(StorageError):
    """The object does not exist. Sweeps treat this as success: the goal state is "absent"."""


def _clean_key(object_key: str) -> str:
    raw = str(object_key or "")
    # An absolute key is refused, not silently made relative: a caller that passes `/etc/passwd` has a bug,
    # and quietly rewriting it into `etc/passwd` inside a bucket hides that bug.
    if raw.startswith("/") or raw.startswith("\\"):
        raise StorageError(f"refusing an absolute object key: {object_key!r}")
    key = raw.replace("\\", "/")
    parts = PurePosixPath(key).parts
    if not key or any(part in ("..", "") for part in parts) or PurePosixPath(key).is_absolute():
        raise StorageError(f"refusing an object key that escapes its bucket: {object_key!r}")
    return key


class LocalStorageBackend:
    """A bucket-per-directory backend on the local filesystem."""

    name = "local"

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, bucket: str, object_key: str) -> Path:
        bucket_name = _clean_key(bucket)
        target = self.root / bucket_name / _clean_key(object_key)
        # Belt and braces: the resolved path must stay inside the bucket directory.
        if self.root.resolve() not in target.resolve().parents:
            raise StorageError(f"refusing a path outside the storage root: {target}")
        return target

    def put(self, *, bucket: str, object_key: str, data: bytes) -> str:
        path = self._path(bucket, object_key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return object_key

    def get(self, *, bucket: str, object_key: str) -> bytes:
        path = self._path(bucket, object_key)
        try:
            return path.read_bytes()
        except FileNotFoundError as error:
            raise StorageNotFound(f"{bucket}/{object_key} not found") from error

    def download_to(self, *, bucket: str, object_key: str, destination: Path, max_bytes: int) -> None:
        source = self._path(bucket, object_key)
        if not source.is_file():
            raise StorageNotFound(f"{bucket}/{object_key} not found")
        if source.stat().st_size > max_bytes:
            raise StorageError("stored object exceeds transfer limit")
        shutil.copyfile(source, destination)

    def upload_from(self, *, bucket: str, object_key: str, source: Path) -> str:
        target = self._path(bucket, object_key)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        return object_key

    def delete(self, *, bucket: str, object_key: str) -> None:
        path = self._path(bucket, object_key)
        try:
            path.unlink()
        except FileNotFoundError:
            # Absent is the goal state; the sweep must not treat it as a failure.
            return
        parent = path.parent
        bucket_dir = self.root / _clean_key(bucket)
        while parent != bucket_dir and parent != self.root:
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent


class SupabaseStorageBackend:
    """Supabase Storage over HTTP with the service-role key."""

    name = "supabase"

    def __init__(self, url: str, service_key: str, *, client=None, timeout: float = 30.0):
        if not url or not service_key:
            raise StorageError("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY are required for Supabase storage")
        self.url = url.rstrip("/")
        self.service_key = service_key
        self.timeout = timeout
        self._client = client

    def _http(self):
        if self._client is None:
            import httpx

            self._client = httpx.Client(timeout=self.timeout)
        return self._client

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.service_key}", "apikey": self.service_key}

    def _object_url(self, bucket: str, object_key: str) -> str:
        return f"{self.url}/storage/v1/object/{quote(_clean_key(bucket))}/{quote(_clean_key(object_key))}"

    def put(self, *, bucket: str, object_key: str, data: bytes) -> str:
        response = self._http().post(
            self._object_url(bucket, object_key),
            headers={**self._headers(), "Content-Type": "application/octet-stream", "x-upsert": "true"},
            content=data,
        )
        if response.status_code >= 300:
            raise StorageError(f"upload failed ({response.status_code}): {response.text[:200]}")
        return object_key

    def get(self, *, bucket: str, object_key: str) -> bytes:
        response = self._http().get(self._object_url(bucket, object_key), headers=self._headers())
        if response.status_code == 404:
            raise StorageNotFound(f"{bucket}/{object_key} not found")
        if response.status_code >= 300:
            raise StorageError(f"download failed ({response.status_code}): {response.text[:200]}")
        return response.content

    def download_to(self, *, bucket: str, object_key: str, destination: Path, max_bytes: int) -> None:
        with self._http().stream("GET", self._object_url(bucket, object_key), headers=self._headers()) as response:
            if response.status_code == 404:
                raise StorageNotFound(f"{bucket}/{object_key} not found")
            if response.status_code >= 300:
                raise StorageError(f"download failed ({response.status_code})")
            total = 0
            try:
                with destination.open("wb") as output:
                    for block in response.iter_bytes(chunk_size=1 << 20):
                        total += len(block)
                        if total > max_bytes:
                            raise StorageError("stored object exceeds transfer limit")
                        output.write(block)
            except Exception:
                destination.unlink(missing_ok=True)
                raise

    def upload_from(self, *, bucket: str, object_key: str, source: Path) -> str:
        import mimetypes

        with source.open("rb") as data:
            response = self._http().post(
                self._object_url(bucket, object_key),
                headers={**self._headers(), "Content-Type": mimetypes.guess_type(source.name)[0]
                         or "application/octet-stream", "x-upsert": "true",
                         "Content-Length": str(source.stat().st_size)},
                content=data,
            )
        if response.status_code >= 300:
            raise StorageError(f"upload failed ({response.status_code})")
        return object_key

    def delete(self, *, bucket: str, object_key: str) -> None:
        response = self._http().delete(self._object_url(bucket, object_key), headers=self._headers())
        # Supabase answers 200 with `{"message":"not_found"}` style bodies for absent objects on some paths.
        if response.status_code == 404:
            return
        if response.status_code >= 300 and "not found" not in response.text.lower():
            raise StorageError(f"delete failed ({response.status_code}): {response.text[:200]}")


def backend_from_env(env: dict | None = None):
    """`WORKER_STORAGE=local|supabase`. Defaults to local when `STORAGE_ROOT` is set, else Supabase."""
    env = os.environ if env is None else env
    choice = str(env.get("WORKER_STORAGE") or "").strip().lower()
    if not choice:
        choice = "local" if env.get("STORAGE_ROOT") else "supabase"
    if choice == "local":
        root = env.get("STORAGE_ROOT")
        if not root:
            raise StorageError("WORKER_STORAGE=local requires STORAGE_ROOT")
        return LocalStorageBackend(root)
    if choice == "supabase":
        return SupabaseStorageBackend(env.get("SUPABASE_URL", ""), env.get("SUPABASE_SERVICE_ROLE_KEY", ""))
    raise StorageError(f"WORKER_STORAGE must be 'local' or 'supabase', got {choice!r}")


__all__ = [
    "LocalStorageBackend",
    "StorageError",
    "StorageNotFound",
    "SupabaseStorageBackend",
    "backend_from_env",
]
