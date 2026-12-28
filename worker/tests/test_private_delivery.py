"""Regression checks for byte-verified source and export handoffs, not provider acceptance."""
import hashlib

import pytest
from dubverse_worker.orchestrator.delivery import private_stages
from dubverse_worker.orchestrator.stages import StageContext, StageFailed
from dubverse_worker.storage import LocalStorageBackend, StorageError


def digest(data):
    return hashlib.sha256(data).hexdigest()


class SourceStore:
    def __init__(self, asset):
        self.asset = asset

    def source(self, context):
        return self.asset


@pytest.fixture
def bridge(tmp_path):
    workspace = "00000000-0000-4000-8000-000000000001"
    work = tmp_path / "work"
    work.mkdir()
    context = StageContext("job", 42, workspace, {}, work)
    storage = LocalStorageBackend(tmp_path / "storage")
    key = f"{workspace}/42/source/upload.mp4"
    data = b"private source test bytes"
    storage.put(bucket="media", object_key=key, data=data)
    store = SourceStore({"id": "asset", "bucket": "media", "object_key": key,
                         "bytes": len(data), "sha256": digest(data)})
    return context, storage, store, data


def test_download_actual_source_and_check_digest(bridge):
    context, storage, store, data = bridge
    result = private_stages(store, storage)["upload"](context)
    assert result["sha256"] == digest(data)
    assert (context.work_dir / "source-upload.mp4").read_bytes() == data


def test_source_integrity_failure(bridge):
    context, storage, store, data = bridge
    storage.put(bucket="media", object_key=store.asset["object_key"], data=b"x" * len(data))
    with pytest.raises(StageFailed, match="metadata"):
        private_stages(store, storage)["upload"](context)


def test_source_namespace_failure(bridge):
    context, storage, store, _ = bridge
    store.asset["object_key"] = "another/42/source/upload.mp4"
    with pytest.raises(StageFailed, match="outside"):
        private_stages(store, storage)["upload"](context)


def test_source_size_failure(bridge):
    context, storage, store, data = bridge
    store.asset["bytes"] = len(data) - 1
    with pytest.raises(StorageError, match="transfer limit"):
        private_stages(store, storage)["upload"](context)


def test_export_handoff_and_gate_failure(bridge):
    context, storage, store, data = bridge
    path = context.work_dir / "rendered.mp4"
    path.write_bytes(data)
    context.outputs = {"render": {"files": {"video": {"path": str(path), "sha256": digest(data)}}},
                       "verify": {"passed": False, "gates": {"decode_clean": False}}}
    publish = private_stages(store, storage)["export"]
    with pytest.raises(StageFailed, match="unverified"):
        publish(context)
    # This fixture exercises the handoff only; actual codec gates are covered by render tests.
    context.outputs["verify"] = {"passed": True, "gates": {"decode_clean": True}}
    result = publish(context)
    published = result["published"][0]
    assert storage.get(bucket="artefacts", object_key=published["object_key"]) == data
    assert published["sha256"] == digest(data)
    path.write_bytes(b"modified")
    with pytest.raises(StageFailed, match="changed"):
        publish(context)


def test_atomic_delivery_in_real_postgres():
    """Exercise the actual migration schema, credit settlement and worker lease guard."""
    from dubverse_worker.orchestrator.delivery import DeliveryStore
    from dubverse_worker.orchestrator.reliability import seed, start_database
    from psycopg import connect

    server, dsn = start_database()
    try:
        tenant = seed(dsn, workspace_name="Delivery regression")
        store = DeliveryStore(dsn)
        with connect(dsn) as conn:
            job_id = str(conn.execute(
                """insert into dubbing_jobs(workspace_id,project_id,created_by,kind,status,
                   correlation_id,worker_id,leased_until) values (%s,%s,%s,'dub','running',
                   'delivery-regression','worker-test',now()+interval '10 minutes') returning id""",
                (tenant["workspace"], tenant["project"], tenant["user"]),
            ).fetchone()[0])
        job = store.owned_job(job_id, "worker-test")
        assert job is not None
        store.reserve_charge(workspace_id=tenant["workspace"], job_id=job_id, minutes=1.0)
        outputs = {
            "validate": {"duration_seconds": 60},
            "translate": {"segments": [{"index": 0, "start_ms": 0, "end_ms": 1000,
                                        "source_text": "Hello", "translated_text": "Namaste"}]},
            "export": {"gates": {"decode_clean": True}, "published": [{
                "name": "video", "object_key": f"{tenant['workspace']}/{tenant['project']}/exports/{job_id}-video.mp4",
                "sha256": digest(b"test fixture"), "bytes": 12,
            }]},
        }
        with pytest.raises(StageFailed, match="no longer valid"):
            store.complete_delivery(job=job, outputs=outputs, metrics={}, worker_id="wrong-worker")
        with connect(dsn) as conn:
            assert conn.execute("select count(*) from exports").fetchone()[0] == 0
        store.complete_delivery(job=job, outputs=outputs, metrics={}, worker_id="worker-test")
        with connect(dsn) as conn:
            assert conn.execute("select status from dubbing_jobs where id=%s", (job_id,)).fetchone()[0] == "succeeded"
            project_status = conn.execute("select status from projects where id=%s", (tenant["project"],)).fetchone()[0]
            assert project_status == "completed"
            assert conn.execute("select count(*) from subtitles").fetchone()[0] == 1
            assert conn.execute("select verification->>'worker_job_id' from exports").fetchone()[0] == job_id
        with pytest.raises(StageFailed, match="no longer valid"):
            store.complete_delivery(job=job, outputs=outputs, metrics={}, worker_id="worker-test")
    finally:
        server.cleanup()
