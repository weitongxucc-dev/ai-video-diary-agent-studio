"""Execution artifacts, task events and original edit-request receipts."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext
from datetime import datetime
import hashlib
import json
import re
import sqlite3

from app.creation.contracts import (
    ArtifactRecord as _ArtifactRecord,
    CreationTask,
    JobRun,
    TaskEvent as _TaskEvent,
    validate_logical_reference as _validate_logical_reference,
)
from app.creation.media_job_timing import DeviceQueueWindow
from app.persistence_json import _json_object
from app.models import utc_now


def _validate_artifact_record(artifact: _ArtifactRecord) -> None:
    if not all(
        value.strip()
        for value in (
            artifact.id,
            artifact.workspace_id,
            artifact.task_id,
            artifact.kind,
            artifact.logical_ref,
            artifact.sha256,
            artifact.producer_job_id,
        )
    ):
        raise ValueError("产物记录缺少必要标识、逻辑引用或摘要")
    _validate_logical_reference(artifact.logical_ref, "产物逻辑引用")
    if not re.fullmatch(r"[0-9a-f]{64}", artifact.sha256):
        raise ValueError("产物摘要必须是小写 SHA-256")
    if artifact.size_bytes < 0:
        raise ValueError("产物大小不能为负数")
    for reference in artifact.input_refs:
        _validate_logical_reference(reference, "产物输入引用")


def _validate_task_event(event: _TaskEvent) -> None:
    if not all(
        value.strip()
        for value in (
            event.id,
            event.workspace_id,
            event.task_id,
            event.event_type,
        )
    ):
        raise ValueError("任务事件缺少必要标识或类型")
    if event.job_id is not None and not event.job_id.strip():
        raise ValueError("任务事件的运行记录 ID 不能为空")
    _json_object(event.payload)


class ExecutionRecordStore:
    def __init__(
        self,
        connection_factory: Callable[[], sqlite3.Connection],
        *,
        require_task: Callable[[sqlite3.Connection, str, str], CreationTask],
        job_belongs: Callable[[sqlite3.Connection, str, str, str], bool],
        decode_reference_list: Callable[[str], list[str]],
        decode_payload_object: Callable[[str], dict[str, object]],
    ):
        self._connect = connection_factory
        self._require_creation_task = require_task
        self._job_belongs = job_belongs
        self._decode_reference_list = decode_reference_list
        self._decode_payload_object = decode_payload_object

    @staticmethod
    def edit_request_event_id(workspace_id: str, member_id: str, request_id, phase: str) -> str:
        identity = hashlib.sha256(json.dumps(
            [workspace_id, member_id, str(request_id), phase], sort_keys=True,
            ensure_ascii=False, separators=(",", ":"), default=str).encode()).hexdigest()
        return f"event_edit_request_{identity}"

    def claim_edit_request(self, task, member_id, request_id, phase, inputs, *, write_guard=None, connection=None):
        event_id = self.edit_request_event_id(task.workspace_id, member_id, request_id, phase)
        digest = hashlib.sha256(json.dumps([task.id, inputs], sort_keys=True,
            ensure_ascii=False, separators=(",", ":"), default=str).encode()).hexdigest()
        with (self._connect() if connection is None else nullcontext(connection)) as conn:
            if connection is None:
                conn.execute("BEGIN IMMEDIATE")
            if write_guard is not None:
                write_guard(conn)
            row = conn.execute("SELECT payload_json FROM task_events WHERE id=?", (event_id,)).fetchone()
            if row:
                previous = json.loads(row["payload_json"])
                if previous["input_digest"] != digest:
                    raise ValueError("请求身份已绑定不同编辑输入")
                return event_id, False
            self.append_task_event(_TaskEvent(id=event_id, workspace_id=task.workspace_id,
                task_id=task.id, job_id=None, event_type="edit_request_claimed",
                payload={"member_id": member_id, "request_id": str(request_id), "phase": phase,
                         "input_digest": digest, "inputs": inputs}, created_at=utc_now()), connection=conn)
        return event_id, True

    def save_edit_request_result(self, task, event_id, *, status_code, response, connection=None):
        return self.append_task_event(_TaskEvent(id=event_id + "_result", workspace_id=task.workspace_id,
            task_id=task.id, job_id=None, event_type="edit_request_result",
            payload={"status_code": status_code, "response": response}, created_at=utc_now()), connection=connection)

    def read_edit_request_result(self, task, event_id, *, connection=None):
        try:
            event = self.get_task_event(task.workspace_id, event_id + "_result", connection=connection)
        except KeyError:
            return None
        return event.payload

    def create_artifact_record(self, artifact: _ArtifactRecord, *, connection: sqlite3.Connection | None = None) -> _ArtifactRecord:
        _validate_artifact_record(artifact)
        with (self._connect() if connection is None else nullcontext(connection)) as conn:
            self._require_creation_task(conn, artifact.workspace_id, artifact.task_id)
            if not self._job_belongs(conn, artifact.workspace_id, artifact.task_id, artifact.producer_job_id):
                raise ValueError('产物生产任务不属于当前工作区与创作任务')
            existing_row = conn.execute(
                "SELECT * FROM artifact_records WHERE id = ?",
                (artifact.id,),
            ).fetchone()
            if existing_row is None:
                existing_row = conn.execute(
                    """
                    SELECT * FROM artifact_records
                    WHERE workspace_id = ? AND logical_ref = ?
                    """,
                    (artifact.workspace_id, artifact.logical_ref),
                ).fetchone()
            if existing_row is not None:
                persisted = self.artifact_from_row(existing_row)
                if persisted != artifact:
                    raise ValueError("产物记录或逻辑引用已存在，且领域字段不一致")
                return persisted
            try:
                conn.execute(
                    """
                    INSERT INTO artifact_records
                        (id, workspace_id, task_id, kind, logical_ref, sha256,
                         size_bytes, producer_job_id, input_refs_json, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        artifact.id,
                        artifact.workspace_id,
                        artifact.task_id,
                        artifact.kind,
                        artifact.logical_ref,
                        artifact.sha256,
                        artifact.size_bytes,
                        artifact.producer_job_id,
                        json.dumps(artifact.input_refs, ensure_ascii=False),
                        artifact.created_at.isoformat(),
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError("产物记录或逻辑引用已存在") from exc
            row = conn.execute("SELECT * FROM artifact_records WHERE workspace_id=? AND id=?", (artifact.workspace_id, artifact.id)).fetchone()
            return self.artifact_from_row(row)

    def get_artifact_record(
        self, workspace_id: str, artifact_id: str, *, connection=None
    ) -> _ArtifactRecord:
        with nullcontext(connection) if connection is not None else self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM artifact_records WHERE workspace_id = ? AND id = ?",
                (workspace_id, artifact_id),
            ).fetchone()
        if row is None:
            raise KeyError(artifact_id)
        return self.artifact_from_row(row)

    def list_artifact_records(
        self, workspace_id: str, task_id: str, *, connection=None
    ) -> list[_ArtifactRecord]:
        with self._connect() if connection is None else nullcontext(connection) as conn:
            self._require_creation_task(conn, workspace_id, task_id)
            rows = conn.execute(
                """
                SELECT * FROM artifact_records
                WHERE workspace_id = ? AND task_id = ? ORDER BY created_at ASC, id ASC
                """,
                (workspace_id, task_id),
            ).fetchall()
        return [self.artifact_from_row(row) for row in rows]

    def append_task_event(self, event: _TaskEvent, *, connection: sqlite3.Connection | None = None) -> _TaskEvent:
        _validate_task_event(event)
        with (self._connect() if connection is None else nullcontext(connection)) as conn:
            self._require_creation_task(conn, event.workspace_id, event.task_id)
            if event.job_id is not None:
                if not self._job_belongs(conn, event.workspace_id, event.task_id, event.job_id):
                    raise ValueError('任务事件关联的运行记录不属于当前任务')
            existing_row = conn.execute(
                "SELECT * FROM task_events WHERE id = ?",
                (event.id,),
            ).fetchone()
            if existing_row is not None:
                persisted = self.task_event_from_row(existing_row)
                if persisted != event:
                    raise ValueError("任务事件 ID 已存在，且领域字段不一致")
                return persisted
            try:
                conn.execute(
                    """
                    INSERT INTO task_events
                        (id, workspace_id, task_id, job_id, event_type,
                         payload_json, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        event.id,
                        event.workspace_id,
                        event.task_id,
                        event.job_id,
                        event.event_type,
                        _json_object(event.payload),
                        event.created_at.isoformat(),
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raced = conn.execute(
                    "SELECT * FROM task_events WHERE id = ?", (event.id,)
                ).fetchone()
                if raced is not None:
                    persisted = self.task_event_from_row(raced)
                    if persisted != event:
                        raise ValueError("任务事件 ID 已存在，且领域字段不一致") from exc
                    return persisted
                # A rejected INSERT without a matching row is a storage failure.
                raise
        return event if connection is not None else self.get_task_event(event.workspace_id, event.id)

    def get_task_event(self, workspace_id: str, event_id: str, *,
                       connection: sqlite3.Connection | None = None) -> _TaskEvent:
        with (self._connect() if connection is None else nullcontext(connection)) as conn:
            row = conn.execute(
                "SELECT * FROM task_events WHERE workspace_id = ? AND id = ?",
                (workspace_id, event_id),
            ).fetchone()
        if row is None:
            raise KeyError(event_id)
        return self.task_event_from_row(row)

    def latest_task_resource_admission(self, workspace_id: str, task_id: str, job_id: str,
                                       request_id: str, *,
                                       connection: sqlite3.Connection | None = None) -> _TaskEvent | None:
        with (self._connect() if connection is None else nullcontext(connection)) as conn:
            self._require_creation_task(conn, workspace_id, task_id)
            row = conn.execute(
                "SELECT * FROM task_events WHERE workspace_id=? AND task_id=? AND job_id=? "
                "AND event_type='task_media_resource_admission' "
                "AND json_extract(payload_json, '$.device_request_id')=? "
                "ORDER BY json_extract(payload_json, '$.attempt_number') DESC, "
                "COALESCE(json_extract(payload_json, '$.last_grant_generation'), -1) DESC, "
                "created_at DESC, rowid DESC LIMIT 1",
                (workspace_id, task_id, job_id, request_id),
            ).fetchone()
        return self.task_event_from_row(row) if row is not None else None

    def staged_audio_input_referenced(self, workspace_id: str, relative: str) -> bool:
        with self._connect() as conn:
            referenced = conn.execute("SELECT 1 FROM task_events WHERE workspace_id=? AND event_type='task_media_submitted' AND json_extract(payload_json,'$.arguments.audio.staged_input')=? LIMIT 1", (workspace_id, relative)).fetchone()
        return referenced is not None

    def list_observation_job_starts(self, workspace_id: str, task_id: str, job_kind: str, member_id: str, *,
                                    job_ids: tuple[str, str] | None = None) -> list[dict[str, object]]:
        scope = "AND j.id IN (?, ?)" if job_ids is not None else ""
        with self._connect() as conn:
            rows = conn.execute(f"""SELECT j.id, e.payload_json FROM job_runs j JOIN task_events e
            ON e.workspace_id=j.workspace_id AND e.task_id=j.task_id AND e.job_id=j.id
            AND e.id='event_' || j.id || '_start'
            WHERE j.workspace_id=? AND j.task_id=? AND j.kind=?
            AND json_extract(e.payload_json,'$.operation')='output_observation'
            AND json_extract(e.payload_json,'$.member_id')=?
            {scope}
            ORDER BY j.created_at DESC,j.id DESC LIMIT 5""",
                (workspace_id, task_id, job_kind, member_id, *(job_ids or ()))).fetchall()
        return [dict(row) for row in rows]

    def final_observation_request_rows(self, workspace_id, task_id, member_id, version_id, sequence):
        """Read current final-target starts and claims in a single database snapshot."""
        with self._connect() as conn:
            conn.execute("BEGIN")
            jobs = conn.execute("""SELECT j.id, j.status, start.payload_json, result.payload_json AS result_json
                FROM task_events start JOIN job_runs j ON j.workspace_id=start.workspace_id
                AND j.task_id=start.task_id AND start.id='event_' || j.id || '_start'
                LEFT JOIN task_events result ON result.workspace_id=start.workspace_id
                AND result.task_id=start.task_id AND result.id='event_' || j.id || '_result'
                WHERE start.workspace_id=? AND start.task_id=? AND start.event_type='task_media_submitted'
                AND json_extract(start.payload_json,'$.operation')='output_observation'
                AND coalesce(json_extract(start.payload_json,'$.user_id'),json_extract(start.payload_json,'$.member_id'))=?
                AND json_extract(start.payload_json,'$.arguments.payload.target.kind')='final'
                AND json_extract(start.payload_json,'$.input_facts.base_version_id')=?
                AND json_extract(start.payload_json,'$.input_facts.timeline_sequence')=?
                ORDER BY start.created_at DESC, start.id DESC""",
                (workspace_id, task_id, member_id, version_id, sequence)).fetchall()
            claims = conn.execute("""SELECT claim.payload_json, result.payload_json AS result_json
                FROM task_events claim LEFT JOIN task_events result ON result.workspace_id=claim.workspace_id
                AND result.task_id=claim.task_id AND result.id=claim.id || '_result'
                WHERE claim.workspace_id=? AND claim.task_id=? AND claim.event_type='edit_request_claimed'
                AND json_extract(claim.payload_json,'$.member_id')=?
                AND json_extract(claim.payload_json,'$.phase')='observation'
                AND json_extract(claim.payload_json,'$.inputs.target.kind')='final'
                AND json_extract(claim.payload_json,'$.inputs.expected_timeline_version_id')=?
                AND json_extract(claim.payload_json,'$.inputs.expected_timeline_sequence')=?
                ORDER BY claim.created_at DESC, claim.id DESC""",
                (workspace_id, task_id, member_id, version_id, sequence)).fetchall()
        return jobs, claims

    def list_observation_target_artifacts(
        self, workspace_id: str, task_id: str, job_kind: str, member_id: str,
        base_version_id: str | None, *, sources: bool = False, after: str | None = None, limit: int = 10,
    ) -> list[dict[str, object]]:
        if sources:
            # Artifact ids give a stable cursor even when a file is missing or replaced.
            scope = """a.kind='graphic_source' AND substr(a.logical_ref,-4)='.png'
                AND (? IS NULL OR a.id < ?) ORDER BY a.id DESC"""
            scope_args = (after, after)
        else:
            scope = """substr(a.logical_ref,-4)='.mp4'
                AND json_extract(e.payload_json,'$.input_facts.base_version_id') IS ?
                ORDER BY j.created_at DESC,a.id DESC"""
            scope_args = (base_version_id,)
        with self._connect() as conn:
            rows = conn.execute(f"""SELECT a.id,a.sha256,a.producer_job_id,e.payload_json
                FROM artifact_records a
                JOIN job_runs j ON j.workspace_id=a.workspace_id AND j.task_id=a.task_id AND j.id=a.producer_job_id
                JOIN task_events e ON e.workspace_id=j.workspace_id AND e.task_id=j.task_id
                    AND e.id='event_' || j.id || '_start'
                WHERE a.workspace_id=? AND a.task_id=? AND j.kind=? AND j.status='succeeded'
                AND json_extract(e.payload_json,'$.member_id')=? AND {scope} LIMIT ?""",
                (workspace_id, task_id, job_kind, member_id, *scope_args, limit)).fetchall()
        return [dict(row) for row in rows]

    def list_task_events(self, workspace_id: str, task_id: str) -> list[_TaskEvent]:
        with self._connect() as conn:
            self._require_creation_task(conn, workspace_id, task_id)
            rows = conn.execute(
                """
                SELECT * FROM task_events
                WHERE workspace_id = ? AND task_id = ? ORDER BY created_at ASC, id ASC
                """,
                (workspace_id, task_id),
            ).fetchall()
        return [self.task_event_from_row(row) for row in rows]

    def read_job_progress_assistant_turn(self, job: JobRun, member_id: str | None) -> str | None:
        """Project a unique original submission, never a later observation of the job."""
        if not member_id or job.kind != "creation_task_execution":
            return None
        with self._connect() as conn:
            turns = conn.execute(
                """SELECT DISTINCT t.id, c.member_id, opened.payload_json AS start_payload,
                       e.payload_json AS locator_payload,
                       CASE WHEN json_extract(r.request_context_json,'$.source_kind')='business_event'
                            THEN original.turn_id
                            WHEN t.user_message<>'' THEN t.id END AS command_turn_id
                FROM task_events e
                JOIN job_runs j ON j.id=e.job_id AND j.workspace_id=e.workspace_id AND j.task_id=e.task_id
                JOIN task_events opened ON opened.id='event_'||j.id||'_start'
                    AND opened.workspace_id=j.workspace_id AND opened.task_id=j.task_id AND opened.job_id=j.id
                    AND opened.event_type='creation_execution_started'
                    AND json_extract(e.payload_json,'$.original_start_event_id')=opened.id
                    AND json_extract(opened.payload_json,'$.input_digest')=j.input_digest
                JOIN assistant_conversation_turns t ON t.id=json_extract(e.payload_json,'$.source.assistant_turn_id')
                JOIN assistant_conversations c ON c.id=t.conversation_id AND c.workspace_id=j.workspace_id
                JOIN assistant_conversation_request_receipts r ON r.turn_id=t.id AND r.conversation_id=c.id
                    AND r.workspace_id=c.workspace_id AND r.member_id=c.member_id AND r.outcome='consumed'
                    AND r.scope_kind='task' AND r.scope_id=j.task_id
                LEFT JOIN assistant_conversation_request_receipts original
                    ON original.turn_id=json_extract(r.request_context_json,'$.original_turn_id')
                    AND original.workspace_id=r.workspace_id AND original.member_id=r.member_id
                    AND original.conversation_id=r.conversation_id AND original.scope_kind=r.scope_kind
                    AND original.scope_id=r.scope_id AND original.outcome='consumed'
                    AND original.user_message<>'' AND original.turn_id<>t.id
                    AND json_extract(original.request_context_json,'$.source_kind') IS NOT 'business_event'
                WHERE e.workspace_id=? AND e.task_id=? AND e.job_id=? AND j.input_digest=?
                  AND json_extract(r.request_context_json,'$.source_input_id') IS NULL
                  AND json_extract(r.request_context_json,'$.source_input_turn_id') IS NULL
                  AND e.event_type='assistant_execution_located'
                  AND json_extract(e.payload_json,'$.job_id')=j.id
                  AND json_extract(e.payload_json,'$.input_digest')=j.input_digest
                  AND json_extract(e.payload_json,'$.source.workspace_id')=j.workspace_id
                  AND json_extract(e.payload_json,'$.source.task_id')=j.task_id
                  AND json_extract(e.payload_json,'$.source.conversation_id')=c.id
                  AND json_extract(e.payload_json,'$.source.member_id')=c.member_id
                  AND e.id='event_assistant_execution_locator_'||t.id
                  AND json_extract(e.payload_json,'$.source.action')='start'
                  AND json_extract(e.payload_json,'$.source.input_id') IS NULL
                  AND json_extract(e.payload_json,'$.source.input_turn_id') IS NULL
                LIMIT 2""",
                (job.workspace_id, job.task_id, job.id, job.input_digest),
            ).fetchall()
        if len(turns) != 1 or turns[0]["member_id"] != member_id:
            return None

        # Signed execution is device-bound, while the conversation belongs to the user.
        from app.creation_execution import CreationExecutionActor

        row = turns[0]
        try:
            actor = CreationExecutionActor.from_event(job.workspace_id, json.loads(row["start_payload"]))
        except (KeyError, ValueError, TypeError, AttributeError):
            return None
        if (actor.user_id or actor.member_id) != member_id:
            return None
        source = json.loads(row["locator_payload"])["source"]
        if actor.user_id is not None or "actor_identity" in source:
            if source.get("actor_identity") != actor.identity_payload():
                return None
        return row["command_turn_id"]

    def read_job_timing_facts(self, workspace_id: str, task_id: str, job_id: str, member_id: str
                              ) -> tuple[list[_TaskEvent], list[DeviceQueueWindow]]:
        with self._connect() as conn:
            conn.execute("BEGIN")
            job = conn.execute(
                "SELECT input_digest FROM job_runs WHERE workspace_id=? AND task_id=? AND id=?",
                (workspace_id, task_id, job_id),
            ).fetchone()
            if job is None:
                raise KeyError(job_id)
            rows = conn.execute(
                """SELECT e.* FROM task_events e
                JOIN device_work_requests r
                  ON r.id=json_extract(e.payload_json,'$.request_id')
                 AND r.unit_key=json_extract(e.payload_json,'$.unit_key')
                 AND r.workspace_id=e.workspace_id AND r.owner_id=e.job_id
                WHERE e.workspace_id=? AND e.task_id=? AND e.job_id=?
                  AND e.event_type IN ('task_execution_unit_started','task_execution_unit_settled')
                  AND r.owner_type='creation_job' AND r.member_id=? AND r.input_digest=?
                  AND json_type(e.payload_json,'$.permit_generation')='integer'
                  AND json_extract(e.payload_json,'$.permit_generation') BETWEEN 1 AND r.last_grant_generation
                ORDER BY e.rowid""",
                (workspace_id, task_id, job_id, member_id, job["input_digest"]),
            ).fetchall()
            queue = conn.execute(
                """SELECT r.id AS request_id, r.unit_key, r.last_grant_generation, w.permit_generation,
                          w.queued_at_utc, w.granted_at_utc, w.epoch, w.attempt_number
                FROM device_work_requests r
                LEFT JOIN device_request_queue_windows w ON w.request_id=r.id
                WHERE r.workspace_id=? AND r.owner_type='creation_job' AND r.owner_id=?
                  AND r.member_id=? AND r.input_digest=?
                ORDER BY w.epoch, r.id""",
                (workspace_id, job_id, member_id, job["input_digest"]),
            ).fetchall()
        events = [self.task_event_from_row(row) for row in rows]
        measured = {(row["request_id"], row["permit_generation"]) for row in queue if row["epoch"] is not None}
        legacy = {(row["request_id"], row["last_grant_generation"]) for row in queue
                  if row["epoch"] is None or row["last_grant_generation"] is not None}
        historical = {(event.payload["request_id"], event.payload["permit_generation"]) for event in events
                      if event.payload.get("usage_id") == f'{event.payload["request_id"]}:{event.payload["permit_generation"]}'}
        units = {row["request_id"]: row["unit_key"] for row in queue}
        unidentified = sorted((legacy | historical) - measured, key=lambda entry: (entry[0], entry[1] or 0))
        windows = [DeviceQueueWindow(request_id, units[request_id], None, None, generation, None, None)
                   for request_id, generation in unidentified]
        windows.extend(DeviceQueueWindow(row["request_id"], row["unit_key"], row["attempt_number"], row["epoch"],
                                        row["permit_generation"], row["queued_at_utc"], row["granted_at_utc"])
                       for row in queue if row["epoch"] is not None)
        return events, windows

    def artifact_from_row(self, row: sqlite3.Row) -> _ArtifactRecord:
        return _ArtifactRecord(
            id=str(row["id"]),
            workspace_id=str(row["workspace_id"]),
            task_id=str(row["task_id"]),
            kind=str(row["kind"]),
            logical_ref=str(row["logical_ref"]),
            sha256=str(row["sha256"]),
            size_bytes=int(row["size_bytes"]),
            producer_job_id=str(row["producer_job_id"]),
            input_refs=self._decode_reference_list(str(row["input_refs_json"])),
            created_at=datetime.fromisoformat(str(row["created_at"])),
        )

    def task_event_from_row(self, row: sqlite3.Row) -> _TaskEvent:
        return _TaskEvent(
            id=str(row["id"]),
            workspace_id=str(row["workspace_id"]),
            task_id=str(row["task_id"]),
            job_id=str(row["job_id"]) if row["job_id"] is not None else None,
            event_type=str(row["event_type"]),
            payload=self._decode_payload_object(str(row["payload_json"])),
            created_at=datetime.fromisoformat(str(row["created_at"])),
        )

    @staticmethod
    def registered_job_output_refs(connection, workspace_id, task_id, job_id):
        return {
            str(artifact_row["logical_ref"])
            for artifact_row in connection.execute(
                """
                SELECT logical_ref FROM artifact_records
                WHERE workspace_id = ? AND task_id = ? AND producer_job_id = ?
                """,
                (workspace_id, task_id, job_id),
            ).fetchall()
        }

    @staticmethod
    def output_producers(connection, workspace_id, task_id, references):
        placeholders = ", ".join("?" for _ in references)
        rows = connection.execute(
            f"SELECT logical_ref, producer_job_id FROM artifact_records WHERE workspace_id = ? AND task_id = ? AND logical_ref IN ({placeholders})",
            (workspace_id, task_id, *references),
        ).fetchall()
        return {str(row["logical_ref"]): str(row["producer_job_id"]) for row in rows}


    @staticmethod
    def knowledge_adoption_request(connection, event_id):
        return connection.execute(
            "SELECT task_id,payload_json FROM task_events WHERE id=?", (event_id,),
        ).fetchone()

    @staticmethod
    def knowledge_adoption_receipt(connection, workspace_id, event_id):
        return connection.execute(
            "SELECT task_id,payload_json FROM task_events WHERE workspace_id=? AND id=? AND event_type='task_knowledge_adopted'",
            (workspace_id, event_id),
        ).fetchone()

    @staticmethod
    def task_knowledge_was_adopted(connection, workspace_id, task_id):
        return connection.execute(
            "SELECT 1 FROM task_events WHERE workspace_id=? AND task_id=? AND event_type='task_knowledge_adopted' "
            "AND json_extract(payload_json,'$.receipt.status')='adopted' LIMIT 1",
            (workspace_id, task_id),
        ).fetchone() is not None

    def assistant_execution_projection_rows(self):
        with self._connect() as conn:
            return conn.execute("""SELECT e.*,j.status FROM task_events e JOIN job_runs j
                ON j.workspace_id=e.workspace_id AND j.id=e.job_id
                WHERE e.event_type='assistant_execution_located' AND j.kind='creation_task_execution'
                AND j.status IN ('succeeded','failed','cancelled')
                AND NOT EXISTS(SELECT 1 FROM task_events done WHERE done.id='event_assistant_execution_'||e.id||'_'||j.status)
                ORDER BY e.created_at LIMIT 16""").fetchall()


    def assistant_business_candidates(self, *, limit: int = 32) -> list[dict]:
        """Pending projections of existing jobs/proposals, never another queue."""
        with self._connect() as conn:
            jobs = conn.execute(
                "SELECT j.id,j.workspace_id,j.task_id,j.status,j.created_at,e.payload_json "
                "FROM job_runs j JOIN task_events e ON e.workspace_id=j.workspace_id AND e.job_id=j.id "
                "WHERE e.event_type='task_media_submitted' AND j.status IN ('succeeded','failed','cancelled') "
                "AND json_extract(e.payload_json,'$.arguments._typed_source.assistant_turn_id') IS NOT NULL "
                "AND NOT EXISTS (SELECT 1 FROM task_events done WHERE done.id='event_assistant_job_'||j.id||'_'||j.status) "
                "ORDER BY j.created_at LIMIT ?", (limit,),
            ).fetchall()
            candidates = [{"kind": "job", "id": row["id"], "workspace_id": row["workspace_id"],
                "task_id": row["task_id"], "status": row["status"], "created_at": row["created_at"],
                "source": json.loads(row["payload_json"])["arguments"]["_typed_source"],
                "event_id": f"event_assistant_job_{row['id']}_{row['status']}"} for row in jobs]
            proposals = conn.execute(
                "SELECT p.id,p.workspace_id,p.task_id,p.status,p.created_at,i.constraints_json "
                "FROM edit_proposals p JOIN edit_intents i ON i.id=p.intent_id AND i.workspace_id=p.workspace_id "
                "WHERE json_extract(i.constraints_json,'$.request_source.assistant_turn_id') IS NOT NULL "
                "AND p.status IN ('proposed','confirmed','rejected','expired') "
                "AND (p.status!='proposed' OR (json_extract(i.constraints_json,'$.request_source.media_job_id') IS NULL "
                "AND NOT EXISTS (SELECT 1 FROM task_events submitted WHERE submitted.workspace_id=p.workspace_id "
                "AND submitted.task_id=p.task_id AND submitted.event_type='task_media_submitted' "
                "AND json_extract(submitted.payload_json,'$.arguments._typed_source.request_id')=json_extract(i.constraints_json,'$.request_source.request_id')))) "
                "AND NOT EXISTS (SELECT 1 FROM task_events done WHERE done.id='event_assistant_proposal_'||p.id||'_'||p.status) "
                "ORDER BY p.created_at LIMIT ?", (limit,),
            ).fetchall()
            candidates.extend({"kind": "proposal", "id": row["id"], "workspace_id": row["workspace_id"],
                "task_id": row["task_id"], "status": row["status"], "created_at": row["created_at"],
                "source": json.loads(row["constraints_json"])["request_source"],
                "event_id": f"event_assistant_proposal_{row['id']}_{row['status']}"} for row in proposals)
            requests = conn.execute(
                "SELECT e.* FROM task_events e WHERE e.event_type='assistant_edit_request_located' "
                "AND (json_extract(e.payload_json,'$.locator.status') IN ('rejected','not_submitted') "
                "OR EXISTS (SELECT 1 FROM task_events receipt WHERE receipt.id=json_extract(e.payload_json,'$.request_event_id')||'_result')) "
                "AND NOT EXISTS (SELECT 1 FROM task_events done WHERE done.id='event_assistant_request_'||e.id) "
                "ORDER BY e.created_at LIMIT ?", (limit,),
            ).fetchall()
            candidates.extend({"kind": "request", "id": row["id"], "workspace_id": row["workspace_id"],
                "task_id": row["task_id"], "created_at": row["created_at"], "status": "recorded",
                "source": json.loads(row["payload_json"])["source"], "request": json.loads(row["payload_json"]),
                "event_id": f"event_assistant_request_{row['id']}"} for row in requests)
        return candidates

    def goal_completed_source_rows(self, workspace_id, task_id, conversation_id, member_id):
        with self._connect() as conn:
            return conn.execute("SELECT j.id,e.payload_json FROM job_runs j JOIN task_events e "
                "ON e.workspace_id=j.workspace_id AND e.job_id=j.id WHERE j.workspace_id=? AND j.task_id=? "
                "AND j.status='succeeded' AND e.event_type='task_media_submitted' "
                "AND json_extract(e.payload_json,'$.result_kind')='graphic_source' "
                "AND json_extract(e.payload_json,'$.operation') IN ('media_script_preview','media_script_tool_preview') "
                "AND json_extract(e.payload_json,'$.arguments._typed_source.conversation_id')=? "
                "AND json_extract(e.payload_json,'$.arguments._typed_source.member_id')=? ORDER BY j.created_at,j.id",
                (workspace_id, task_id, conversation_id, member_id)).fetchall()


    def goal_pending_preview_rows(self, workspace_id, task_id, timeline_version_id, conversation_id, member_id):
        with self._connect() as conn:
            proposals = conn.execute("SELECT p.id,i.constraints_json FROM edit_proposals p JOIN edit_intents i "
                "ON i.workspace_id=p.workspace_id AND i.id=p.intent_id WHERE p.workspace_id=? AND p.task_id=? "
                "AND p.status='proposed' AND json_extract(p.operation_json,'$.payload.base_version_id') IS ? "
                "AND json_extract(i.constraints_json,'$.request_source.conversation_id')=? "
                "AND json_extract(i.constraints_json,'$.request_source.member_id')=? ORDER BY p.created_at",
                (workspace_id, task_id, timeline_version_id, conversation_id, member_id)).fetchall()
            jobs = conn.execute("SELECT j.id,e.payload_json FROM job_runs j JOIN task_events e "
                "ON e.workspace_id=j.workspace_id AND e.job_id=j.id WHERE j.workspace_id=? AND j.task_id=? "
                "AND e.event_type='task_media_submitted' AND j.status IN ('queued','running','interrupted') "
                "AND json_extract(e.payload_json,'$.result_kind')='edit_preview' "
                "AND json_extract(e.payload_json,'$.arguments._typed_source.expected_timeline_version_id') IS ? "
                "AND json_extract(e.payload_json,'$.arguments._typed_source.conversation_id')=? "
                "AND json_extract(e.payload_json,'$.arguments._typed_source.member_id')=? ORDER BY j.created_at",
                (workspace_id, task_id, timeline_version_id, conversation_id, member_id)).fetchall()
        return proposals, jobs


    def goal_request_effect_rows(self, workspace_id, task_id, request_id):
        with self._connect() as conn:
            jobs = conn.execute("SELECT 1 FROM task_events WHERE workspace_id=? AND task_id=? "
                "AND event_type='task_media_submitted' AND json_extract(payload_json,'$.arguments._typed_source.request_id')=? LIMIT 1",
                (workspace_id, task_id, request_id)).fetchone()
            proposals = conn.execute("SELECT 1 FROM edit_intents WHERE workspace_id=? AND task_id=? "
                "AND json_extract(constraints_json,'$.request_source.request_id')=? LIMIT 1",
                (workspace_id, task_id, request_id)).fetchone()
        return jobs, proposals


    def assistant_script_tool_projection_rows(self):
        with self._connect() as conn:
            return conn.execute(
                "SELECT e.* FROM task_events e JOIN job_runs j ON j.workspace_id=e.workspace_id "
                "AND j.id=json_extract(e.payload_json,'$.registration_id') "
                "WHERE e.event_type='assistant_script_tool_located' AND j.kind='media_script_tool_registration' "
                "AND j.status='succeeded' AND NOT EXISTS (SELECT 1 FROM task_events done "
                "WHERE done.id='event_assistant_script_tool_'||e.id) ORDER BY e.created_at LIMIT 32",
            ).fetchall()

    def goal_output_provenance_rows(self, workspace_id, task_id, request_id, conversation_id, member_id, media_kind,
                                    *, base_version_id, input_id=None, input_turn_id=None):
        with self._connect() as conn:
            rendered = conn.execute("SELECT owner_id,state FROM device_work_requests WHERE workspace_id=? AND id=?",
                (workspace_id, request_id)).fetchone()
            pending = conn.execute("SELECT e.payload_json FROM job_runs j JOIN task_events e "
                "ON e.workspace_id=j.workspace_id AND e.id='event_' || j.id || '_start' "
                "WHERE j.workspace_id=? AND j.task_id=? AND j.kind=? AND j.status IN ('queued','running','interrupted') "
                "AND json_extract(e.payload_json,'$.arguments._typed_source.conversation_id')=? "
                "AND json_extract(e.payload_json,'$.arguments._typed_source.member_id')=?",
                (workspace_id, task_id, media_kind, conversation_id, member_id)).fetchall()
            unknown = conn.execute("SELECT payload_json FROM task_events WHERE workspace_id=? AND task_id=? "
                "AND event_type='assistant_edit_request_located' AND json_extract(payload_json,'$.source.conversation_id')=? "
                "AND json_extract(payload_json,'$.source.member_id')=? "
                "AND json_extract(payload_json,'$.locator.status') IN ('unknown','result_unknown')",
                (workspace_id, task_id, conversation_id, member_id)).fetchall()
        def locators():
            # Stream candidates until the conversation owner proves a matching
            # goal. Reusing one Job must not select its first, older instruction.
            with self._connect() as conn:
                yield from conn.execute("SELECT payload_json FROM task_events WHERE workspace_id=? AND task_id=? "
                    "AND event_type='assistant_execution_located' AND job_id=? "
                    "AND json_extract(payload_json,'$.source.expected_timeline_version_id') IS ? "
                    "AND json_extract(payload_json,'$.source.conversation_id')=? AND json_extract(payload_json,'$.source.member_id')=? "
                    "AND json_extract(payload_json,'$.source.input_id') IS ? AND json_extract(payload_json,'$.source.input_turn_id') IS ? "
                    "ORDER BY rowid DESC",
                    (workspace_id, task_id, rendered['owner_id'] if rendered else None, base_version_id,
                     conversation_id, member_id, input_id, input_turn_id))
        return rendered, locators(), pending, unknown

    def task_budget_evidence_rows(self, workspace_id, task_id, *, connection=None):
        with nullcontext(connection) if connection is not None else self._connect() as conn:
            self._require_creation_task(conn, workspace_id, task_id)
            jobs = conn.execute('SELECT id,attempt FROM job_runs WHERE workspace_id=? AND task_id=?',
                (workspace_id, task_id)).fetchall()
            rows = conn.execute("SELECT job_id,payload_json FROM task_events WHERE workspace_id=? AND task_id=? "
                "AND event_type IN ('creation_narration_unit_settled','task_execution_unit_settled')",
                (workspace_id, task_id)).fetchall()
            grants = conn.execute("SELECT DISTINCT r.id,r.last_grant_generation,e.permit_generation FROM device_work_requests r "
                "JOIN job_runs j ON j.workspace_id=r.workspace_id AND j.id=r.owner_id "
                "LEFT JOIN device_request_events e ON e.request_id=r.id "
                "WHERE j.workspace_id=? AND j.task_id=? AND (r.last_grant_generation IS NOT NULL OR e.permit_generation IS NOT NULL)",
                (workspace_id, task_id)).fetchall()
            active_rows = conn.execute("SELECT s.payload_json FROM task_events s WHERE s.workspace_id=? AND s.task_id=? "
                "AND s.event_type IN ('creation_narration_unit_started','task_execution_unit_started') AND NOT EXISTS "
                "(SELECT 1 FROM task_events e WHERE e.workspace_id=s.workspace_id AND e.task_id=s.task_id "
                "AND e.event_type IN ('creation_narration_unit_settled','task_execution_unit_settled') "
                "AND json_extract(e.payload_json,'$.usage_id')=json_extract(s.payload_json,'$.usage_id')) LIMIT 32",
                (workspace_id, task_id)).fetchall()
            waiting = conn.execute("SELECT r.id,r.owner_id,r.state,r.wait_reason,r.last_failure_reason FROM device_work_requests r "
                "JOIN job_runs j ON j.workspace_id=r.workspace_id AND j.id=r.owner_id WHERE j.workspace_id=? AND j.task_id=? "
                "AND r.state IN ('waiting','blocked','granted','yield_requested','failed') ORDER BY r.updated_at DESC LIMIT 1",
                (workspace_id, task_id)).fetchone()
        return {'jobs': [dict(row) for row in jobs], 'settled': [dict(row) for row in rows],
            'grants': [dict(row) for row in grants], 'in_flight': [dict(row) for row in active_rows],
            'waiting': dict(waiting) if waiting is not None else None}
