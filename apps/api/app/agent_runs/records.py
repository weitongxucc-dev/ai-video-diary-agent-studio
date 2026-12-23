"""SQLite persistence for AgentRun facts and its append-only event stream."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from datetime import datetime
import json
import sqlite3

from app.persistence_json import _json_object
from app.models import utc_now

from .contracts import (
    AgentRun,
    AgentRunEvent,
    LEGACY_RUN_STATES,
    AgentStep,
    DecisionRequest,
    RunAttempt,
    ToolReceipt,
    validate_agent_run,
    validate_agent_run_event,
    validate_agent_step,
    validate_decision_request,
    validate_run_attempt,
    validate_tool_receipt,
    _UNSET,
)


def _same_or_conflict(existing: object, requested: object, *, label: str) -> object:
    if existing != requested:
        raise ValueError(f"{label} 已存在，且领域字段不一致")
    return existing


def _decode_object(value: str | None) -> dict[str, object] | None:
    if value is None:
        return None
    decoded = json.loads(value)
    if not isinstance(decoded, dict):
        raise ValueError("持久化 JSON 对象无效")
    return decoded


def _decode_required_object(value: str) -> dict[str, object]:
    decoded = _decode_object(value)
    if decoded is None:
        raise ValueError("持久化 JSON 对象不能为空")
    return decoded


def _decode_string_list(value: str) -> list[str]:
    decoded = json.loads(value)
    if not isinstance(decoded, list) or not all(isinstance(item, str) for item in decoded):
        raise ValueError("持久化引用列表无效")
    return decoded


def _dt(value: object) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("持久化时间无效")
    return datetime.fromisoformat(value)


def _required_dt(value: object) -> datetime:
    result = _dt(value)
    if result is None:
        raise ValueError("持久化时间不能为空")
    return result


def _bool(value: object) -> bool:
    return bool(int(value))


class AgentRunRecordStore:
    """Persistence boundary for the AgentRun aggregate.

    The store owns writes to the six AgentRun tables and the append-only event
    table. Existing JobRun, TaskEvent and AutomationRun records remain owned by
    their original stores and are referenced by ID here.
    """

    def __init__(self, connection_factory: Callable[[], sqlite3.Connection]):
        self._connect = connection_factory

    @contextmanager
    def transaction(self):
        """Open one AgentRun write transaction for an adapter boundary.

        Runtime adapters use this when a state transition and its envelope must
        be committed together. The aggregate store remains the owner of all
        AgentRun table writes.
        """
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            yield connection

    # ------------------------------------------------------------------
    # AgentRun
    # ------------------------------------------------------------------
    def create_agent_run(
        self, run: AgentRun, *, connection: sqlite3.Connection | None = None
    ) -> AgentRun:
        validate_agent_run(run)
        if connection is None:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                self.create_agent_run(run, connection=conn)
            return self.get_agent_run(run.workspace_id, run.id)
        existing = connection.execute(
            "SELECT * FROM agent_runs WHERE workspace_id=? AND id=?",
            (run.workspace_id, run.id),
        ).fetchone()
        if existing is None:
            existing = connection.execute(
                "SELECT * FROM agent_runs WHERE workspace_id=? AND idempotency_key=?",
                (run.workspace_id, run.idempotency_key),
            ).fetchone()
        if existing is not None:
            return _same_or_conflict(
                self.agent_run_from_row(existing), run, label="AgentRun"
            )  # type: ignore[return-value]
        if run.parent_run_id is not None:
            if run.parent_run_id == run.id:
                raise ValueError("AgentRun 不能把自己作为父运行")
            parent = connection.execute(
                "SELECT id FROM agent_runs WHERE workspace_id=? AND id=?",
                (run.workspace_id, run.parent_run_id),
            ).fetchone()
            if parent is None:
                raise KeyError(run.parent_run_id)
        try:
            connection.execute(
                """
                INSERT INTO agent_runs (
                    id, workspace_id, kind, source, title, goal_summary, state, stage,
                    progress, needs_user_action, waiting_reason, conversation_id,
                    automation_id, automation_run_id, creation_request_id, creation_task_id,
                    parent_run_id, idempotency_key, authorization_ref, current_attempt_id,
                    current_step_id, current_job_id, current_device_request_id, current_timeline_version_id,
                    decision_request_id, input_refs_json, output_refs_json, failure_json,
                    unknown_result_json, trace_group_id, created_by, created_at, started_at,
                    finished_at, updated_at, revision
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                          ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                self._agent_run_values(run),
            )
        except sqlite3.IntegrityError as exc:
            raced = connection.execute(
                "SELECT * FROM agent_runs WHERE workspace_id=? AND idempotency_key=?",
                (run.workspace_id, run.idempotency_key),
            ).fetchone()
            if raced is not None:
                return _same_or_conflict(
                    self.agent_run_from_row(raced), run, label="AgentRun"
                )  # type: ignore[return-value]
            raise ValueError("AgentRun ID 或幂等键已存在") from exc
        return run

    def get_agent_run(
        self, workspace_id: str, run_id: str, *, connection: sqlite3.Connection | None = None
    ) -> AgentRun:
        with self._connection(connection) as conn:
            row = conn.execute(
                "SELECT * FROM agent_runs WHERE workspace_id=? AND id=?",
                (workspace_id, run_id),
            ).fetchone()
        if row is None:
            raise KeyError(run_id)
        return self.agent_run_from_row(row)

    def get_agent_run_by_idempotency_key(
        self, workspace_id: str, idempotency_key: str, *, connection: sqlite3.Connection | None = None
    ) -> AgentRun | None:
        with self._connection(connection) as conn:
            row = conn.execute(
                "SELECT * FROM agent_runs WHERE workspace_id=? AND idempotency_key=?",
                (workspace_id, idempotency_key),
            ).fetchone()
        return self.agent_run_from_row(row) if row is not None else None

    def find_agent_run_by_idempotency_key(
        self, idempotency_key: str, *, connection: sqlite3.Connection | None = None
    ) -> AgentRun | None:
        """Read a run by a globally unique adapter key during reconciliation."""
        with self._connection(connection) as conn:
            row = conn.execute(
                "SELECT * FROM agent_runs WHERE idempotency_key=?",
                (idempotency_key,),
            ).fetchone()
        return self.agent_run_from_row(row) if row is not None else None

    def list_agent_runs(
        self,
        workspace_id: str,
        *,
        state: str | None = None,
        limit: int | None = None,
        connection: sqlite3.Connection | None = None,
    ) -> list[AgentRun]:
        if limit is not None and (not isinstance(limit, int) or limit < 1):
            raise ValueError("limit 必须是正整数")
        with self._connection(connection) as conn:
            query = "SELECT * FROM agent_runs WHERE workspace_id=?"
            params: list[object] = [workspace_id]
            if state is not None:
                compatible = [state, *(old for old, new in LEGACY_RUN_STATES.items() if new == state)]
                query += " AND state IN (" + ", ".join("?" for _ in compatible) + ")"
                params.extend(compatible)
            query += " ORDER BY updated_at DESC, id DESC"
            if limit is not None:
                query += " LIMIT ?"
                params.append(limit)
            rows = conn.execute(query, params).fetchall()
        return [self.agent_run_from_row(row) for row in rows]

    def transition_agent_run(
        self,
        workspace_id: str,
        run_id: str,
        state: str,
        *,
        stage: str | None = None,
        progress: int | None = None,
        waiting_reason: str | None | object = _UNSET,
        failure: dict[str, object] | None | object = _UNSET,
        unknown_result: dict[str, object] | None | object = _UNSET,
        needs_user_action: bool | None = None,
        now: datetime | None = None,
        expected_revision: int | None = None,
        connection: sqlite3.Connection | None = None,
    ) -> AgentRun:
        if connection is None:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                self.transition_agent_run(
                    workspace_id,
                    run_id,
                    state,
                    stage=stage,
                    progress=progress,
                    waiting_reason=waiting_reason,
                    failure=failure,
                    unknown_result=unknown_result,
                    needs_user_action=needs_user_action,
                    now=now,
                    expected_revision=expected_revision,
                    connection=conn,
                )
            return self.get_agent_run(workspace_id, run_id)
        current = self.get_agent_run(workspace_id, run_id, connection=connection)
        if expected_revision is not None and current.revision != expected_revision:
            raise ValueError("AgentRun 已被其他写入更新")
        next_run = current.transition(
            state,  # type: ignore[arg-type]
            stage=stage,
            progress=progress,
            waiting_reason=waiting_reason,
            failure=failure,
            unknown_result=unknown_result,
            needs_user_action=needs_user_action,
            now=now,
        )
        updated = connection.execute(
            """
            UPDATE agent_runs SET
                task_run_schema=2, state=?, stage=?, progress=?, needs_user_action=?, waiting_reason=?,
                failure_json=?, unknown_result_json=?, started_at=?, finished_at=?,
                updated_at=?, revision=?
            WHERE workspace_id=? AND id=? AND revision=?
            """,
            (
                next_run.state,
                next_run.stage,
                next_run.progress,
                int(next_run.needs_user_action),
                next_run.waiting_reason,
                _encode_optional_object(next_run.failure),
                _encode_optional_object(next_run.unknown_result),
                _encode_optional_dt(next_run.started_at),
                _encode_optional_dt(next_run.finished_at),
                next_run.updated_at.isoformat(),
                next_run.revision,
                workspace_id,
                run_id,
                current.revision,
            ),
        ).rowcount
        if updated != 1:
            raise ValueError("AgentRun 已被其他写入更新")
        return next_run

    def update_agent_run_links(
        self,
        workspace_id: str,
        run_id: str,
        *,
        current_attempt_id: str | None | object = _UNSET,
        current_step_id: str | None | object = _UNSET,
        current_job_id: str | None | object = _UNSET,
        current_device_request_id: str | None | object = _UNSET,
        current_timeline_version_id: str | None | object = _UNSET,
        decision_request_id: str | None | object = _UNSET,
        input_refs: list[str] | object = _UNSET,
        output_refs: list[str] | object = _UNSET,
        expected_revision: int | None = None,
        connection: sqlite3.Connection | None = None,
    ) -> AgentRun:
        """Update only durable references owned by the AgentRun aggregate."""
        if connection is None:
            with self.transaction() as conn:
                self.update_agent_run_links(
                    workspace_id,
                    run_id,
                    current_attempt_id=current_attempt_id,
                    current_step_id=current_step_id,
                    current_job_id=current_job_id,
                    current_device_request_id=current_device_request_id,
                    current_timeline_version_id=current_timeline_version_id,
                    decision_request_id=decision_request_id,
                    input_refs=input_refs,
                    output_refs=output_refs,
                    expected_revision=expected_revision,
                    connection=conn,
                )
            return self.get_agent_run(workspace_id, run_id)
        current = self.get_agent_run(workspace_id, run_id, connection=connection)
        if expected_revision is not None and current.revision != expected_revision:
            raise ValueError("AgentRun 已被其他写入更新")
        values = {
            "current_attempt_id": current.current_attempt_id if current_attempt_id is _UNSET else current_attempt_id,
            "current_step_id": current.current_step_id if current_step_id is _UNSET else current_step_id,
            "current_job_id": current.current_job_id if current_job_id is _UNSET else current_job_id,
            "current_device_request_id": (
                current.current_device_request_id
                if current_device_request_id is _UNSET
                else current_device_request_id
            ),
            "current_timeline_version_id": (
                current.current_timeline_version_id
                if current_timeline_version_id is _UNSET
                else current_timeline_version_id
            ),
            "decision_request_id": current.decision_request_id if decision_request_id is _UNSET else decision_request_id,
            "input_refs": current.input_refs if input_refs is _UNSET else input_refs,
            "output_refs": current.output_refs if output_refs is _UNSET else output_refs,
        }
        next_run = replace(current, **values, updated_at=utc_now(), revision=current.revision + 1)
        validate_agent_run(next_run)
        changed = connection.execute(
            """
            UPDATE agent_runs SET current_attempt_id=?, current_step_id=?, current_job_id=?,
                current_device_request_id=?, current_timeline_version_id=?, decision_request_id=?, input_refs_json=?,
                output_refs_json=?, updated_at=?, revision=?
            WHERE workspace_id=? AND id=? AND revision=?
            """,
            (
                next_run.current_attempt_id,
                next_run.current_step_id,
                next_run.current_job_id,
                next_run.current_device_request_id,
                next_run.current_timeline_version_id,
                next_run.decision_request_id,
                _json_object(next_run.input_refs),
                _json_object(next_run.output_refs),
                next_run.updated_at.isoformat(),
                next_run.revision,
                workspace_id,
                run_id,
                current.revision,
            ),
        ).rowcount
        if changed != 1:
            raise ValueError("AgentRun 已被其他写入更新")
        return next_run

    # ------------------------------------------------------------------
    # Attempts, steps, receipts and decisions
    # ------------------------------------------------------------------
    def create_run_attempt(
        self, attempt: RunAttempt, *, connection: sqlite3.Connection | None = None
    ) -> RunAttempt:
        validate_run_attempt(attempt)
        if connection is None:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                self.create_run_attempt(attempt, connection=conn)
            return self.get_run_attempt(attempt.workspace_id, attempt.id)
        run = self.get_agent_run(attempt.workspace_id, attempt.run_id, connection=connection)
        if attempt.parent_attempt_id is not None:
            if attempt.parent_attempt_id == attempt.id:
                raise ValueError("RunAttempt 不能把自己作为父尝试")
            parent = self.get_run_attempt(attempt.workspace_id, attempt.parent_attempt_id, connection=connection)
            if parent.run_id != run.id:
                raise ValueError("父执行尝试不属于当前 AgentRun")
        existing = connection.execute(
            "SELECT * FROM agent_run_attempts WHERE workspace_id=? AND id=?",
            (attempt.workspace_id, attempt.id),
        ).fetchone()
        if existing is None:
            existing = connection.execute(
                "SELECT * FROM agent_run_attempts WHERE workspace_id=? AND run_id=? AND attempt_number=?",
                (attempt.workspace_id, attempt.run_id, attempt.attempt_number),
            ).fetchone()
        if existing is not None:
            return _same_or_conflict(
                self.run_attempt_from_row(existing), attempt, label="RunAttempt"
            )  # type: ignore[return-value]
        try:
            connection.execute(
                """
                INSERT INTO agent_run_attempts (
                    id, workspace_id, run_id, attempt_number, parent_attempt_id, trace_id,
                    status, executor_kind, runtime_version, input_digest, output_digest,
                    resume_from_event_id, checkpoint_ref, current_step_id, last_heartbeat_at,
                    usage_json, failure_json, created_at, started_at, finished_at,
                    updated_at, revision
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                self._run_attempt_values(attempt),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError("RunAttempt ID 或编号已存在") from exc
        return attempt

    def get_run_attempt(
        self, workspace_id: str, attempt_id: str, *, connection: sqlite3.Connection | None = None
    ) -> RunAttempt:
        with self._connection(connection) as conn:
            row = conn.execute(
                "SELECT * FROM agent_run_attempts WHERE workspace_id=? AND id=?",
                (workspace_id, attempt_id),
            ).fetchone()
        if row is None:
            raise KeyError(attempt_id)
        return self.run_attempt_from_row(row)

    def list_run_attempts(
        self, workspace_id: str, run_id: str, *, connection: sqlite3.Connection | None = None
    ) -> list[RunAttempt]:
        with self._connection(connection) as conn:
            rows = conn.execute(
                "SELECT * FROM agent_run_attempts WHERE workspace_id=? AND run_id=? ORDER BY attempt_number ASC",
                (workspace_id, run_id),
            ).fetchall()
        return [self.run_attempt_from_row(row) for row in rows]

    def transition_run_attempt(
        self,
        workspace_id: str,
        attempt_id: str,
        status: str,
        *,
        current_step_id: str | None | object = _UNSET,
        output_digest: str | None | object = _UNSET,
        usage: dict[str, object] | None | object = _UNSET,
        failure: dict[str, object] | None | object = _UNSET,
        now: datetime | None = None,
        expected_revision: int | None = None,
        connection: sqlite3.Connection | None = None,
    ) -> RunAttempt:
        allowed = {
            "created": {"running", "failed", "cancelled", "interrupted", "unknown"},
            "running": {"waiting", "succeeded", "failed", "cancelled", "interrupted", "unknown"},
            "waiting": {"running", "succeeded", "failed", "cancelled", "interrupted", "unknown"},
            "interrupted": {"running", "failed", "cancelled", "unknown"},
            "unknown": {"running", "succeeded", "failed", "cancelled"},
            "succeeded": set(),
            "failed": set(),
            "cancelled": set(),
        }
        if status not in allowed:
            raise ValueError(f"未知执行尝试状态 {status}")
        if connection is None:
            with self.transaction() as conn:
                self.transition_run_attempt(
                    workspace_id,
                    attempt_id,
                    status,
                    current_step_id=current_step_id,
                    output_digest=output_digest,
                    usage=usage,
                    failure=failure,
                    now=now,
                    expected_revision=expected_revision,
                    connection=conn,
                )
            return self.get_run_attempt(workspace_id, attempt_id)
        current = self.get_run_attempt(workspace_id, attempt_id, connection=connection)
        if expected_revision is not None and current.revision != expected_revision:
            raise ValueError("RunAttempt 已被其他写入更新")
        if status == current.status:
            # A live attempt can receive facts without changing its state,
            # such as provider usage, output digest, or the current step.
            # Preserve the state while still advancing the optimistic
            # revision so those facts are durable and replay-safe.
            if all(
                value is _UNSET
                for value in (current_step_id, output_digest, usage, failure)
            ):
                return current
            now = now or utc_now()
            next_attempt = replace(
                current,
                current_step_id=current.current_step_id if current_step_id is _UNSET else current_step_id,
                output_digest=current.output_digest if output_digest is _UNSET else output_digest,
                usage=current.usage if usage is _UNSET else usage,
                failure=current.failure if failure is _UNSET else failure,
                last_heartbeat_at=now,
                updated_at=now,
                revision=current.revision + 1,
            )
            validate_run_attempt(next_attempt)
            changed = connection.execute(
                """
                UPDATE agent_run_attempts SET current_step_id=?, output_digest=?,
                    last_heartbeat_at=?, usage_json=?, failure_json=?, updated_at=?, revision=?
                WHERE workspace_id=? AND id=? AND revision=?
                """,
                (
                    next_attempt.current_step_id,
                    next_attempt.output_digest,
                    _encode_optional_dt(next_attempt.last_heartbeat_at),
                    _encode_optional_object(next_attempt.usage),
                    _encode_optional_object(next_attempt.failure),
                    next_attempt.updated_at.isoformat(),
                    next_attempt.revision,
                    workspace_id,
                    attempt_id,
                    current.revision,
                ),
            ).rowcount
            if changed != 1:
                raise ValueError("RunAttempt 已被其他写入更新")
            return next_attempt
        if status not in allowed[current.status]:
            raise ValueError(f"RunAttempt 不能从 {current.status} 转为 {status}")
        now = now or utc_now()
        next_attempt = replace(
            current,
            status=status,
            current_step_id=current.current_step_id if current_step_id is _UNSET else current_step_id,
            output_digest=current.output_digest if output_digest is _UNSET else output_digest,
            usage=current.usage if usage is _UNSET else usage,
            failure=current.failure if failure is _UNSET else failure,
            started_at=current.started_at or (now if status in {"running", "waiting"} else None),
            finished_at=now if status in {"succeeded", "failed", "cancelled"} else None,
            last_heartbeat_at=now,
            updated_at=now,
            revision=current.revision + 1,
        )
        validate_run_attempt(next_attempt)
        changed = connection.execute(
            """
            UPDATE agent_run_attempts SET current_step_id=?, status=?, output_digest=?,
                last_heartbeat_at=?, usage_json=?, failure_json=?, started_at=?,
                finished_at=?, updated_at=?, revision=?
            WHERE workspace_id=? AND id=? AND revision=?
            """,
            (
                next_attempt.current_step_id,
                next_attempt.status,
                next_attempt.output_digest,
                _encode_optional_dt(next_attempt.last_heartbeat_at),
                _encode_optional_object(next_attempt.usage),
                _encode_optional_object(next_attempt.failure),
                _encode_optional_dt(next_attempt.started_at),
                _encode_optional_dt(next_attempt.finished_at),
                next_attempt.updated_at.isoformat(),
                next_attempt.revision,
                workspace_id,
                attempt_id,
                current.revision,
            ),
        ).rowcount
        if changed != 1:
            raise ValueError("RunAttempt 已被其他写入更新")
        return next_attempt

    def create_agent_step(
        self, step: AgentStep, *, connection: sqlite3.Connection | None = None
    ) -> AgentStep:
        validate_agent_step(step)
        if connection is None:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                self.create_agent_step(step, connection=conn)
            return self.get_agent_step(self._workspace_for_step(step), step.id)
        workspace_id = self._workspace_for_attempt(step.attempt_id, connection)
        attempt = self.get_run_attempt(workspace_id, step.attempt_id, connection=connection)
        if attempt.run_id != step.run_id:
            raise ValueError("步骤不属于当前 AgentRun")
        if step.parent_step_id is not None:
            if step.parent_step_id == step.id:
                raise ValueError("AgentStep 不能把自己作为父步骤")
            parent = self.get_agent_step(attempt.workspace_id, step.parent_step_id, connection=connection)
            if parent.attempt_id != step.attempt_id:
                raise ValueError("父步骤不属于当前执行尝试")
        existing = connection.execute(
            "SELECT * FROM agent_steps WHERE workspace_id=? AND id=?",
            (attempt.workspace_id, step.id),
        ).fetchone()
        if existing is None:
            existing = connection.execute(
                "SELECT * FROM agent_steps WHERE workspace_id=? AND attempt_id=? AND sequence=?",
                (attempt.workspace_id, step.attempt_id, step.sequence),
            ).fetchone()
        if existing is not None:
            return _same_or_conflict(
                self.agent_step_from_row(existing), step, label="AgentStep"
            )  # type: ignore[return-value]
        connection.execute(
            """
            INSERT INTO agent_steps (
                id, workspace_id, run_id, attempt_id, parent_step_id, sequence, kind,
                title, status, progress, summary_json, input_refs_json, output_refs_json,
                tool_receipt_id, job_id, decision_request_id, creation_task_id,
                timeline_version_id, retry_of_step_id, child_count, error_json, started_at,
                finished_at, duration_ms, created_at, updated_at, revision
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            self._agent_step_values(step, attempt.workspace_id),
        )
        return step

    def get_agent_step(
        self,
        workspace_id: str,
        step_id: str,
        *,
        connection: sqlite3.Connection | None = None,
    ) -> AgentStep:
        with self._connection(connection) as conn:
            row = conn.execute(
                "SELECT * FROM agent_steps WHERE workspace_id=? AND id=?",
                (workspace_id, step_id),
            ).fetchone()
        if row is None:
            raise KeyError(step_id)
        return self.agent_step_from_row(row)

    def list_agent_steps(
        self, workspace_id: str, attempt_id: str, *, connection: sqlite3.Connection | None = None
    ) -> list[AgentStep]:
        with self._connection(connection) as conn:
            rows = conn.execute(
                "SELECT * FROM agent_steps WHERE workspace_id=? AND attempt_id=? ORDER BY sequence ASC, id ASC",
                (workspace_id, attempt_id),
            ).fetchall()
        return [self.agent_step_from_row(row) for row in rows]

    def transition_agent_step(
        self,
        workspace_id: str,
        step_id: str,
        status: str,
        *,
        progress: int | None = None,
        summary: dict[str, object] | None | object = _UNSET,
        output_refs: list[str] | object = _UNSET,
        error: dict[str, object] | None | object = _UNSET,
        tool_receipt_id: str | None | object = _UNSET,
        job_id: str | None | object = _UNSET,
        timeline_version_id: str | None | object = _UNSET,
        now: datetime | None = None,
        duration_ms: int | None | object = _UNSET,
        expected_revision: int | None = None,
        connection: sqlite3.Connection | None = None,
    ) -> AgentStep:
        allowed = {
            "pending": {"running", "waiting", "succeeded", "failed", "skipped", "unknown"},
            "running": {"waiting", "succeeded", "failed", "skipped", "unknown"},
            "waiting": {"running", "succeeded", "failed", "skipped", "unknown"},
            "unknown": {"running", "succeeded", "failed", "unknown"},
            "succeeded": set(), "failed": set(), "skipped": set(),
        }
        if status not in allowed:
            raise ValueError(f"未知步骤状态 {status}")
        if connection is None:
            with self.transaction() as conn:
                self.transition_agent_step(
                    workspace_id,
                    step_id,
                    status,
                    progress=progress,
                    summary=summary,
                    output_refs=output_refs,
                    error=error,
                    tool_receipt_id=tool_receipt_id,
                    job_id=job_id,
                    timeline_version_id=timeline_version_id,
                    now=now,
                    duration_ms=duration_ms,
                    expected_revision=expected_revision,
                    connection=conn,
                )
            return self.get_agent_step(workspace_id, step_id)
        current = self.get_agent_step(workspace_id, step_id, connection=connection)
        if expected_revision is not None and current.revision != expected_revision:
            raise ValueError("AgentStep 已被其他写入更新")
        if status == current.status:
            return current
        if status not in allowed[current.status]:
            raise ValueError(f"AgentStep 不能从 {current.status} 转为 {status}")
        now = now or utc_now()
        next_step = replace(
            current,
            status=status,
            progress=current.progress if progress is None else progress,
            summary=current.summary if summary is _UNSET else summary,
            output_refs=current.output_refs if output_refs is _UNSET else output_refs,
            error=current.error if error is _UNSET else error,
            tool_receipt_id=current.tool_receipt_id if tool_receipt_id is _UNSET else tool_receipt_id,
            job_id=current.job_id if job_id is _UNSET else job_id,
            timeline_version_id=current.timeline_version_id if timeline_version_id is _UNSET else timeline_version_id,
            started_at=current.started_at or (now if status in {"running", "waiting"} else None),
            finished_at=now if status in {"succeeded", "failed", "skipped"} else None,
            duration_ms=current.duration_ms if duration_ms is _UNSET else duration_ms,
            updated_at=now,
            revision=current.revision + 1,
        )
        validate_agent_step(next_step)
        changed = connection.execute(
            """
            UPDATE agent_steps SET status=?, progress=?, summary_json=?, output_refs_json=?,
                tool_receipt_id=?, job_id=?, timeline_version_id=?, error_json=?,
                started_at=?, finished_at=?, duration_ms=?, updated_at=?, revision=?
            WHERE workspace_id=? AND id=? AND revision=?
            """,
            (
                next_step.status,
                next_step.progress,
                _json_object(next_step.summary),
                _json_object(next_step.output_refs),
                next_step.tool_receipt_id,
                next_step.job_id,
                next_step.timeline_version_id,
                _encode_optional_object(next_step.error),
                _encode_optional_dt(next_step.started_at),
                _encode_optional_dt(next_step.finished_at),
                next_step.duration_ms,
                next_step.updated_at.isoformat(),
                next_step.revision,
                workspace_id,
                step_id,
                current.revision,
            ),
        ).rowcount
        if changed != 1:
            raise ValueError("AgentStep 已被其他写入更新")
        return next_step

    def create_tool_receipt(
        self, receipt: ToolReceipt, *, connection: sqlite3.Connection | None = None
    ) -> ToolReceipt:
        validate_tool_receipt(receipt)
        if connection is None:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                self.create_tool_receipt(receipt, connection=conn)
            return self.get_tool_receipt(self._workspace_for_step_id(receipt.step_id), receipt.id)
        step = self._require_step_for_child(receipt.step_id, connection)
        if step.run_id != receipt.run_id or step.attempt_id != receipt.attempt_id:
            raise ValueError("工具回执不属于当前步骤")
        existing = connection.execute(
            "SELECT * FROM agent_tool_receipts WHERE workspace_id=? AND id=?",
            (step_workspace := self._workspace_for_step_id(receipt.step_id, connection=connection), receipt.id),
        ).fetchone()
        if existing is None:
            existing = connection.execute(
                "SELECT * FROM agent_tool_receipts WHERE workspace_id=? AND idempotency_key=?",
                (step_workspace, receipt.idempotency_key),
            ).fetchone()
        if existing is None:
            existing = connection.execute(
                "SELECT * FROM agent_tool_receipts WHERE workspace_id=? AND invocation_id=?",
                (step_workspace, receipt.invocation_id),
            ).fetchone()
        if existing is not None:
            return _same_or_conflict(
                self.tool_receipt_from_row(existing), receipt, label="ToolReceipt"
            )  # type: ignore[return-value]
        connection.execute(
            """
            INSERT INTO agent_tool_receipts (
                id, workspace_id, run_id, attempt_id, step_id, invocation_id, tool_name,
                tool_version, capability_id, request_digest, input_summary_json,
                input_refs_json, status, effect, output_summary_json, output_refs_json,
                business_refs_json, started_at, finished_at, duration_ms, retry_count,
                failure_reason, impact, repair_action, permission_scope_json,
                idempotency_key, created_at, revision
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            self._tool_receipt_values(receipt, step_workspace),
        )
        return receipt

    def get_tool_receipt(
        self, workspace_id: str, receipt_id: str, *, connection: sqlite3.Connection | None = None
    ) -> ToolReceipt:
        with self._connection(connection) as conn:
            row = conn.execute(
                "SELECT * FROM agent_tool_receipts WHERE workspace_id=? AND id=?",
                (workspace_id, receipt_id),
            ).fetchone()
        if row is None:
            raise KeyError(receipt_id)
        return self.tool_receipt_from_row(row)

    def update_tool_receipt(
        self,
        workspace_id: str,
        receipt_id: str,
        *,
        status: str | None = None,
        effect: str | None = None,
        output_summary: dict[str, object] | None | object = _UNSET,
        output_refs: list[str] | object = _UNSET,
        business_refs: list[str] | object = _UNSET,
        finished_at: datetime | None | object = _UNSET,
        duration_ms: int | None | object = _UNSET,
        failure_reason: str | None | object = _UNSET,
        impact: str | None | object = _UNSET,
        repair_action: str | None | object = _UNSET,
        expected_revision: int | None = None,
        connection: sqlite3.Connection | None = None,
    ) -> ToolReceipt:
        if connection is None:
            with self.transaction() as conn:
                self.update_tool_receipt(
                    workspace_id,
                    receipt_id,
                    status=status,
                    effect=effect,
                    output_summary=output_summary,
                    output_refs=output_refs,
                    business_refs=business_refs,
                    finished_at=finished_at,
                    duration_ms=duration_ms,
                    failure_reason=failure_reason,
                    impact=impact,
                    repair_action=repair_action,
                    expected_revision=expected_revision,
                    connection=conn,
                )
            return self.get_tool_receipt(workspace_id, receipt_id)
        current = self.get_tool_receipt(workspace_id, receipt_id, connection=connection)
        if expected_revision is not None and current.revision != expected_revision:
            raise ValueError("ToolReceipt 已被其他写入更新")
        next_receipt = replace(
            current,
            status=current.status if status is None else status,
            effect=current.effect if effect is None else effect,
            output_summary=current.output_summary if output_summary is _UNSET else output_summary,
            output_refs=current.output_refs if output_refs is _UNSET else output_refs,
            business_refs=current.business_refs if business_refs is _UNSET else business_refs,
            finished_at=current.finished_at if finished_at is _UNSET else finished_at,
            duration_ms=current.duration_ms if duration_ms is _UNSET else duration_ms,
            failure_reason=current.failure_reason if failure_reason is _UNSET else failure_reason,
            impact=current.impact if impact is _UNSET else impact,
            repair_action=current.repair_action if repair_action is _UNSET else repair_action,
            revision=current.revision + 1,
        )
        validate_tool_receipt(next_receipt)
        changed = connection.execute(
            """
            UPDATE agent_tool_receipts SET status=?, effect=?, output_summary_json=?,
                output_refs_json=?, business_refs_json=?, finished_at=?, duration_ms=?,
                failure_reason=?, impact=?, repair_action=?, revision=?
            WHERE workspace_id=? AND id=? AND revision=?
            """,
            (
                next_receipt.status,
                next_receipt.effect,
                _json_object(next_receipt.output_summary),
                _json_object(next_receipt.output_refs),
                _json_object(next_receipt.business_refs),
                _encode_optional_dt(next_receipt.finished_at),
                next_receipt.duration_ms,
                next_receipt.failure_reason,
                next_receipt.impact,
                next_receipt.repair_action,
                next_receipt.revision,
                workspace_id,
                receipt_id,
                current.revision,
            ),
        ).rowcount
        if changed != 1:
            raise ValueError("ToolReceipt 已被其他写入更新")
        return next_receipt

    def create_decision_request(
        self, request: DecisionRequest, *, connection: sqlite3.Connection | None = None
    ) -> DecisionRequest:
        validate_decision_request(request)
        if connection is None:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                self.create_decision_request(request, connection=conn)
            return self.get_decision_request(request.workspace_id, request.id)
        step = self.get_agent_step(request.workspace_id, request.step_id, connection=connection)
        if (step.run_id, step.attempt_id) != (request.run_id, request.attempt_id):
            raise ValueError("决定请求不属于当前步骤")
        existing = connection.execute(
            "SELECT * FROM agent_decision_requests WHERE workspace_id=? AND id=?",
            (request.workspace_id, request.id),
        ).fetchone()
        if existing is not None:
            return _same_or_conflict(
                self.decision_request_from_row(existing), request, label="DecisionRequest"
            )  # type: ignore[return-value]
        connection.execute(
            """
            INSERT INTO agent_decision_requests (
                id, workspace_id, run_id, attempt_id, step_id, kind, title, question,
                context_summary_json, target_refs_json, impact_summary_json, options_json,
                default_option_id, status, response_json, requested_by,
                required_authority, blocking, expires_at, created_at, updated_at, revision
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            self._decision_request_values(request),
        )
        return request

    def get_decision_request(
        self, workspace_id: str, request_id: str, *, connection: sqlite3.Connection | None = None
    ) -> DecisionRequest:
        with self._connection(connection) as conn:
            row = conn.execute(
                "SELECT * FROM agent_decision_requests WHERE workspace_id=? AND id=?",
                (workspace_id, request_id),
            ).fetchone()
        if row is None:
            raise KeyError(request_id)
        return self.decision_request_from_row(row)

    def list_decision_requests(
        self,
        workspace_id: str,
        run_id: str,
        *,
        status: str | None = None,
        connection: sqlite3.Connection | None = None,
    ) -> list[DecisionRequest]:
        """Read decision requests for one run in creation order."""
        with self._connection(connection) as conn:
            query = (
                "SELECT * FROM agent_decision_requests "
                "WHERE workspace_id=? AND run_id=?"
            )
            params: list[object] = [workspace_id, run_id]
            if status is not None:
                query += " AND status=?"
                params.append(status)
            query += " ORDER BY created_at ASC, id ASC"
            rows = conn.execute(query, params).fetchall()
        return [self.decision_request_from_row(row) for row in rows]

    # ------------------------------------------------------------------
    # Unified event envelope
    # ------------------------------------------------------------------
    def append_event(
        self, event: AgentRunEvent, *, connection: sqlite3.Connection | None = None
    ) -> AgentRunEvent:
        validate_agent_run_event(event)
        if connection is None:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                self.append_event(event, connection=conn)
            return self.get_event(event.workspace_id, event.event_id)
        run = self.get_agent_run(event.workspace_id, event.run_id, connection=connection)
        del run
        if event.attempt_id is not None:
            attempt = self.get_run_attempt(event.workspace_id, event.attempt_id, connection=connection)
            if attempt.run_id != event.run_id:
                raise ValueError("事件关联的执行尝试不属于当前 AgentRun")
        if event.step_id is not None:
            step = self.get_agent_step(event.workspace_id, event.step_id, connection=connection)
            if step.run_id != event.run_id or step.attempt_id != event.attempt_id:
                raise ValueError("事件关联的步骤不属于当前执行尝试")
            if event.parent_step_id is not None:
                if event.parent_step_id == event.step_id:
                    raise ValueError("事件步骤不能把自己作为父步骤")
                parent = self.get_agent_step(
                    event.workspace_id, event.parent_step_id, connection=connection
                )
                if parent.attempt_id != event.attempt_id:
                    raise ValueError("事件关联的父步骤不属于当前执行尝试")
        existing = connection.execute(
            "SELECT * FROM agent_run_events WHERE workspace_id=? AND event_id=?",
            (event.workspace_id, event.event_id),
        ).fetchone()
        if existing is None:
            existing = connection.execute(
                "SELECT * FROM agent_run_events WHERE workspace_id=? AND idempotency_key=?",
                (event.workspace_id, event.idempotency_key),
            ).fetchone()
        if existing is not None:
            return _same_or_conflict(
                self.event_from_row(existing), event, label="AgentRun 事件"
            )  # type: ignore[return-value]
        expected_sequence = connection.execute(
            "SELECT COALESCE(MAX(sequence), 0) + 1 FROM agent_run_events WHERE workspace_id=? AND run_id=?",
            (event.workspace_id, event.run_id),
        ).fetchone()[0]
        if event.sequence != int(expected_sequence):
            raise ValueError(
                f"AgentRun 事件序号必须连续，期望 {expected_sequence}，收到 {event.sequence}"
            )
        try:
            connection.execute(
                """
                INSERT INTO agent_run_events (
                    event_id, workspace_id, run_id, attempt_id, step_id, parent_step_id,
                    sequence, event_type, schema_version, occurred_at, recorded_at, source,
                    actor_json, causation_id, correlation_id, idempotency_key, trace_id,
                    span_id, refs_json, status, visibility, redaction_json, payload_schema,
                    payload_json, producer_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                self._event_values(event),
            )
        except sqlite3.IntegrityError as exc:
            raced = connection.execute(
                "SELECT * FROM agent_run_events WHERE workspace_id=? AND idempotency_key=?",
                (event.workspace_id, event.idempotency_key),
            ).fetchone()
            if raced is not None:
                return _same_or_conflict(
                    self.event_from_row(raced), event, label="AgentRun 事件"
                )  # type: ignore[return-value]
            raise ValueError("AgentRun 事件 ID、幂等键或序号已存在") from exc
        return event

    def get_event(
        self, workspace_id: str, event_id: str, *, connection: sqlite3.Connection | None = None
    ) -> AgentRunEvent:
        with self._connection(connection) as conn:
            row = conn.execute(
                "SELECT * FROM agent_run_events WHERE workspace_id=? AND event_id=?",
                (workspace_id, event_id),
            ).fetchone()
        if row is None:
            raise KeyError(event_id)
        return self.event_from_row(row)

    def list_events(
        self,
        workspace_id: str,
        run_id: str,
        *,
        after_sequence: int = 0,
        limit: int | None = None,
        connection: sqlite3.Connection | None = None,
    ) -> list[AgentRunEvent]:
        if after_sequence < 0:
            raise ValueError("after_sequence 不能为负数")
        if limit is not None and limit < 1:
            raise ValueError("limit 必须是正整数")
        with self._connection(connection) as conn:
            query = (
                "SELECT * FROM agent_run_events WHERE workspace_id=? AND run_id=? AND sequence>? "
                "ORDER BY sequence ASC"
            )
            params: list[object] = [workspace_id, run_id, after_sequence]
            if limit is not None:
                query += " LIMIT ?"
                params.append(limit)
            rows = conn.execute(query, params).fetchall()
        return [self.event_from_row(row) for row in rows]

    # ------------------------------------------------------------------
    # Row conversion and SQL value helpers
    # ------------------------------------------------------------------
    def _connection(self, connection: sqlite3.Connection | None):
        return nullcontext(connection) if connection is not None else self._connect()

    @staticmethod
    def agent_run_from_row(row: sqlite3.Row) -> AgentRun:
        legacy = row["task_run_schema"] == 1
        stored_state = row["state"]
        state = LEGACY_RUN_STATES.get(stored_state, stored_state) if legacy else stored_state
        reason = row["waiting_reason"]
        if legacy and state in {"running", "needs_confirmation"} and stored_state != state:
            reason = reason or stored_state
        return AgentRun(
            id=str(row["id"]), workspace_id=str(row["workspace_id"]), kind=row["kind"], source=row["source"],
            title=str(row["title"]), goal_summary=str(row["goal_summary"]), state=state, stage=str(row["stage"]),
            progress=int(row["progress"]), needs_user_action=state == "needs_confirmation" or _bool(row["needs_user_action"]),
            legacy=legacy, waiting_reason=reason, conversation_id=row["conversation_id"], automation_id=row["automation_id"],
            automation_run_id=row["automation_run_id"], creation_request_id=row["creation_request_id"],
            creation_task_id=row["creation_task_id"], parent_run_id=row["parent_run_id"],
            idempotency_key=str(row["idempotency_key"]), authorization_ref=row["authorization_ref"],
            current_attempt_id=row["current_attempt_id"], current_step_id=row["current_step_id"], current_job_id=row["current_job_id"], current_device_request_id=row["current_device_request_id"],
            current_timeline_version_id=row["current_timeline_version_id"], decision_request_id=row["decision_request_id"],
            input_refs=_decode_string_list(row["input_refs_json"]), output_refs=_decode_string_list(row["output_refs_json"]),
            failure=_decode_object(row["failure_json"]), unknown_result=_decode_object(row["unknown_result_json"]),
            trace_group_id=str(row["trace_group_id"]), created_by=str(row["created_by"]),
            created_at=_required_dt(row["created_at"]), started_at=_dt(row["started_at"]), finished_at=_dt(row["finished_at"]),
            updated_at=_required_dt(row["updated_at"]), revision=int(row["revision"]),
        )

    @staticmethod
    def run_attempt_from_row(row: sqlite3.Row) -> RunAttempt:
        return RunAttempt(
            id=str(row["id"]), run_id=str(row["run_id"]), workspace_id=str(row["workspace_id"]),
            attempt_number=int(row["attempt_number"]), parent_attempt_id=row["parent_attempt_id"], trace_id=str(row["trace_id"]),
            status=row["status"], executor_kind=str(row["executor_kind"]), runtime_version=str(row["runtime_version"]),
            input_digest=str(row["input_digest"]), output_digest=row["output_digest"], resume_from_event_id=row["resume_from_event_id"],
            checkpoint_ref=row["checkpoint_ref"], current_step_id=row["current_step_id"], last_heartbeat_at=_dt(row["last_heartbeat_at"]),
            usage=_decode_object(row["usage_json"]), failure=_decode_object(row["failure_json"]),
            created_at=_required_dt(row["created_at"]), started_at=_dt(row["started_at"]), finished_at=_dt(row["finished_at"]),
            updated_at=_required_dt(row["updated_at"]), revision=int(row["revision"]),
        )

    @staticmethod
    def agent_step_from_row(row: sqlite3.Row) -> AgentStep:
        return AgentStep(
            id=str(row["id"]), run_id=str(row["run_id"]), attempt_id=str(row["attempt_id"]), parent_step_id=row["parent_step_id"],
            sequence=int(row["sequence"]), kind=row["kind"], title=str(row["title"]), status=row["status"], progress=int(row["progress"]),
            summary=_decode_required_object(row["summary_json"]), input_refs=_decode_string_list(row["input_refs_json"]),
            output_refs=_decode_string_list(row["output_refs_json"]), tool_receipt_id=row["tool_receipt_id"], job_id=row["job_id"],
            decision_request_id=row["decision_request_id"], creation_task_id=row["creation_task_id"], timeline_version_id=row["timeline_version_id"],
            retry_of_step_id=row["retry_of_step_id"], child_count=int(row["child_count"]), error=_decode_object(row["error_json"]),
            started_at=_dt(row["started_at"]), finished_at=_dt(row["finished_at"]), duration_ms=row["duration_ms"],
            created_at=_required_dt(row["created_at"]), updated_at=_required_dt(row["updated_at"]), revision=int(row["revision"]),
        )

    @staticmethod
    def tool_receipt_from_row(row: sqlite3.Row) -> ToolReceipt:
        return ToolReceipt(
            id=str(row["id"]), run_id=str(row["run_id"]), attempt_id=str(row["attempt_id"]), step_id=str(row["step_id"]),
            invocation_id=str(row["invocation_id"]), tool_name=str(row["tool_name"]), tool_version=str(row["tool_version"]),
            capability_id=str(row["capability_id"]), request_digest=str(row["request_digest"]),
            input_summary=_decode_required_object(row["input_summary_json"]), input_refs=_decode_string_list(row["input_refs_json"]),
            status=row["status"], effect=row["effect"], output_summary=_decode_required_object(row["output_summary_json"]),
            output_refs=_decode_string_list(row["output_refs_json"]), business_refs=_decode_string_list(row["business_refs_json"]),
            started_at=_dt(row["started_at"]), finished_at=_dt(row["finished_at"]), duration_ms=row["duration_ms"],
            retry_count=int(row["retry_count"]), failure_reason=row["failure_reason"], impact=row["impact"], repair_action=row["repair_action"],
            permission_scope=_decode_required_object(row["permission_scope_json"]), idempotency_key=str(row["idempotency_key"]),
            created_at=_required_dt(row["created_at"]), revision=int(row["revision"]),
        )

    @staticmethod
    def decision_request_from_row(row: sqlite3.Row) -> DecisionRequest:
        options = json.loads(row["options_json"])
        if not isinstance(options, list):
            raise ValueError("持久化决定选项无效")
        return DecisionRequest(
            id=str(row["id"]), workspace_id=str(row["workspace_id"]), run_id=str(row["run_id"]), attempt_id=str(row["attempt_id"]),
            step_id=str(row["step_id"]), kind=row["kind"], title=str(row["title"]), question=str(row["question"]),
            context_summary=_decode_required_object(row["context_summary_json"]), target_refs=_decode_string_list(row["target_refs_json"]),
            impact_summary=_decode_required_object(row["impact_summary_json"]), options=options, default_option_id=row["default_option_id"],
            status=row["status"], response=_decode_object(row["response_json"]), requested_by=str(row["requested_by"]),
            required_authority=str(row["required_authority"]), blocking=_bool(row["blocking"]), expires_at=_dt(row["expires_at"]),
            created_at=_required_dt(row["created_at"]), updated_at=_required_dt(row["updated_at"]), revision=int(row["revision"]),
        )

    @staticmethod
    def event_from_row(row: sqlite3.Row) -> AgentRunEvent:
        return AgentRunEvent(
            event_id=str(row["event_id"]), workspace_id=str(row["workspace_id"]), run_id=str(row["run_id"]),
            attempt_id=row["attempt_id"], step_id=row["step_id"], parent_step_id=row["parent_step_id"], sequence=int(row["sequence"]),
            event_type=str(row["event_type"]), schema_version=int(row["schema_version"]), occurred_at=_required_dt(row["occurred_at"]),
            recorded_at=_required_dt(row["recorded_at"]), source=str(row["source"]), actor=_decode_required_object(row["actor_json"]),
            causation_id=row["causation_id"], correlation_id=row["correlation_id"], idempotency_key=str(row["idempotency_key"]),
            trace_id=row["trace_id"], span_id=row["span_id"], refs=_decode_required_object(row["refs_json"]), status=row["status"],
            visibility=row["visibility"], redaction=_decode_required_object(row["redaction_json"]), payload_schema=str(row["payload_schema"]),
            payload=_decode_required_object(row["payload_json"]), producer_version=str(row["producer_version"]),
        )

    @staticmethod
    def _agent_run_values(run: AgentRun) -> tuple[object, ...]:
        return (
            run.id, run.workspace_id, run.kind, run.source, run.title, run.goal_summary, run.state, run.stage, run.progress,
            int(run.needs_user_action), run.waiting_reason, run.conversation_id, run.automation_id, run.automation_run_id,
            run.creation_request_id, run.creation_task_id, run.parent_run_id, run.idempotency_key, run.authorization_ref,
            run.current_attempt_id, run.current_step_id, run.current_job_id, run.current_device_request_id, run.current_timeline_version_id, run.decision_request_id,
            _json_object(run.input_refs), _json_object(run.output_refs), _encode_optional_object(run.failure),
            _encode_optional_object(run.unknown_result), run.trace_group_id, run.created_by, run.created_at.isoformat(),
            _encode_optional_dt(run.started_at), _encode_optional_dt(run.finished_at), run.updated_at.isoformat(), run.revision,
        )

    @staticmethod
    def _run_attempt_values(attempt: RunAttempt) -> tuple[object, ...]:
        return (
            attempt.id, attempt.workspace_id, attempt.run_id, attempt.attempt_number, attempt.parent_attempt_id, attempt.trace_id,
            attempt.status, attempt.executor_kind, attempt.runtime_version, attempt.input_digest, attempt.output_digest,
            attempt.resume_from_event_id, attempt.checkpoint_ref, attempt.current_step_id, _encode_optional_dt(attempt.last_heartbeat_at),
            _encode_optional_object(attempt.usage), _encode_optional_object(attempt.failure), attempt.created_at.isoformat(),
            _encode_optional_dt(attempt.started_at), _encode_optional_dt(attempt.finished_at), attempt.updated_at.isoformat(), attempt.revision,
        )

    @staticmethod
    def _agent_step_values(step: AgentStep, workspace_id: str) -> tuple[object, ...]:
        return (
            step.id, workspace_id, step.run_id, step.attempt_id, step.parent_step_id, step.sequence, step.kind, step.title,
            step.status, step.progress, _json_object(step.summary), _json_object(step.input_refs), _json_object(step.output_refs),
            step.tool_receipt_id, step.job_id, step.decision_request_id, step.creation_task_id, step.timeline_version_id,
            step.retry_of_step_id, step.child_count, _encode_optional_object(step.error), _encode_optional_dt(step.started_at),
            _encode_optional_dt(step.finished_at), step.duration_ms, step.created_at.isoformat(), step.updated_at.isoformat(), step.revision,
        )

    @staticmethod
    def _tool_receipt_values(receipt: ToolReceipt, workspace_id: str) -> tuple[object, ...]:
        return (
            receipt.id, workspace_id, receipt.run_id, receipt.attempt_id, receipt.step_id, receipt.invocation_id, receipt.tool_name,
            receipt.tool_version, receipt.capability_id, receipt.request_digest, _json_object(receipt.input_summary),
            _json_object(receipt.input_refs), receipt.status, receipt.effect, _json_object(receipt.output_summary),
            _json_object(receipt.output_refs), _json_object(receipt.business_refs), _encode_optional_dt(receipt.started_at),
            _encode_optional_dt(receipt.finished_at), receipt.duration_ms, receipt.retry_count, receipt.failure_reason, receipt.impact,
            receipt.repair_action, _json_object(receipt.permission_scope), receipt.idempotency_key, receipt.created_at.isoformat(), receipt.revision,
        )

    @staticmethod
    def _decision_request_values(request: DecisionRequest) -> tuple[object, ...]:
        return (
            request.id, request.workspace_id, request.run_id, request.attempt_id, request.step_id, request.kind, request.title,
            request.question, _json_object(request.context_summary), _json_object(request.target_refs), _json_object(request.impact_summary),
            _json_object(request.options), request.default_option_id, request.status, _encode_optional_object(request.response),
            request.requested_by, request.required_authority, int(request.blocking), _encode_optional_dt(request.expires_at),
            request.created_at.isoformat(), request.updated_at.isoformat(), request.revision,
        )

    @staticmethod
    def _event_values(event: AgentRunEvent) -> tuple[object, ...]:
        return (
            event.event_id, event.workspace_id, event.run_id, event.attempt_id, event.step_id, event.parent_step_id, event.sequence,
            event.event_type, event.schema_version, event.occurred_at.isoformat(), event.recorded_at.isoformat(), event.source,
            _json_object(event.actor), event.causation_id, event.correlation_id, event.idempotency_key, event.trace_id, event.span_id,
            _json_object(event.refs), event.status, event.visibility, _json_object(event.redaction), event.payload_schema,
            _json_object(event.payload), event.producer_version,
        )

    # These helpers avoid accidentally accepting a child object from a different
    # workspace when the caller has only supplied the child ID.
    def _workspace_for_attempt(self, attempt_id: str, connection: sqlite3.Connection) -> str:
        row = connection.execute("SELECT workspace_id FROM agent_run_attempts WHERE id=?", (attempt_id,)).fetchone()
        if row is None:
            raise KeyError(attempt_id)
        return str(row["workspace_id"])

    def _workspace_for_step(self, step: AgentStep) -> str:
        with self._connect() as conn:
            return self._workspace_for_attempt(step.attempt_id, conn)

    def _workspace_for_step_id(self, step_id: str, *, connection: sqlite3.Connection | None = None) -> str:
        with self._connection(connection) as conn:
            row = conn.execute("SELECT workspace_id FROM agent_steps WHERE id=?", (step_id,)).fetchone()
        if row is None:
            raise KeyError(step_id)
        return str(row["workspace_id"])

    def _require_step_for_child(self, step_id: str, connection: sqlite3.Connection) -> AgentStep:
        return self.get_agent_step(
            self._workspace_for_step_id(step_id, connection=connection),
            step_id,
            connection=connection,
        )


def _encode_optional_object(value: dict[str, object] | None) -> str | None:
    return _json_object(value) if value is not None else None


def _encode_optional_dt(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None
