"""The uploader can retire one unused, never-started private scene window."""
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from app.repository import LEGACY_WORKSPACE_ID
from app.creation_execution import CreationExecutionActor
from app.database_migrations import PRIVATE_SCENE_CANCELLATIONS_DDL
from app.device_resource_profile import DeviceProfileUnavailable
from app.device_scheduler import cancel_never_granted_request, released_device_queue_write
from app.host_resource_probes import SCENE_PREPARATION_UNIT


def _owned_request(conn, request_id, actor, local_member_token):
    row = conn.execute(
        """SELECT r.*, a.visibility AS asset_visibility,
                  json_extract(a.payload, '$.owner_user_id') AS uploader
           FROM device_work_requests r
           JOIN material_assets a ON a.workspace_id=r.workspace_id AND a.id=r.owner_id
           WHERE r.id=? AND r.workspace_id=? AND r.owner_type='material_asset'
             AND r.work_class='background' AND r.member_id IS NULL
             AND r.source_refs_json='[]'
             AND json_extract(r.resources_json, '$.kind')='material_scene_window'""",
        (request_id, actor.workspace_id),
    ).fetchone()
    if row is None or not re.fullmatch(r"scene-window:v1:[0-9]+:[0-9a-f]{64}", row["unit_key"]):
        raise KeyError(request_id)
    if row["asset_visibility"] != "private" or row["uploader"] != (actor.user_id or actor.member_id):
        raise KeyError(request_id)
    if actor.device_id is None and (
        actor.workspace_id != LEGACY_WORKSPACE_ID or not conn.execute(
            "SELECT 1 FROM local_members WHERE member_id=? AND token=?", (actor.member_id, local_member_token),
        ).fetchone()
    ):
        raise PermissionError("原上传成员身份已失效")
    return row


def _has_live_job(conn, workspace_id, asset_id):
    # Only the job's sealed input version counts. An unsealed job uses the
    # current adopted timeline. Usage receipts only qualify for that version.
    return conn.execute(
        """WITH live_jobs AS (
               SELECT j.task_id, json_extract(t.payload, '$.current_timeline_version_id') AS head_id, (
                   SELECT e.id FROM task_events e
                   WHERE e.workspace_id=j.workspace_id AND e.task_id=j.task_id AND e.job_id=j.id
                     AND ((j.kind='cover_frame_generation' AND e.event_type='cover_submitted'
                           AND e.id='event_' || j.id || '_cover_start')
                          OR (j.kind='creation_task_media' AND e.event_type='task_media_submitted'
                              AND json_extract(e.payload_json, '$.input_digest')=j.input_digest)
                          OR (j.kind='creation_task_execution' AND (
                              (e.event_type='creation_render_generation'
                               AND json_extract(e.payload_json, '$.job_input_digest')=j.input_digest)
                              OR (e.event_type='creation_execution_stage'
                                  AND json_extract(e.payload_json, '$.execution_purpose')='render_current'
                                  AND json_extract(e.payload_json, '$.input_digest')=j.input_digest))))
                   ORDER BY e.rowid DESC LIMIT 1
               ) AS input_event_id
               FROM job_runs j JOIN creation_tasks t ON t.workspace_id=j.workspace_id AND t.id=j.task_id
               WHERE j.workspace_id=? AND j.status IN ('queued','running','interrupted')
           ), live_job_inputs AS (
               SELECT j.task_id, COALESCE(CASE e.event_type
                   WHEN 'cover_submitted' THEN
                     json_extract(json_extract(e.payload_json, '$.command.operation_json'), '$.base_version_id')
                   WHEN 'task_media_submitted' THEN json_extract(e.payload_json, '$.input_facts.base_version_id')
                   ELSE json_extract(e.payload_json, '$.input_timeline_version_id')
               END, j.head_id) AS version_id, json_extract(e.payload_json, '$.input_facts') AS source_facts
               FROM live_jobs j LEFT JOIN task_events e ON e.id=j.input_event_id
           )
           SELECT 1 FROM live_job_inputs j
           WHERE EXISTS (SELECT 1 FROM json_tree(j.source_facts) ref WHERE ref.key='asset_id' AND ref.atom=?)
              OR EXISTS (
                 SELECT 1 FROM timeline_versions v, json_tree(v.snapshot_json) clip
                 WHERE v.workspace_id=? AND v.task_id=j.task_id AND v.id=j.version_id
                   AND clip.key='asset_id' AND clip.atom=?
              ) OR EXISTS (
                 SELECT 1 FROM material_segment_usage u
                 WHERE u.workspace_id=? AND u.task_id=j.task_id AND u.timeline_version_id=j.version_id AND u.asset_id=?
              )
           LIMIT 1""",
        (workspace_id, asset_id, workspace_id, asset_id, workspace_id, asset_id),
    ).fetchone() is not None


def _has_live_dependents(conn, row, scene_request_for_preparation):
    workspace_id, asset_id = row["workspace_id"], row["owner_id"]
    preparations = conn.execute(
        """SELECT owner_id,workspace_id,member_id,input_digest FROM device_work_requests
           WHERE workspace_id=? AND owner_type='device_preparation' AND unit_key=?
             AND state IN ('waiting','blocked','granted','yield_requested')""",
        (workspace_id, SCENE_PREPARATION_UNIT),
    )
    for preparation in preparations:
        try:
            if scene_request_for_preparation(preparation) == row["id"]:
                return True
        except (OSError, KeyError, TypeError, ValueError, DeviceProfileUnavailable) as exc:
            raise ValueError("无法核实活动场景窗准备的原请求，请先核对该准备") from exc
    return conn.execute(
        """SELECT 1 FROM device_work_requests d, json_each(d.source_refs_json) ref
           WHERE d.id<>? AND d.state IN ('waiting','blocked','granted','yield_requested')
             AND json_extract(ref.value, '$.workspace_id')=?
             AND json_extract(ref.value, '$.object_type')='material_asset'
             AND json_extract(ref.value, '$.object_id')=?
           UNION ALL
           SELECT 1 FROM material_analysis_runs
           WHERE workspace_id=? AND asset_id=? AND status='running'
           UNION ALL
           SELECT 1 FROM material_ingestion_files f
           JOIN material_assets a ON a.workspace_id=f.workspace_id AND a.file_path=f.file_path
           WHERE a.workspace_id=? AND a.id=? AND f.state='running'
           LIMIT 1""",
        (row["id"], workspace_id, asset_id, workspace_id, asset_id, workspace_id, asset_id),
    ).fetchone() is not None or _has_live_job(conn, workspace_id, asset_id)


def _receipt(conn, row, actor, reason):
    if not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='private_scene_cancellations'",
    ).fetchone():
        return None
    event = conn.execute(
        """SELECT id,actor_id,prior_state,prior_wait_reason,reason,cancelled_at
           FROM private_scene_cancellations WHERE request_id=?""", (row["id"],),
    ).fetchone()
    if event is None:
        return None
    if (row["state"] != "cancelled" or row["wait_reason"] != "user_cancelled"
            or event["actor_id"] != (actor.user_id or actor.member_id) or event["reason"] != reason):
        raise ValueError("该请求已有取消回执，请使用原取消理由重试")
    return {
        "request_id": row["id"], "asset_id": row["owner_id"], "state": row["state"],
        "audit_id": event["id"], "actor_id": event["actor_id"], "prior_state": event["prior_state"],
        "prior_wait_reason": event["prior_wait_reason"], "reason": event["reason"],
        "cancelled_at": event["cancelled_at"],
    }


def cancel_private_scene_analysis(database_path: Path, lock_path: Path, request_id: str,
                                  *, actor: CreationExecutionActor, reason: str, local_member_token: str,
                                  scene_request_for_preparation):
    """Replay the stored result or cancel and append its audit in one transaction."""
    database = Path(database_path).resolve()
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        receipt = _receipt(conn, _owned_request(conn, request_id, actor, local_member_token), actor, reason)
        if receipt is not None:
            return receipt

    with released_device_queue_write(database, lock_path) as conn:
        row = _owned_request(conn, request_id, actor, local_member_token)
        receipt = _receipt(conn, row, actor, reason)
        if receipt is not None:
            return receipt
        if (conn.execute(
                """SELECT 1 FROM material_analysis_checkpoints
                   WHERE workspace_id=? AND asset_id=? AND source_sha256=? AND unit_key=?""",
                (row["workspace_id"], row["owner_id"], row["input_digest"], row["unit_key"]),
            ).fetchone() or _has_live_dependents(conn, row, scene_request_for_preparation)):
            raise ValueError("场景分析已有检查点、仍被活动工作使用或依赖无法核实")
        now = datetime.now(timezone.utc).isoformat()
        cancel_never_granted_request(conn, row, now=now)
        conn.execute(PRIVATE_SCENE_CANCELLATIONS_DDL)
        conn.execute(
            """INSERT INTO private_scene_cancellations
               (request_id,actor_id,prior_state,prior_wait_reason,reason,cancelled_at)
               VALUES (?,?,?,?,?,?)""",
            (row["id"], actor.user_id or actor.member_id, row["state"], row["wait_reason"], reason, now),
        )
        row = _owned_request(conn, request_id, actor, local_member_token)
        return _receipt(conn, row, actor, reason)
