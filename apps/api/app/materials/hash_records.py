"""Scheduled hash observations and permit checkpoints; no file content I/O."""
from __future__ import annotations

import re
import sqlite3
from app.device_scheduler import Grant
from app.material_hash import MaterialHashResult
from app.models import utc_now


class MaterialHashRecordStore:
    def __init__(self, connection_factory):
        self._connect = connection_factory

    def require_observation_schema(self):
        with self._connect() as conn:
            columns = {str(row["name"]) for row in conn.execute("PRAGMA table_info(material_ingestion_files)")}
        if "provisional_revision" not in columns:
            raise RuntimeError("素材调度检查点迁移尚未就绪")

    def binding(self, connection):
        return connection.execute(
            "SELECT workspace_id, library_path FROM material_ingestion_binding WHERE id=1"
        ).fetchone()

    def asset_source(self, connection, workspace_id, asset_id):
        return connection.execute(
            "SELECT file_path FROM material_assets WHERE workspace_id=? AND id=?",
            (workspace_id, asset_id),
        ).fetchone()

    def observation(self, connection, workspace_id, file_path):
        return connection.execute(
            "SELECT provisional_revision, state, attempted_digest, completed_digest FROM material_ingestion_files "
            "WHERE workspace_id=? AND file_path=?", (workspace_id, file_path),
        ).fetchone()

    def request_identity(self, connection, request_id):
        return connection.execute(
            "SELECT owner_type, owner_id, workspace_id, input_digest, unit_key, attempt_number "
            "FROM device_work_requests WHERE id=?", (request_id,),
        ).fetchone()

    def observe_revision(self, workspace_id, resolved, stat, candidate, now, stable_seconds):
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM material_ingestion_files WHERE workspace_id=? AND file_path=?",
                (workspace_id, str(resolved)),
            ).fetchone()
            changed = row is None or row["provisional_revision"] != candidate.provisional_revision
            if changed:
                conn.execute(
                    """INSERT INTO material_ingestion_files
                       (workspace_id, file_path, size_bytes, mtime_ns, ctime_ns, inode,
                        observed_at, state, provisional_revision)
                       VALUES (?, ?, ?, ?, ?, ?, ?, 'observing', ?)
                       ON CONFLICT(workspace_id, file_path) DO UPDATE SET
                         size_bytes=excluded.size_bytes, mtime_ns=excluded.mtime_ns,
                         ctime_ns=excluded.ctime_ns, inode=excluded.inode,
                         observed_at=excluded.observed_at, state='observing',
                         provisional_revision=excluded.provisional_revision,
                         attempted_digest=NULL""",
                    (workspace_id, str(resolved), stat.st_size, stat.st_mtime_ns,
                     stat.st_ctime_ns, stat.st_ino, now, candidate.provisional_revision),
                )
            elif row["state"] in {"ready", "failed"} or row["attempted_digest"]:
                # A legacy intake can finish analysis and persist attempted_digest
                # without the scheduled hash checkpoint. Requeue that exact source
                # revision once so scheduled execution can establish its own grant-
                # bound fact before submitting the metadata probe.
                attempted_digest = row["attempted_digest"]
                hash_checkpoint = None
                if attempted_digest:
                    hash_checkpoint = conn.execute(
                        """SELECT 1
                           FROM material_analysis_checkpoints c
                           JOIN material_assets a
                             ON a.workspace_id=c.workspace_id AND a.id=c.asset_id
                           WHERE c.workspace_id=? AND a.file_path=?
                             AND c.provisional_revision=?
                             AND c.source_sha256=?
                             AND c.unit_key LIKE 'hash:v1:%'
                           LIMIT 1""",
                        (workspace_id, str(resolved), row["provisional_revision"], attempted_digest),
                    ).fetchone()
                if attempted_digest and hash_checkpoint is None:
                    conn.execute(
                        """UPDATE material_ingestion_files
                           SET provisional_revision=?, state='waiting', attempted_digest=NULL,
                               completed_digest=NULL, observed_at=?
                           WHERE workspace_id=? AND file_path=?""",
                        (candidate.provisional_revision, now, workspace_id, str(resolved)),
                    )
                    return True, True
                if attempted_digest and hash_checkpoint is not None and row["state"] != "waiting":
                    # Legacy analysis may leave the observation in ``running``
                    # after the scheduled hash checkpoint already exists. The
                    # probe gate requires the durable observation to be waiting.
                    conn.execute(
                        "UPDATE material_ingestion_files SET state='waiting' "
                        "WHERE workspace_id=? AND file_path=?",
                        (workspace_id, str(resolved)),
                    )
                return None
            elif now - float(row["observed_at"]) >= stable_seconds:
                conn.execute(
                    "UPDATE material_ingestion_files SET state='waiting' "
                    "WHERE workspace_id=? AND file_path=? AND provisional_revision=?",
                    (workspace_id, str(resolved), candidate.provisional_revision),
                )
                return False, True
            return changed, False

    def bind_completed_revision_for_probe(self, candidate, stat):
        """Bind an explicitly selected completed input without resetting its analysis."""
        with self._connect() as conn:
            changed = conn.execute(
                """UPDATE material_ingestion_files SET provisional_revision=?
                   WHERE workspace_id=? AND file_path=? AND state='ready'
                     AND attempted_digest=completed_digest AND size_bytes=? AND mtime_ns=?
                     AND ctime_ns=? AND inode=?""",
                (candidate.provisional_revision, candidate.workspace_id, candidate.file_path,
                 stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino),
            )
            if changed.rowcount != 1:
                raise ValueError("请等待当前素材分析完成，或重新确认已复制的文件后再核对截取。")

    def commit_material_hash(
        self, conn: sqlite3.Connection, grant: Grant, result: MaterialHashResult, *, source_verdict,
    ) -> str:
        """Write the hash fact on the scheduler's permit transaction connection."""
        candidate = result.candidate
        if not re.fullmatch(r"[0-9a-f]{64}", result.source_sha256):
            raise ValueError("素材哈希结果无效")
        request = conn.execute(
            "SELECT owner_type, owner_id, workspace_id, input_digest, unit_key, "
            "attempt_number, state FROM device_work_requests WHERE id=?",
            (grant.request_id,),
        ).fetchone()
        if (request is None or request["owner_type"] != "material_asset"
                or (request["owner_id"], request["workspace_id"], request["input_digest"],
                    request["unit_key"], request["attempt_number"])
                != (candidate.asset_id, grant.workspace_id, grant.input_digest,
                    grant.unit_key, grant.attempt_number)
                or request["state"] not in {"granted", "yield_requested"}
                or (candidate.workspace_id, candidate.provisional_revision, candidate.unit_key)
                != (grant.workspace_id, grant.input_digest, grant.unit_key)):
            raise PermissionError("素材哈希检查点不属于当前许可尝试")
        if source_verdict(
            candidate.workspace_id, candidate.asset_id, candidate.provisional_revision,
            candidate.unit_key, conn,
        ) != "ready":
            raise ValueError("素材来源已变化，未保存过期哈希")
        checkpoint = conn.execute(
            """SELECT stage_input_digest, result_ref FROM material_analysis_checkpoints
               WHERE workspace_id=? AND asset_id=? AND provisional_revision=?
                 AND source_sha256=? AND unit_key=?""",
            (candidate.workspace_id, candidate.asset_id, candidate.provisional_revision,
             result.source_sha256, candidate.unit_key),
        ).fetchone()
        result_ref = f"sha256:{result.source_sha256}"
        if checkpoint is not None and (
            checkpoint["stage_input_digest"] != candidate.stage_input_digest
            or checkpoint["result_ref"] != result_ref
        ):
            raise ValueError("既有哈希检查点结果不匹配")
        observation = self.observation(conn, candidate.workspace_id, candidate.file_path)
        completed = observation["state"] == "ready"
        if completed and observation["completed_digest"] != result.source_sha256:
            raise ValueError("素材内容与已完成分析的摘要不一致，请重新接收素材。")
        updated = conn.execute(
            """UPDATE material_ingestion_files
               SET attempted_digest=?, state=?
               WHERE workspace_id=? AND file_path=? AND provisional_revision=?""",
            (result.source_sha256, "ready" if completed else "waiting", candidate.workspace_id, candidate.file_path,
             candidate.provisional_revision),
        )
        if updated.rowcount != 1:
            raise ValueError("素材观察已失效，未写入哈希检查点")
        if checkpoint is None:
            conn.execute(
                """INSERT INTO material_analysis_checkpoints
                   (workspace_id, asset_id, source_sha256, provisional_revision,
                    unit_key, stage_input_digest, result_ref, completed_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (candidate.workspace_id, candidate.asset_id, result.source_sha256,
                 candidate.provisional_revision, candidate.unit_key,
                 candidate.stage_input_digest, result_ref, utc_now().isoformat()),
            )
        return f"material_hash:{candidate.asset_id}:{candidate.provisional_revision}"
