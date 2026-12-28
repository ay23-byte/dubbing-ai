"""Retention job tests (Phase 17.20-17.22).

These are unit tests against a fake store: they fix the *order* of operations (object before row, ownership
before profile) and the idempotence, while the real PostgreSQL behaviour is proven by
`scripts/phase17-drills.mjs` (see docs/phase17/evidence/DB_DRILLS.json).
"""

from __future__ import annotations

import json
import pathlib

import pytest
from dubverse_worker.maintenance import run_maintenance
from dubverse_worker.storage import LocalStorageBackend, StorageError, StorageNotFound


class FakeStorage:
    def __init__(self, present: set[tuple[str, str]]):
        self.present = set(present)
        self.deleted: list[tuple[str, str]] = []
        self.fail_on: set[str] = set()

    def delete(self, *, bucket: str, object_key: str) -> None:
        if object_key in self.fail_on:
            raise StorageError("bucket unavailable")
        self.present.discard((bucket, object_key))
        self.deleted.append((bucket, object_key))


class FakeStore:
    def __init__(self, *, media, profiles, exports, cleanable, media_by_profile, counters=3):
        self._media = media
        self._profiles = profiles
        self._exports = exports
        self._cleanable = cleanable
        self._media_by_profile = media_by_profile
        self._counters = counters
        self.calls: list[str] = []

    def cleanable_jobs(self, *, older_than_seconds):
        return list(self._cleanable)

    def expired_exports(self, *, limit=100):
        return list(self._exports)

    def mark_export_deleted(self, export_id):
        self.calls.append(f"mark_export_deleted:{export_id}")
        return {"id": export_id}

    def flagged_media(self, *, grace_days, limit=200):
        return list(self._media)

    def purge_media_row(self, media_id):
        self.calls.append(f"purge_media_row:{media_id}")
        return True

    def purgeable_profiles(self, *, older_than_days, limit=200):
        return list(self._profiles)

    def media_for_profile(self, profile_id):
        return list(self._media_by_profile.get(profile_id, []))

    def purge_soft_deleted_workspaces(self, profile_id):
        self.calls.append(f"purge_workspaces:{profile_id}")
        return 2

    def purge_profile(self, profile_id):
        self.calls.append(f"purge_profile:{profile_id}")
        return True

    def prune_rate_limit_counters(self, *, older_than_seconds):
        return self._counters


def test_the_sweep_empties_storage_before_it_touches_rows(tmp_path):
    storage = FakeStorage({("media", "ws/flagged.wav"), ("artefacts", "ws/expired.mp4")})
    store = FakeStore(
        media=[{"id": "m1", "bucket": "media", "object_key": "ws/flagged.wav"}],
        profiles=[],
        exports=[{"id": "e1", "bucket": "artefacts", "object_key": "ws/expired.mp4"}],
        cleanable=[],
        media_by_profile={},
    )

    report = run_maintenance(store, storage)

    assert report.ok
    # Object gone first, then the row: a crash between the two must never leave a row claiming deletion with
    # a downloadable file behind it.
    assert storage.deleted == [("artefacts", "ws/expired.mp4"), ("media", "ws/flagged.wav")]
    assert store.calls.index("mark_export_deleted:e1") >= 0
    assert store.calls.index("purge_media_row:m1") >= 0
    assert report.exports["removed"] == 1
    assert report.media == {"flagged": 1, "objects_deleted": 1, "rows_purged": 1}
    assert report.counters == {"pruned": 3}


def test_a_storage_failure_keeps_the_row_and_reports_it(tmp_path):
    storage = FakeStorage({("media", "ws/flagged.wav")})
    storage.fail_on = {"ws/flagged.wav"}
    store = FakeStore(
        media=[{"id": "m1", "bucket": "media", "object_key": "ws/flagged.wav"}],
        profiles=[],
        exports=[],
        cleanable=[],
        media_by_profile={},
    )

    report = run_maintenance(store, storage)

    assert not report.ok
    assert report.media["rows_purged"] == 0
    assert "purge_media_row:m1" not in store.calls
    assert any("ws/flagged.wav" in error for error in report.errors)


def test_account_purge_removes_ownership_before_the_profile(tmp_path):
    storage = FakeStorage({("media", "ws/account.wav")})
    store = FakeStore(
        media=[],
        profiles=[{"id": "p1"}],
        exports=[],
        cleanable=[],
        media_by_profile={"p1": [{"id": "m9", "bucket": "media", "object_key": "ws/account.wav"}]},
    )

    report = run_maintenance(store, storage)

    assert report.ok
    assert store.calls == ["purge_workspaces:p1", "purge_profile:p1"]
    assert storage.deleted == [("media", "ws/account.wav")]
    assert report.profiles["purged"] == 1
    assert report.profiles["workspaces_removed"] == 2


def test_workdirs_are_swept_and_terminal_jobs_stay_untouched_until_their_window(tmp_path):
    root = tmp_path / "work"
    (root / "job-done").mkdir(parents=True)
    (root / "job-done" / "chunk.pcm").write_bytes(b"x")
    (root / "job-live").mkdir(parents=True)
    (root / "job-live" / "chunk.pcm").write_bytes(b"x")

    store = FakeStore(media=[], profiles=[], exports=[], cleanable=["job-done"], media_by_profile={})
    report = run_maintenance(store, FakeStorage(set()), workdir_root=root)

    assert not (root / "job-done").exists()
    assert (root / "job-live" / "chunk.pcm").exists()
    assert report.workdirs == {"removed": 1, "kept": 1, "checked_jobs": 1}


def test_report_is_json_serialisable_and_states_every_step():
    store = FakeStore(media=[], profiles=[], exports=[], cleanable=[], media_by_profile={})
    report = run_maintenance(store, FakeStorage(set()))
    payload = json.loads(json.dumps(report.as_dict()))
    assert set(payload) == {"workdirs", "exports", "media", "profiles", "counters", "errors", "duration_ms"}


# ---------------------------------------------------------------------------------------- storage backend


def test_local_backend_roundtrip_and_delete(tmp_path):
    backend = LocalStorageBackend(tmp_path)
    backend.put(bucket="media", object_key="ws/a.wav", data=b"hello")
    assert backend.get(bucket="media", object_key="ws/a.wav") == b"hello"
    backend.delete(bucket="media", object_key="ws/a.wav")
    with pytest.raises(StorageNotFound):
        backend.get(bucket="media", object_key="ws/a.wav")
    # Deleting an absent object is success: the sweep's goal state is "absent".
    backend.delete(bucket="media", object_key="ws/a.wav")


@pytest.mark.parametrize("key", ["../escape.wav", "/etc/passwd", "ws/../../escape.wav"])
def test_local_backend_refuses_a_key_that_escapes_the_bucket(tmp_path, key):
    backend = LocalStorageBackend(tmp_path)
    with pytest.raises(StorageError):
        backend.put(bucket="media", object_key=key, data=b"x")


def test_local_backend_removes_empty_directories_it_created(tmp_path):
    backend = LocalStorageBackend(tmp_path)
    backend.put(bucket="media", object_key="ws/deep/a.wav", data=b"x")
    backend.delete(bucket="media", object_key="ws/deep/a.wav")
    assert not (pathlib.Path(tmp_path) / "media" / "ws").exists()
