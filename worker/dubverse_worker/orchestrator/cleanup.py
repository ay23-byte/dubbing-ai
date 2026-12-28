"""Temporary files and storage lifecycle.

Two sweeps, both boring on purpose:

* **Working directories.** A job writes PCM, frames and intermediate renders into `WORKER_WORK_DIR/<job id>`.
  Those files are deleted when the job reaches a terminal state (the runner does it), and this sweep is the
  backstop for the ones a killed worker left behind: anything whose job is terminal and older than the
  retention window is removed. A job that is running keeps its files, even if the directory is old — a slow
  render is not garbage.
* **Artefact lifecycle.** Exports carry `expires_at` (7 days by default, migration 0002). Once that has passed
  the object may be removed from storage and the row marked `deleted_at`, so a customer's media does not live
  in a bucket forever. The sweep reports what it removed; it does not silently swallow storage errors.

Both sweeps are idempotent: running them twice removes nothing the second time.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

#: Working directories of terminal jobs are kept this long for post-mortems before the sweep removes them.
DEFAULT_WORKDIR_RETENTION_SECONDS = 6 * 3600


@dataclass
class SweepReport:
    removed_dirs: list[str] = field(default_factory=list)
    kept_dirs: list[str] = field(default_factory=list)
    removed_objects: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    checked_jobs: int = 0

    def as_dict(self) -> dict:
        return {
            "removed_dirs": self.removed_dirs,
            "kept_dirs": len(self.kept_dirs),
            "removed_objects": self.removed_objects,
            "errors": self.errors,
            "checked_jobs": self.checked_jobs,
        }


def sweep_workdirs(
    store, root: Path, *, retention_seconds: int = DEFAULT_WORKDIR_RETENTION_SECONDS, clock=time.time
) -> SweepReport:
    """Delete working directories of terminal jobs older than the retention window."""
    root = Path(root)
    report = SweepReport()
    if not root.exists():
        return report
    # `str()` because a real driver returns `uuid.UUID` and a directory name is a `str`; the Phase 12 tests
    # used a fake store of strings, so the sweep silently matched nothing against PostgreSQL (found by the
    # Phase 17 retention drill).
    job_ids = {str(job_id) for job_id in store.cleanable_jobs(older_than_seconds=retention_seconds)}
    report.checked_jobs = len(job_ids)
    for directory in sorted(path for path in root.iterdir() if path.is_dir()):
        if directory.name not in job_ids:
            report.kept_dirs.append(directory.name)
            continue
        try:
            for child in sorted(directory.rglob("*"), reverse=True):
                if child.is_file():
                    child.unlink(missing_ok=True)
            directory.rmdir()
            report.removed_dirs.append(directory.name)
        except OSError as error:  # pragma: no cover - filesystem failure path
            report.errors.append(f"{directory.name}: {error}")
            report.kept_dirs.append(directory.name)
    return report


def sweep_storage(store, storage, *, limit: int = 100) -> SweepReport:
    """Remove expired artefacts from storage, then mark their rows deleted.

    The row is only touched after the object is gone (or was already gone), so a storage failure never leaves
    a database that says "deleted" about a file that is still downloadable.
    """
    report = SweepReport()
    for row in store.expired_exports(limit=limit):
        key = str(row.get("object_key") or "")
        bucket = str(row.get("bucket") or "artefacts")
        try:
            storage.delete(bucket=bucket, object_key=key)
        except Exception as error:
            message = str(error)
            if "not found" not in message.lower() and "NoSuchKey" not in message:
                report.errors.append(f"{key}: {message}")
                continue
        store.mark_export_deleted(str(row["id"]))
        report.removed_objects.append(key)
    return report


__all__ = ["DEFAULT_WORKDIR_RETENTION_SECONDS", "SweepReport", "sweep_storage", "sweep_workdirs"]
