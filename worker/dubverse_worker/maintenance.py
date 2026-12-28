"""Scheduled maintenance: the sweeps that existed but nothing ran (Phase 17.20-17.22).

`orchestrator/cleanup.py` has had the work-directory and expired-export sweeps since Phase 12, and the
migrations have said "media rows are flagged for purge by the worker's retention job" since 0005. There was
no retention job: the sweeps were library functions, nothing called them on a timer, and two of the three
retention promises in `docs/DATA_RETENTION.md` had no code behind them. This module is that job, and it is
deliberately one function with a report rather than a scheduler — the caller decides the interval.

What it does, in an order that is safe to interrupt at any point:

1. **Work directories** of terminal jobs older than the window (`sweep_workdirs`). A killed worker's PCM and
   intermediate renders are the largest transient files on the box and the least missed.
2. **Expired exports** (`sweep_storage`): the object is deleted first, then the row is marked. A crash between
   the two leaves a row pointing at a missing object — the safe direction.
3. **Flagged media**: rows a workspace/account deletion marked `deleted_at`, once past the grace window. Same
   ordering as above, then the row is removed.
4. **Deleted accounts**: profiles soft-deleted past the window. Their storage is emptied first, then the
   profile row goes, and `on delete cascade` takes memberships, projects and jobs with it.
5. **Expired counters**: `rate_limit_counters` older than the longest window. Otherwise a table that exists to
   protect the service becomes an unbounded table that threatens it.

Every step is idempotent. The report is JSON so an operator (or a CI drill) can assert on what happened; the
module never prints secrets — only ids, keys and counts.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field

from .orchestrator.cleanup import sweep_storage, sweep_workdirs

#: Retention defaults, mirroring docs/DATA_RETENTION.md. Overridable per call and by environment.
DEFAULT_WORKDIR_RETENTION_SECONDS = 6 * 3600
DEFAULT_MEDIA_GRACE_DAYS = 30
DEFAULT_PROFILE_PURGE_DAYS = 30
DEFAULT_COUNTER_RETENTION_SECONDS = 7 * 24 * 3600


@dataclass
class MaintenanceReport:
    workdirs: dict = field(default_factory=dict)
    exports: dict = field(default_factory=dict)
    media: dict = field(default_factory=dict)
    profiles: dict = field(default_factory=dict)
    counters: dict = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    duration_ms: int = 0

    def as_dict(self) -> dict:
        return {
            "workdirs": self.workdirs,
            "exports": self.exports,
            "media": self.media,
            "profiles": self.profiles,
            "counters": self.counters,
            "errors": self.errors,
            "duration_ms": self.duration_ms,
        }

    @property
    def ok(self) -> bool:
        return not self.errors


def _delete_objects(storage, rows, report_errors: list[str], bucket_key: str = "bucket") -> list[str]:
    """Delete each object, tolerating "already gone". Returns the keys deleted (or already absent)."""
    deleted: list[str] = []
    for row in rows:
        key = str(row.get("object_key") or "")
        bucket = str(row.get(bucket_key) or "media")
        if not key:
            continue
        try:
            storage.delete(bucket=bucket, object_key=key)
        except Exception as error:  # a storage error must be reported, not swallowed
            message = str(error)
            if "not found" not in message.lower() and "NoSuchKey" not in message:
                report_errors.append(f"{bucket}/{key}: {message}")
                continue
        deleted.append(key)
    return deleted


def run_maintenance(
    store,
    storage,
    *,
    workdir_root=None,
    workdir_retention_seconds: int = DEFAULT_WORKDIR_RETENTION_SECONDS,
    media_grace_days: int = DEFAULT_MEDIA_GRACE_DAYS,
    profile_purge_days: int = DEFAULT_PROFILE_PURGE_DAYS,
    counter_retention_seconds: int = DEFAULT_COUNTER_RETENTION_SECONDS,
    limit: int = 200,
    clock=time.time,
) -> MaintenanceReport:
    """Run every retention sweep once and return what it did."""
    started = clock()
    report = MaintenanceReport()

    if workdir_root is not None:
        sweep = sweep_workdirs(store, workdir_root, retention_seconds=workdir_retention_seconds, clock=clock)
        report.workdirs = {
            "removed": len(sweep.removed_dirs),
            "kept": len(sweep.kept_dirs),
            "checked_jobs": sweep.checked_jobs,
        }
        report.errors.extend(sweep.errors)

    sweep = sweep_storage(store, storage, limit=limit)
    report.exports = {"removed": len(sweep.removed_objects), "removed_keys": sweep.removed_objects}
    report.errors.extend(sweep.errors)

    # Flagged media: delete the object, then the row. Skipping a row whose object failed is intentional —
    # a row that still points at a live object is recoverable; the reverse is not.
    flagged = store.flagged_media(grace_days=media_grace_days, limit=limit)
    deleted_keys = _delete_objects(storage, flagged, report.errors)
    purged_rows = 0
    for row in flagged:
        key = str(row.get("object_key") or "")
        if key not in deleted_keys:
            continue
        if store.purge_media_row(str(row["id"])):
            purged_rows += 1
    report.media = {"flagged": len(flagged), "objects_deleted": len(deleted_keys), "rows_purged": purged_rows}

    # Deleted accounts: empty the workspace's storage first, then let the cascade remove the rows.
    profiles = store.purgeable_profiles(older_than_days=profile_purge_days, limit=limit)
    objects_deleted = 0
    purged_profiles: list[str] = []
    workspaces_removed = 0
    for profile in profiles:
        rows = store.media_for_profile(str(profile["id"]))
        objects_deleted += len(_delete_objects(storage, rows, report.errors))
        # Ownership first: a soft-deleted workspace still references its owner, so the profile row cannot go
        # until the workspace has gone (workspaces.owner_id is `on delete restrict` by design).
        workspaces_removed += store.purge_soft_deleted_workspaces(str(profile["id"]))
        if store.purge_profile(str(profile["id"])):
            purged_profiles.append(str(profile["id"]))
    report.profiles = {
        "eligible": len(profiles),
        "purged": len(purged_profiles),
        "workspaces_removed": workspaces_removed,
        "objects_deleted": objects_deleted,
        "ids": purged_profiles,
    }

    pruned = store.prune_rate_limit_counters(older_than_seconds=counter_retention_seconds)
    report.counters = {"pruned": int(pruned or 0)}

    report.duration_ms = int((clock() - started) * 1000)
    return report



def main(argv: list[str] | None = None) -> int:  # pragma: no cover - exercised by the retention drill
    """`python -m dubverse_worker.maintenance --dsn ... [--storage-root ...] [--json]`.

    Exit codes: 0 clean run, 1 some step reported an error, 2 misconfiguration. A cron job or a Kubernetes
    CronJob alerts on non-zero, which is why a storage failure is a non-zero exit rather than a log line.
    """
    import argparse
    import json
    import sys

    parser = argparse.ArgumentParser(prog="dubverse_worker.maintenance", description=__doc__.splitlines()[0])
    parser.add_argument("--dsn", default=os.environ.get("DATABASE_URL", ""), help="PostgreSQL DSN (DATABASE_URL)")
    parser.add_argument("--storage-root", default=os.environ.get("STORAGE_ROOT", ""))
    parser.add_argument("--workdir", default=os.environ.get("WORKER_WORK_DIR", ""))
    parser.add_argument("--media-grace-days", type=int, default=DEFAULT_MEDIA_GRACE_DAYS)
    parser.add_argument("--profile-purge-days", type=int, default=DEFAULT_PROFILE_PURGE_DAYS)
    parser.add_argument("--counter-retention-seconds", type=int, default=DEFAULT_COUNTER_RETENTION_SECONDS)
    parser.add_argument("--workdir-retention-seconds", type=int, default=DEFAULT_WORKDIR_RETENTION_SECONDS)
    parser.add_argument("--limit", type=int, default=200)
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    args = parser.parse_args(argv)

    if not args.dsn:
        sys.stderr.write("DATABASE_URL (or --dsn) is required\n")
        return 2
    if not args.storage_root:
        sys.stderr.write("STORAGE_ROOT (or --storage-root) is required: the sweep must be able to delete objects\n")
        return 2

    from .orchestrator.store import PipelineStore
    from .storage import backend_from_env

    storage = backend_from_env({"WORKER_STORAGE": "local", "STORAGE_ROOT": args.storage_root})
    report = run_maintenance(
        PipelineStore(args.dsn),
        storage,
        workdir_root=args.workdir or None,
        workdir_retention_seconds=args.workdir_retention_seconds,
        media_grace_days=args.media_grace_days,
        profile_purge_days=args.profile_purge_days,
        counter_retention_seconds=args.counter_retention_seconds,
        limit=args.limit,
    )
    payload = report.as_dict()
    if args.json:
        sys.stdout.write(json.dumps(payload, indent=2, default=str) + "\n")
    else:
        sys.stdout.write(
            "maintenance: exports {e} media {m} profiles {p} counters {c} workdirs {w} errors {err} ({ms} ms)\n".format(
                e=payload["exports"]["removed"],
                m=payload["media"]["rows_purged"],
                p=payload["profiles"]["purged"],
                c=payload["counters"]["pruned"],
                w=payload["workdirs"].get("removed", 0),
                err=len(payload["errors"]),
                ms=payload["duration_ms"],
            )
        )
    return 0 if report.ok else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = [
    "DEFAULT_COUNTER_RETENTION_SECONDS",
    "DEFAULT_MEDIA_GRACE_DAYS",
    "DEFAULT_PROFILE_PURGE_DAYS",
    "DEFAULT_WORKDIR_RETENTION_SECONDS",
    "MaintenanceReport",
    "main",
    "run_maintenance",
]
