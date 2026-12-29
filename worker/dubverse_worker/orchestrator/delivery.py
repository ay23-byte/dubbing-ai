"""Production queue-to-private-storage delivery bridge.

Only database-owned source identifiers are accepted. The renderer and independent verifier
run before upload, and project/job completion is committed with export rows in one transaction.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

from ..media.limits import HARD_MAX_BYTES
from ..storage import StorageError, backend_from_env
from . import production
from .runner import JobRunner, RunnerConfig
from .stages import StageContext, StageFailed, StageUnavailable, production_stages
from .store import FAIL_SQL, RELEASE_SQL, PipelineStore

ALLOWED_EXPORTS = {"video", "wav", "mp3", "srt", "vtt", "ass", "txt"}


class DeliveryStore(PipelineStore):
    def owned_job(self, job_id: str, worker_id: str) -> dict | None:
        self.worker_id = worker_id
        return self._one(
            """select j.*, p.source_language, p.target_language, p.consent_attested
                 from dubbing_jobs j join projects p on p.id=j.project_id and p.workspace_id=j.workspace_id
                where j.id=%(id)s and j.worker_id=%(worker)s and j.status='running'
                  and p.deleted_at is null""",
            {"id": job_id, "worker": worker_id},
        )

    def source(self, context: StageContext) -> dict | None:
        return self._one(
            """select m.id, m.bucket, m.object_key, m.bytes, coalesce(m.sha256,u.checksum_sha256) as sha256
                 from media_assets m join projects p on p.id=m.project_id and p.workspace_id=m.workspace_id
                 join upload_sessions u on u.project_id=p.id and u.object_key=m.object_key
                     and u.status='completed' and u.received_bytes=m.bytes
                where m.project_id=%(project)s and m.workspace_id=%(workspace)s and m.kind='source'
                  and m.deleted_at is null and p.deleted_at is null and p.consent_attested
                  and (%(asset)s::uuid is null or m.id=%(asset)s::uuid)
                order by m.created_at desc limit 1""",
            {"project": context.project_id, "workspace": context.workspace_id,
             "asset": context.payload.get("source_asset_id")},
        )

    def job_progress(self, **kwargs):
        row = super().job_progress(**kwargs)
        if row is None:
            raise StageFailed("progress", "worker no longer owns the job", code="LEASE_LOST")
        self._one(
            """update projects p set status='processing', progress=least(99,%(progress)s),
                      stage=%(stage)s, updated_at=now()
                 from dubbing_jobs j
                where j.id=%(job_id)s and j.worker_id=%(worker_id)s and j.status='running'
                  and p.id=j.project_id and p.workspace_id=j.workspace_id and p.deleted_at is null
                returning p.id""",
            kwargs,
        )
        return row

    def _transition(self, sql, **kwargs):
        # Update the customer-visible project and release terminal reservations in the same transaction.
        sql = sql.replace(
            "WHERE id = %(job_id)s", "WHERE id = %(job_id)s AND worker_id = %(worker)s AND status = 'running'"
        )
        sql = sql.replace("RETURNING id, status, attempts", "RETURNING id, project_id, workspace_id, status, attempts")
        params = {**kwargs, "worker": self.worker_id}
        with self._connect(self.dsn) as connection, connection.cursor() as cursor:
            cursor.execute(sql, params)
            row = cursor.fetchone()
            if row:
                terminal = row["status"] == "dead_letter"
                cursor.execute(
                    """update projects set status=%(status)s, error_code=%(error_code)s,
                         error_message=%(error_message)s, updated_at=now()
                       where id=%(project_id)s and workspace_id=%(workspace_id)s and deleted_at is null""",
                    {**params, **row, "status": "failed" if terminal else "queued"},
                )
                if terminal:
                    cursor.execute("select * from app.release_credits(%s::uuid,%s::text,%s)",
                                   (row["workspace_id"], row["id"], "terminal private dub failure"))
            connection.commit()
            return row

    def fail(self, **kwargs):
        return self._transition(FAIL_SQL, **kwargs)

    def release(self, **kwargs):
        return self._transition(RELEASE_SQL, **kwargs)

    def reset_missing_checkpoint(self, *, job_id: str, work_dir: Path) -> None:
        # A different worker may not share the former worker's temporary volume.
        stage = next((row for row in self.stages(job_id) if row["stage"] == "upload"
                      and row["status"] == "succeeded"), None)
        if stage:
            path = Path(str((stage.get("output") or {}).get("source_path") or ""))
            if not path.resolve().is_relative_to(work_dir.resolve()) or not path.is_file():
                self._one(
                    """delete from job_stages where job_id=%(id)s and exists (
                         select 1 from dubbing_jobs where id=%(id)s and worker_id=%(worker)s
                         and status='running') returning id""",
                    {"id": job_id, "worker": self.worker_id},
                )

    def complete_delivery(self, *, job: dict, outputs: dict, metrics: dict, worker_id: str) -> None:
        delivery = outputs.get("export") or {}
        artifacts = delivery.get("published") or []
        gates = delivery.get("gates") or {}
        if not gates or not all(value is True for value in gates.values()) or not any(
            a.get("name") == "video" for a in artifacts
        ):
            raise StageFailed("export", "no independently verified video was published", code="EXPORT_UNVERIFIED")
        params = {"job_id": str(job["id"]), "worker": worker_id, "workspace": str(job["workspace_id"]),
                  "project": job["project_id"]}
        with self._connect(self.dsn) as connection, connection.cursor() as cursor:
            cursor.execute(
                """select j.id from dubbing_jobs j join projects p
                     on p.id=j.project_id and p.workspace_id=j.workspace_id
                    where j.id=%(job_id)s and j.worker_id=%(worker)s and j.status='running'
                      and j.leased_until > now() and j.cancel_requested_at is null and j.pause_requested_at is null
                      and p.deleted_at is null and p.consent_attested
                    for update of j,p""", params,
            )
            if not cursor.fetchone():
                raise StageFailed("export", "job or consent no longer valid", code="LEASE_LOST")
            for artifact in artifacts:
                cursor.execute(
                    """insert into exports(workspace_id, project_id, kind, bucket, object_key, bytes,
                                          sha256, language, status, verification, verified_at)
                       values (%(workspace)s,%(project)s,%(name)s,'artefacts',%(object_key)s,%(bytes)s,
                               %(sha256)s,%(language)s,'verified',%(verification)s::jsonb,now())
                       on conflict(bucket,object_key) do update
                          set bytes=excluded.bytes, sha256=excluded.sha256,
                              verification=excluded.verification, verified_at=now(), status='verified'
                        where exports.workspace_id=excluded.workspace_id and exports.project_id=excluded.project_id
                          and exports.deleted_at is null
                       returning id""",
                    {**params, **artifact, "language": job["target_language"],
                     "verification": json.dumps({"passed": True, "gates": gates, "worker_job_id": params["job_id"]})},
                )
                if not cursor.fetchone():
                    raise StageFailed(
                        "export", "export conflicts with a deleted or foreign object", code="EXPORT_CONFLICT"
                    )
            # Persist the cues used in the verified export for the customer's preview.
            for cue in (outputs.get("synthesize", {}).get("segments") or outputs["translate"]["segments"]):
                cursor.execute(
                    """insert into subtitles(project_id, sequence, start_ms, end_ms, language,
                                              source_text, translated_text)
                       values (%(project)s,%(index)s,%(start_ms)s,%(end_ms)s,%(language)s,
                               %(source_text)s,%(translated_text)s)
                       on conflict(project_id,sequence,language) do update set
                           start_ms=excluded.start_ms,end_ms=excluded.end_ms,
                           source_text=excluded.source_text,translated_text=excluded.translated_text""",
                    {**params, **cue, "language": job["target_language"]},
                )
            minutes = math.ceil(float(outputs["validate"]["duration_seconds"]) / 60 * 100) / 100
            cursor.execute(
                "select * from app.settle_credits("
                "%(workspace)s::uuid,%(job_id)s,%(minutes)s::numeric,'verified dub delivered')",
                {**params, "minutes": minutes},
            )
            cursor.execute(
                """update projects set status='completed', progress=100, stage='completed',
                           duration_seconds=%(duration)s, credits_used=%(minutes)s,
                           error_code=null,error_message=null,updated_at=now()
                     where id=%(project)s and workspace_id=%(workspace)s""",
                {**params, "minutes": minutes, "duration": math.ceil(float(outputs["validate"]["duration_seconds"]))},
            )
            cursor.execute(
                """update dubbing_jobs set status='succeeded', progress=100, stage='completed',
                          metrics=%(metrics)s::jsonb, worker_id=null, leased_until=null,
                          finished_at=now(), error_code=null,error_message=null
                    where id=%(job_id)s and worker_id=%(worker)s""",
                {**params, "metrics": json.dumps(metrics, default=str)},
            )
            connection.commit()


def private_stages(store, storage):
    stages = production_stages()

    def upload(context: StageContext) -> dict:
        asset = store.source(context)
        if asset is None:
            raise StageUnavailable(
                "upload", "upload a consented source file to private storage first", needs=["storage"]
            )
        key = str(asset["object_key"])
        prefix = f"{context.workspace_id}/{context.project_id}/source/"
        if asset["bucket"] != "media" or not key.startswith(prefix) or not re.fullmatch(
            r"[a-zA-Z0-9._-]+", key[len(prefix):]
        ) or ".." in key:
            raise StageFailed("upload", "source key is outside the project", code="INVALID_SOURCE_KEY")
        size = int(asset.get("bytes") or 0)
        if not 0 < size <= HARD_MAX_BYTES:
            raise StageFailed("upload", "source size is absent or exceeds the limit", code="INVALID_SOURCE_SIZE")
        path = context.work_dir / ("source-upload" + Path(key).suffix)
        storage.download_to(bucket="media", object_key=key, destination=path, max_bytes=size)
        digest = production._digest(path)
        if path.stat().st_size != size or (asset.get("sha256") and digest != asset["sha256"]):
            raise StageFailed("upload", "source object does not match its stored metadata", code="SOURCE_INTEGRITY")
        return {"source_path": str(path), "bytes": size, "sha256": digest, "source_asset_id": str(asset["id"])}

    def validate(context: StageContext) -> dict:
        result = production.validate(context)
        # Reserve measured rather than browser-declared duration before invoking any AI provider.
        minutes = math.ceil(result["duration_seconds"] / 60 * 100) / 100
        store.reserve_charge(workspace_id=context.workspace_id, job_id=context.job_id,
                             minutes=minutes, note="measured private source")
        return result

    def publish(context: StageContext) -> dict:
        verified = production.export(context)
        gates = verified["gates"]
        if not gates or not all(value is True for value in gates.values()):
            raise StageFailed("export", "independent verification did not pass", code="EXPORT_UNVERIFIED")
        published = []
        for artifact in verified["artifacts"]:
            name = artifact["name"]
            path = Path(artifact["path"])
            # The render returns only a fixed set of deliverables. Never upload an arbitrary path.
            if name not in ALLOWED_EXPORTS or not path.resolve().is_relative_to(context.work_dir.resolve()):
                raise StageFailed("export", "unrecognised render artifact", code="INVALID_ARTIFACT")
            digest = production._digest(path)
            if digest != artifact["sha256"] or path.stat().st_size <= 0:
                raise StageFailed("export", "render changed after verification", code="ARTIFACT_INTEGRITY")
            key = f"{context.workspace_id}/{context.project_id}/exports/{context.job_id}-{name}{path.suffix}"
            storage.upload_from(bucket="artefacts", object_key=key, source=path)
            # Re-read the actual stored object; a successful HTTP response is not proof of matching bytes.
            check = context.work_dir / f"uploaded-{name}.check"
            try:
                storage.download_to(bucket="artefacts", object_key=key, destination=check,
                                    max_bytes=artifact["bytes"])
                if check.stat().st_size != artifact["bytes"] or production._digest(check) != digest:
                    raise StageFailed("export", "stored export differs from verified file", code="STORAGE_INTEGRITY")
            finally:
                check.unlink(missing_ok=True)
            published.append({"name": name, "object_key": key, "sha256": digest, "bytes": artifact["bytes"]})
        return {"published": published, "gates": gates}

    stages.update(upload=upload, validate=validate, export=publish)
    return stages


class VerifiedDubRunner:
    def __init__(self, config, store=None, storage=None):
        self.config = config
        self.store = store or DeliveryStore(config.database_url)
        self.storage = storage

    def run(self, claimed, *, queue):
        job = self.store.owned_job(claimed.id, self.config.worker_id)
        if not job:
            return None
        if not job["consent_attested"]:
            self.store.release(job_id=claimed.id, stage="upload", error_code="CONSENT_REQUIRED",
                               error_message="source consent is required", retry_seconds=60)
            return None
        try:
            storage = self.storage or backend_from_env()
        except StorageError:
            self.store.release(job_id=claimed.id, stage="upload", error_code="STORAGE_UNAVAILABLE",
                               error_message="private storage is not configured", retry_seconds=60)
            return None
        # Only server-owned identifiers and languages are consumed; never an arbitrary URL or local path.
        payload = job.get("payload") or {}
        if isinstance(payload, str):
            payload = json.loads(payload)
        job["payload"] = {"source_asset_id": payload.get("source_asset_id"),
                          "source_language": job["source_language"], "target_language": job["target_language"]}
        self.store.reset_missing_checkpoint(job_id=claimed.id, work_dir=Path(self.config.work_dir) / claimed.id)
        return JobRunner(store=self.store, stages=private_stages(self.store, storage),
                         work_root=Path(self.config.work_dir),
                         config=RunnerConfig(lease_seconds=self.config.lease_seconds)).run(
            job, worker_id=self.config.worker_id
        )
