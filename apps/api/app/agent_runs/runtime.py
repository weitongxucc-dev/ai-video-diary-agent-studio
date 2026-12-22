"""Runtime adapters that project assistant execution facts into AgentRun.

This module is intentionally an adapter. Conversation history and business
stores remain the owners of their facts. The adapter only records the durable
run identity, execution attempt, safe step/receipt facts and the unified event
envelope described by ``docs/domain-model.md``.
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import re
from typing import Callable

from app.agent_runs.contracts import (
    AgentRun,
    AgentRunEvent,
    AgentStep,
    RunAttempt,
    ToolReceipt,
)
from app.agent_runs.telemetry import (
    AgentTelemetry,
    TelemetrySpanHandle,
    get_default_telemetry,
    record_usage as record_telemetry_usage,
)
from app.assistant.model_usage import public_attempts
from app.assistant.trace import append_runtime_receipt, runtime_receipt_fields
from app.models import utc_now


_TERMINAL_RUN_STATES = {"succeeded", "failed", "cancelled"}
_TERMINAL_ATTEMPT_STATES = {"succeeded", "failed", "cancelled", "interrupted", "unknown"}
_TERMINAL_STEP_STATES = {"succeeded", "failed", "skipped", "unknown"}
_SAFE_LABEL = re.compile(r"[^\w\-\u4e00-\u9fff .()/·]+", re.UNICODE)
_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,180}$")
_MODEL_REQUEST_KINDS = frozenset(
    {"initial", "tool_followup", "continuation", "retry", "recovery", "unspecified"}
)


def _digest(value: str, *, length: int = 28) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:length]


def _safe_text(value: object, *, limit: int = 240) -> str:
    text = str(value or "").strip()
    text = _SAFE_LABEL.sub("", text).replace("\n", " ")
    return text[:limit]


def _event_time(event: dict[str, object]) -> datetime:
    value = event.get("at") or event.get("timestamp")
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            pass
    return utc_now()


def _runtime_usage(value: object) -> dict[str, object] | None:
    if not isinstance(value, dict):
        return None
    allowed = {"provider", "model", "usage_status", "provider_usage", "usage_details", "model_attempts"}
    usage = {key: value[key] for key in allowed if key in value}
    return usage or None


def _merge_runtime_usage(previous, incoming):
    """Keep attempt receipts and emit metrics only for a disjoint invocation."""
    if not incoming or incoming == previous:
        return previous, None
    # Older AgentRun receipts used provider request-derived identifiers.
    observed = public_attempts(incoming.get("model_attempts"), keep_evidence=True, legacy_ids=True)
    if "model_attempts" in incoming:
        incoming = {**incoming, "model_attempts": observed}
        if any(row.get("_usage_conflict") for row in observed):
            incoming.update(provider_usage=None, usage_status="unknown", usage_details=None)
    if not previous:
        return incoming, runtime_receipt_fields(incoming, legacy_attempt_ids=True)
    saved = runtime_receipt_fields(previous, keep_attempt_evidence=True, legacy_attempt_ids=True)
    received = runtime_receipt_fields(incoming, keep_attempt_evidence=True, legacy_attempt_ids=True)
    merged = append_runtime_receipt(saved, received, legacy_attempt_ids=True)
    if merged == saved:
        return previous, None
    saved_ids = {row["id"] for row in saved.get("model_attempts", [])}
    overlap = any(row["id"] in saved_ids for row in observed)
    return merged, None if overlap else runtime_receipt_fields(incoming, legacy_attempt_ids=True)


class AgentRunRuntimeBridge:
    """Idempotent bridge for one assistant turn and its current attempt."""

    def __init__(
        self,
        store,
        *,
        workspace_id: str,
        turn_id: str,
        message: str,
        kind: str,
        source: str = "conversation",
        conversation_id: str | None = None,
        automation_id: str | None = None,
        automation_run_id: str | None = None,
        creation_task_id: str | None = None,
        creation_request_id: str | None = None,
        caller_user_id: str | None = None,
        identity_key: str | None = None,
        parent_run_id: str | None = None,
        telemetry: AgentTelemetry | None = None,
    ) -> None:
        self.store = store
        self.workspace_id = workspace_id
        self.turn_id = turn_id
        self.message = message
        self.kind = kind
        self.source = source
        self.conversation_id = conversation_id
        self.automation_id = automation_id
        self.automation_run_id = automation_run_id
        self.creation_task_id = creation_task_id
        self.creation_request_id = creation_request_id
        self.caller_user_id = caller_user_id
        self.identity_key = identity_key or f"assistant-turn:{turn_id}"
        self.parent_run_id = parent_run_id
        self.telemetry = telemetry or get_default_telemetry()
        self.run: AgentRun | None = None
        self.attempt: RunAttempt | None = None
        self._telemetry_root: TelemetrySpanHandle | None = None
        self._telemetry_attempt: TelemetrySpanHandle | None = None
        self._telemetry_attempt_id: str | None = None
        self._telemetry_tools: dict[str, TelemetrySpanHandle] = {}
        self._telemetry_models: dict[str, TelemetrySpanHandle] = {}
        self._telemetry_model_meta: dict[str, dict[str, object]] = {}
        self._telemetry_model_sequence = 0
        self._model_completed_event_count = 0
        self._telemetry_jobs: dict[str, TelemetrySpanHandle] = {}
        self._telemetry_timelines: dict[str, TelemetrySpanHandle] = {}
        self._telemetry_wait_started_at: datetime | None = None

    @property
    def run_id(self) -> str:
        return f"agent_run_{_digest(f'{self.workspace_id}:{self.run_key}')}"

    @property
    def run_key(self) -> str:
        return self.identity_key

    @property
    def trace_group_id(self) -> str:
        return f"agent_trace_group_{_digest(f'{self.workspace_id}:{self.run_key}')}"

    def _attempt_id(self, number: int) -> str:
        return f"agent_attempt_{_digest(f'{self.run_id}:{number}')}"

    def _trace_id(self, number: int) -> str:
        return f"agent_trace_{_digest(f'{self.run_id}:attempt:{number}')}"

    @staticmethod
    def _telemetry_status(status: str | None) -> str:
        return {
            "succeeded": "ok",
            "running": "unknown",
            "created": "unknown",
            "failed": "error",
            "cancelled": "cancelled",
            "interrupted": "unknown",
            "unknown": "unknown",
            "waiting": "waiting",
        }.get(status or "unknown", "unknown")

    def _telemetry_start_for(self, run: AgentRun, attempt: RunAttempt) -> None:
        """Create the diagnostic root and attempt spans without changing facts."""
        if run.state in _TERMINAL_RUN_STATES:
            return
        try:
            if self._telemetry_attempt_id is not None and self._telemetry_attempt_id != attempt.id:
                previous_status = self._telemetry_status(self.attempt.status if self.attempt else "unknown")
                if self._telemetry_attempt is not None:
                    self._telemetry_attempt.finish(previous_status)
                    self._telemetry_attempt = None
                if self._telemetry_root is not None:
                    self._telemetry_root.finish(previous_status)
                    self._telemetry_root = None
            if self._telemetry_root is None:
                self._telemetry_root = self.telemetry.start_span(
                    run_id=run.id,
                    attempt_id=attempt.id,
                    trace_id=attempt.trace_id,
                    name="invoke_agent",
                    kind="agent",
                    attributes={
                        "agent.kind": run.kind,
                        "agent.source": run.source,
                        "agent.stage": run.stage,
                    },
                    refs={
                        "run_id": run.id,
                        "attempt_id": attempt.id,
                        "trace_group_id": run.trace_group_id,
                    },
                    started_at=run.started_at or run.created_at,
                )
            else:
                self._telemetry_root.set_attributes({"agent.stage": run.stage})
            if self._telemetry_attempt_id != attempt.id:
                if self._telemetry_attempt is not None:
                    self._telemetry_attempt.finish(
                        self._telemetry_status(self.attempt.status if self.attempt else "unknown")
                    )
                self._telemetry_attempt = self.telemetry.start_span(
                    run_id=run.id,
                    attempt_id=attempt.id,
                    trace_id=attempt.trace_id,
                    name="agent_attempt",
                    kind="attempt",
                    parent=self._telemetry_root,
                    attributes={
                        "agent.attempt_number": attempt.attempt_number,
                        "agent.status": attempt.status,
                        "retry.count": max(0, attempt.attempt_number - 1),
                    },
                    refs={"run_id": run.id, "attempt_id": attempt.id},
                    started_at=attempt.created_at,
                )
                self._telemetry_attempt_id = attempt.id
        except Exception:
            # Telemetry is diagnostic.  A provider or exporter failure cannot
            # change the AgentRun transaction.
            return

    def _telemetry_ensure_started(self) -> None:
        if self.run is not None and self.attempt is not None:
            self._telemetry_start_for(self.run, self.attempt)

    def _telemetry_refs(
        self,
        *,
        step: AgentStep | None = None,
        receipt: ToolReceipt | None = None,
        extra: dict[str, object] | None = None,
    ) -> dict[str, object]:
        refs: dict[str, object] = {"run_id": self.run_id}
        if self.attempt is not None:
            refs["attempt_id"] = self.attempt.id
        if step is not None:
            refs["step_id"] = step.id
        if receipt is not None:
            refs["tool_receipt_id"] = receipt.id
        if extra:
            refs.update(extra)
        return refs

    def _telemetry_event(
        self,
        name: str,
        *,
        span: TelemetrySpanHandle | None = None,
        attributes: dict[str, object] | None = None,
        refs: dict[str, object] | None = None,
        occurred_at: datetime | None = None,
    ) -> None:
        try:
            if span is not None:
                span.add_event(name, attributes=attributes, refs=refs, occurred_at=occurred_at)
            elif self.run is not None:
                self.telemetry.record_event(
                    name,
                    run_id=self.run.id,
                    attributes=attributes,
                    refs=refs,
                    occurred_at=occurred_at,
                )
        except Exception:
            return

    def _telemetry_tool_start(
        self,
        event: dict[str, object],
        *,
        step: AgentStep,
        receipt: ToolReceipt,
        occurred_at: datetime,
    ) -> TelemetrySpanHandle | None:
        try:
            span = self._telemetry_tools.get(receipt.id)
            if span is None and self.attempt is not None:
                span = self.telemetry.start_span(
                    run_id=self.run_id,
                    attempt_id=self.attempt.id,
                    trace_id=self.attempt.trace_id,
                    name="execute_tool",
                    kind="tool",
                    parent=self._telemetry_attempt,
                    step_id=step.id,
                    attributes={
                        "tool.name": receipt.tool_name,
                        "tool.type": "assistant_pi",
                        "tool.status": "started",
                    },
                    refs=self._telemetry_refs(step=step, receipt=receipt),
                    started_at=occurred_at,
                )
                self._telemetry_tools[receipt.id] = span
            if span is not None:
                self._telemetry_event(
                    "agent.tool.requested",
                    span=span,
                    attributes={"tool.status": "requested"},
                    refs=self._telemetry_refs(step=step, receipt=receipt),
                    occurred_at=occurred_at,
                )
            return span
        except Exception:
            return None

    def _telemetry_tool_end(
        self,
        event: dict[str, object],
        *,
        step: AgentStep,
        receipt: ToolReceipt,
        status: str,
        occurred_at: datetime,
    ) -> None:
        span = self._telemetry_tools.get(receipt.id)
        if span is None:
            span = self._telemetry_tool_start(event, step=step, receipt=receipt, occurred_at=receipt.started_at or occurred_at)
        if span is None:
            return
        summary = event.get("summary")
        attrs: dict[str, object] = {
            "tool.status": status,
            "tool.result_status": status,
        }
        if isinstance(summary, str) and summary.strip():
            attrs["tool.result_digest"] = _digest(summary.strip())
        span.finish(
            self._telemetry_status(status),
            attributes=attrs,
            ended_at=occurred_at,
        )
        if receipt.started_at is not None:
            duration_ms = max(0, int((occurred_at - receipt.started_at).total_seconds() * 1000))
            self.telemetry.record_metric(
                "agent.tool.duration",
                duration_ms,
                unit="ms",
                run_id=self.run_id,
                attributes={"tool.name": receipt.tool_name, "tool.status": status},
                refs=self._telemetry_refs(step=step, receipt=receipt),
                occurred_at=occurred_at,
            )
        self.telemetry.record_metric(
            "agent.tool.success",
            1 if status == "succeeded" else 0,
            run_id=self.run_id,
            attributes={"tool.name": receipt.tool_name, "tool.status": status},
            refs=self._telemetry_refs(step=step, receipt=receipt),
            occurred_at=occurred_at,
        )

    @staticmethod
    def _safe_model_request_id(value: object, *, fallback: str) -> str:
        candidate = str(value or "").strip()
        if not _SAFE_REQUEST_ID.fullmatch(candidate):
            return fallback
        return candidate

    def _telemetry_model_key(self, event: dict[str, object]) -> str:
        value = event.get("request_id") or event.get("model_request_id")
        if value:
            return f"request:{self._safe_model_request_id(value, fallback='runtime')}"
        value = event.get("at") or event.get("timestamp") or "runtime"
        return f"time:{str(value)[:120]}"

    def _telemetry_model_refs(self, meta: dict[str, object]) -> dict[str, object]:
        extra: dict[str, object] = {"model_request_id": meta["request_id"]}
        if meta.get("parent_request_id"):
            extra["model_parent_request_id"] = meta["parent_request_id"]
        if meta.get("retry_of"):
            extra["model_retry_of"] = meta["retry_of"]
        return self._telemetry_refs(extra=extra)

    def _telemetry_model_attributes(self, meta: dict[str, object], *, status: str) -> dict[str, object]:
        return {
            "gen_ai.operation.name": "chat",
            "gen_ai.request.kind": meta["request_kind"],
            "gen_ai.request.sequence": meta["sequence"],
            "gen_ai.request.status": status,
            "gen_ai.provider.name": meta.get("provider"),
            "gen_ai.request.model": meta.get("model"),
        }

    def _telemetry_model_start(
        self,
        event: dict[str, object],
        *,
        occurred_at: datetime,
    ) -> dict[str, object] | None:
        key = self._telemetry_model_key(event)
        if key in self._telemetry_models or self.attempt is None:
            return self._telemetry_model_meta.get(key)
        try:
            self._telemetry_model_sequence += 1
            fallback = f"agent_model_request_{_digest(f'{self.run_id}:{self.attempt.id}:{self._telemetry_model_sequence}')}"
            request_id = self._safe_model_request_id(
                event.get("request_id") or event.get("model_request_id"),
                fallback=fallback,
            )
            request_kind = str(event.get("request_kind") or event.get("model_request_kind") or "unspecified").strip()
            if request_kind not in _MODEL_REQUEST_KINDS:
                request_kind = "unspecified"
            parent_request_id = self._safe_model_request_id(
                event.get("parent_request_id") or event.get("model_parent_request_id"),
                fallback="",
            )
            retry_of = self._safe_model_request_id(event.get("retry_of"), fallback="")
            meta: dict[str, object] = {
                "request_id": request_id,
                "request_kind": request_kind,
                "sequence": self._telemetry_model_sequence,
                "parent_request_id": parent_request_id or None,
                "retry_of": retry_of or None,
                "provider": event.get("provider"),
                "model": event.get("model"),
            }
            span = self.telemetry.start_span(
                run_id=self.run_id,
                attempt_id=self.attempt.id,
                trace_id=self.attempt.trace_id,
                name="chat",
                kind="model",
                parent=self._telemetry_attempt,
                attributes=self._telemetry_model_attributes(meta, status="requested"),
                refs=self._telemetry_model_refs(meta),
                started_at=occurred_at,
            )
            self._telemetry_models[key] = span
            self._telemetry_model_meta[key] = meta
            self._telemetry_event(
                "agent.model.requested",
                span=span,
                attributes=self._telemetry_model_attributes(meta, status="requested"),
                refs=self._telemetry_model_refs(meta),
                occurred_at=occurred_at,
            )
            return meta
        except Exception:
            return None

    def _telemetry_model_end(
        self,
        event: dict[str, object],
        *,
        occurred_at: datetime,
    ) -> dict[str, object] | None:
        key = self._telemetry_model_key(event)
        span = self._telemetry_models.pop(key, None)
        meta = self._telemetry_model_meta.pop(key, None)
        if span is None and len(self._telemetry_models) == 1:
            fallback_key, span = next(iter(self._telemetry_models.items()))
            self._telemetry_models.pop(fallback_key, None)
            meta = self._telemetry_model_meta.pop(fallback_key, None)
        if span is not None:
            meta = meta or {
                "request_id": "runtime",
                "request_kind": "unspecified",
                "sequence": 0,
                "parent_request_id": None,
                "retry_of": None,
            }
            status = "failed" if event.get("ok") is False or event.get("status") == "failed" else "completed"
            self._telemetry_event(
                "agent.model.completed",
                span=span,
                attributes=self._telemetry_model_attributes(meta, status=status),
                refs=self._telemetry_model_refs(meta),
                occurred_at=occurred_at,
            )
            record = span.finish("error" if status == "failed" else "ok", ended_at=occurred_at)
            if record is not None and record.duration_ms is not None:
                self.telemetry.record_metric(
                    "agent.model.duration",
                    record.duration_ms,
                    unit="ms",
                    run_id=self.run_id,
                    attributes={"gen_ai.operation.name": "chat", "agent.status": "completed"},
                    refs=self._telemetry_model_refs(meta),
                    occurred_at=occurred_at,
                )
            return meta
        return None

    def _telemetry_wait_start(self, occurred_at: datetime) -> None:
        if self._telemetry_wait_started_at is None:
            self._telemetry_wait_started_at = occurred_at

    def _telemetry_wait_end(self, occurred_at: datetime) -> None:
        started_at = self._telemetry_wait_started_at
        if started_at is None:
            return
        duration_ms = max(0, int((occurred_at - started_at).total_seconds() * 1000))
        self.telemetry.record_metric(
            "agent.run.wait_duration",
            duration_ms,
            unit="ms",
            run_id=self.run_id,
            attributes={"agent.status": "resumed"},
            refs=self._telemetry_refs(),
            occurred_at=occurred_at,
        )
        self._telemetry_wait_started_at = None

    def _telemetry_finish(self, status: str, *, ended_at: datetime | None = None) -> None:
        terminal = self._telemetry_status(status)
        at = ended_at or utc_now()
        try:
            self._telemetry_wait_end(at)
            for span in list(self._telemetry_tools.values()):
                span.finish(terminal, ended_at=at)
            self._telemetry_tools.clear()
            for span in list(self._telemetry_models.values()):
                span.finish(terminal, ended_at=at)
            self._telemetry_models.clear()
            self._telemetry_model_meta.clear()
            for span in list(self._telemetry_jobs.values()):
                span.finish(terminal, ended_at=at)
            self._telemetry_jobs.clear()
            for span in list(self._telemetry_timelines.values()):
                span.finish(terminal, ended_at=at)
            self._telemetry_timelines.clear()
            if self._telemetry_attempt is not None:
                self._telemetry_attempt.finish(
                    terminal,
                    attributes={"agent.status": status},
                    ended_at=at,
                )
                self._telemetry_attempt = None
            if self._telemetry_root is not None:
                self._telemetry_root.finish(
                    terminal,
                    attributes={"agent.outcome": status},
                    ended_at=at,
                )
                self._telemetry_root = None
            if self.run is not None:
                duration_ms = max(0, int((at - self.run.created_at).total_seconds() * 1000))
                self.telemetry.record_metric(
                    "agent.run.duration",
                    duration_ms,
                    unit="ms",
                    run_id=self.run.id,
                    attributes={"agent.outcome": status, "agent.kind": self.run.kind},
                    refs=self._telemetry_refs(),
                    occurred_at=at,
                )
                self.telemetry.record_metric(
                    "agent.run.outcome",
                    1,
                    run_id=self.run.id,
                    attributes={"agent.outcome": status, "agent.kind": self.run.kind},
                    refs=self._telemetry_refs(),
                    occurred_at=at,
                )
                self.telemetry.record_metric(
                    "agent.run.retry_count",
                    max(0, (self.attempt.attempt_number if self.attempt else 1) - 1),
                    run_id=self.run.id,
                    attributes={"agent.outcome": status},
                    refs=self._telemetry_refs(),
                    occurred_at=at,
                )
        except Exception:
            return

    def ensure_started(self) -> tuple[AgentRun, RunAttempt]:
        if self.run is not None and self.attempt is not None:
            return self.run, self.attempt
        with self.store.transaction() as connection:
            run = self.store.get_agent_run_by_idempotency_key(
                self.workspace_id, self.run_key, connection=connection
            )
            resumed = False
            if run is None:
                attempt_id = self._attempt_id(1)
                now = utc_now()
                run = AgentRun(
                    id=self.run_id,
                    workspace_id=self.workspace_id,
                    kind=self.kind,
                    source=self.source,
                    title=_safe_text(self.message, limit=120) or "助手运行",
                    goal_summary=_safe_text(self.message, limit=500) or "助手运行",
                    conversation_id=self.conversation_id,
                    automation_id=self.automation_id,
                    automation_run_id=self.automation_run_id,
                    creation_task_id=self.creation_task_id,
                    creation_request_id=self.creation_request_id,
                    parent_run_id=self.parent_run_id,
                    idempotency_key=self.run_key,
                    trace_group_id=self.trace_group_id,
                    created_by=self.caller_user_id or "assistant",
                    current_attempt_id=attempt_id,
                    created_at=now,
                    updated_at=now,
                )
                self.store.create_agent_run(run, connection=connection)
                attempt = RunAttempt(
                    id=attempt_id,
                    workspace_id=self.workspace_id,
                    run_id=run.id,
                    attempt_number=1,
                    trace_id=self._trace_id(1),
                    status="created",
                    executor_kind="assistant_pi",
                    runtime_version="assistant_pi",
                    input_digest=_digest(self.message),
                    created_at=now,
                    updated_at=now,
                )
                self.store.create_run_attempt(attempt, connection=connection)
                self._append_in_tx(connection, "run.created", "run.created", attempt=attempt,
                                   payload={"kind": run.kind, "source": run.source}, status="created")
                run = self.store.transition_agent_run(
                    self.workspace_id, run.id, "planning", stage="planning", now=now,
                    connection=connection,
                )
                self._append_in_tx(connection, "planning.started", "planning.started", attempt=attempt,
                                   payload={"stage": "planning"}, status="started")
                self._append_in_tx(connection, "planning.completed", "planning.completed", attempt=attempt,
                                   payload={"stage": "planning"}, status="completed")
                run = self.store.transition_agent_run(
                    self.workspace_id, run.id, "running", stage="running", progress=1, now=now,
                    connection=connection,
                )
                self.store.transition_run_attempt(
                    self.workspace_id, attempt.id, "running", now=now, connection=connection,
                )
                self._append_in_tx(connection, "run.started", "run.started", attempt=attempt,
                                   payload={"stage": "running"}, status="started")
            else:
                attempts = self.store.list_run_attempts(self.workspace_id, run.id, connection=connection)
                attempt = next((item for item in attempts if item.id == run.current_attempt_id), None)
                if attempt is None and attempts:
                    attempt = attempts[-1]
                if run.state in _TERMINAL_RUN_STATES and attempt is not None:
                    self.run = run
                    self.attempt = attempt
                    return self.run, self.attempt
                if attempt is None or attempt.status in _TERMINAL_ATTEMPT_STATES:
                    resumed = True
                    number = (attempts[-1].attempt_number + 1) if attempts else 1
                    now = utc_now()
                    attempt = RunAttempt(
                        id=self._attempt_id(number),
                        workspace_id=self.workspace_id,
                        run_id=run.id,
                        attempt_number=number,
                        parent_attempt_id=attempts[-1].id if attempts else None,
                        trace_id=self._trace_id(number),
                        status="created",
                        executor_kind="assistant_pi",
                        runtime_version="assistant_pi",
                        input_digest=_digest(self.message),
                        resume_from_event_id=(
                            self.store.list_events(self.workspace_id, run.id, connection=connection)[-1].event_id
                            if self.store.list_events(self.workspace_id, run.id, connection=connection)
                            else None
                        ),
                        created_at=now,
                        updated_at=now,
                    )
                    self.store.create_run_attempt(attempt, connection=connection)
                    self.store.update_agent_run_links(
                        self.workspace_id, run.id, current_attempt_id=attempt.id,
                        connection=connection,
                    )
                    run = self.store.get_agent_run(self.workspace_id, run.id, connection=connection)
                if run.state in {"created", "planning", "interrupted", "unknown"}:
                    now = utc_now()
                    if run.state == "created":
                        run = self.store.transition_agent_run(self.workspace_id, run.id, "planning", now=now, connection=connection)
                    if run.state == "planning":
                        run = self.store.transition_agent_run(self.workspace_id, run.id, "running", stage="running", progress=1, now=now, connection=connection)
                    elif run.state in {"interrupted", "unknown"}:
                        resumed = True
                        run = self.store.transition_agent_run(self.workspace_id, run.id, "running", stage="running", now=now, connection=connection)
                    if attempt.status != "running":
                        attempt = self.store.transition_run_attempt(self.workspace_id, attempt.id, "running", now=now, connection=connection)
                elif attempt.status == "created":
                    attempt = self.store.transition_run_attempt(self.workspace_id, attempt.id, "running", connection=connection)
            if resumed:
                attempt = self.store.get_run_attempt(self.workspace_id, attempt.id, connection=connection)
                self._append_in_tx(
                    connection,
                    "run.resumed",
                    f"run.resumed:attempt:{attempt.id}",
                    attempt=attempt,
                    payload={"attempt_number": attempt.attempt_number},
                    status="started",
                )
            self.run = self.store.get_agent_run(self.workspace_id, run.id, connection=connection)
            self.attempt = self.store.get_run_attempt(self.workspace_id, attempt.id, connection=connection)
            self._telemetry_ensure_started()
        return self.run, self.attempt

    def _event_id(self, key: str) -> str:
        return f"agent_event_{_digest(f'{self.run_id}:{key}')}"

    def _append_in_tx(
        self,
        connection,
        event_type: str,
        key: str,
        *,
        attempt: RunAttempt | None = None,
        step: AgentStep | None = None,
        payload: dict[str, object] | None = None,
        refs: dict[str, object] | None = None,
        status: str | None = None,
        occurred_at: datetime | None = None,
    ) -> AgentRunEvent:
        run = self.store.get_agent_run(self.workspace_id, self.run_id, connection=connection)
        existing = next(
            (
                item
                for item in self.store.list_events(self.workspace_id, run.id, connection=connection)
                if item.idempotency_key == f"{self.run_key}:{key}"
            ),
            None,
        )
        if existing is not None:
            return existing
        if attempt is not None:
            self._telemetry_start_for(run, attempt)
        telemetry_span_id = self._telemetry_attempt.span_id if self._telemetry_attempt is not None else None
        if refs and isinstance(refs.get("tool_receipt_id"), str):
            tool_span = self._telemetry_tools.get(refs["tool_receipt_id"])
            if tool_span is not None:
                telemetry_span_id = tool_span.span_id
        sequence = len(self.store.list_events(self.workspace_id, run.id, connection=connection)) + 1
        now = occurred_at or utc_now()
        event = AgentRunEvent(
            event_id=self._event_id(key),
            workspace_id=self.workspace_id,
            run_id=run.id,
            attempt_id=attempt.id if attempt else None,
            step_id=step.id if step else None,
            sequence=sequence,
            event_type=event_type,
            schema_version=1,
            occurred_at=now,
            source=self.source,
            actor={"kind": "member", "id": self.caller_user_id} if self.caller_user_id else {"kind": "system"},
            causation_id=f"legacy:{self.turn_id}:{key}",
            correlation_id=self.trace_group_id,
            idempotency_key=f"{self.run_key}:{key}",
            trace_id=attempt.trace_id if attempt else None,
            span_id=telemetry_span_id,
            refs={
                "conversation_id": self.conversation_id,
                "creation_task_id": self.creation_task_id,
                **(refs or {}),
            },
            status=status,
            visibility="workspace",
            redaction={"payload": "safe_projection"},
            payload_schema=f"agent-run/{event_type}/v1",
            payload=payload or {},
            producer_version="assistant-agent-run-bridge/1",
        )
        return self.store.append_event(event, connection=connection)

    def _tool_objects(self, connection, event: dict[str, object]) -> tuple[AgentStep, ToolReceipt]:
        _, attempt = self.ensure_started()
        tool_id = _safe_text(event.get("tool_id"), limit=80) or "unknown"
        label = _safe_text(event.get("label"), limit=120) or "助手操作"
        identity = f"{attempt.id}:{tool_id}:{label}"
        step_id = f"agent_step_{_digest(identity)}"
        receipt_id = f"agent_receipt_{_digest(identity)}"
        try:
            step = self.store.get_agent_step(self.workspace_id, step_id, connection=connection)
        except KeyError:
            steps = self.store.list_agent_steps(self.workspace_id, attempt.id, connection=connection)
            step = AgentStep(
                id=step_id,
                run_id=self.run_id,
                attempt_id=attempt.id,
                parent_step_id=None,
                sequence=len(steps) + 1,
                kind="tool_call",
                title=label,
                status="running",
                progress=0,
                summary={"label": label},
                tool_receipt_id=receipt_id,
                started_at=_event_time(event),
                created_at=utc_now(),
                updated_at=utc_now(),
            )
            self.store.create_agent_step(step, connection=connection)
        try:
            receipt = self.store.get_tool_receipt(self.workspace_id, receipt_id, connection=connection)
        except KeyError:
            receipt = ToolReceipt(
                id=receipt_id,
                run_id=self.run_id,
                attempt_id=attempt.id,
                step_id=step.id,
                invocation_id=f"{self.turn_id}:tool:{tool_id}",
                tool_name=label,
                tool_version="assistant_pi",
                capability_id=f"assistant:{_digest(label, length=16)}",
                request_digest=_digest(identity),
                status="started",
                permission_scope={"scope": "workspace"},
                idempotency_key=f"{self.run_key}:tool:{tool_id}:{label}",
                started_at=_event_time(event),
                created_at=utc_now(),
            )
            self.store.create_tool_receipt(receipt, connection=connection)
        return step, receipt

    def observe(self, event: dict[str, object]) -> None:
        if not isinstance(event, dict):
            return
        run, attempt = self.ensure_started()
        kind = event.get("type")
        if not isinstance(kind, str):
            return
        occurred_at = _event_time(event)
        with self.store.transaction() as connection:
            if kind == "tool_start":
                step, receipt = self._tool_objects(connection, event)
                self._telemetry_tool_start(event, step=step, receipt=receipt, occurred_at=occurred_at)
                payload = {"label": _safe_text(event.get("label"), limit=120), "tool_id": _safe_text(event.get("tool_id"), limit=80)}
                self._append_in_tx(connection, "tool.requested", f"tool.requested:{step.id}", attempt=attempt, step=step, payload=payload, refs={"tool_receipt_id": receipt.id}, status="requested", occurred_at=occurred_at)
                self._append_in_tx(connection, "tool.started", f"tool.started:{step.id}", attempt=attempt, step=step, payload=payload, refs={"tool_receipt_id": receipt.id}, status="started", occurred_at=occurred_at)
                self.store.update_agent_run_links(self.workspace_id, run.id, current_step_id=step.id, connection=connection)
                return
            if kind == "tool_progress":
                step, receipt = self._tool_objects(connection, event)
                self._telemetry_tool_start(event, step=step, receipt=receipt, occurred_at=receipt.started_at or occurred_at)
                progress = event.get("progress")
                value = int(progress * 100) if isinstance(progress, (int, float)) and 0 <= progress <= 1 else None
                self._append_in_tx(connection, "tool.progress", f"tool.progress:{step.id}:{value}", attempt=attempt, step=step, payload={"progress": value}, refs={"tool_receipt_id": receipt.id}, status="running", occurred_at=occurred_at)
                self._telemetry_event(
                    "agent.tool.progress",
                    span=self._telemetry_tools.get(receipt.id),
                    attributes={"tool.status": "running", "telemetry.progress_percent": value},
                    refs=self._telemetry_refs(step=step, receipt=receipt),
                    occurred_at=occurred_at,
                )
                return
            if kind == "confirmation_wait":
                step, receipt = self._tool_objects(connection, event)
                self._telemetry_tool_start(event, step=step, receipt=receipt, occurred_at=receipt.started_at or occurred_at)
                self._telemetry_wait_start(occurred_at)
                current_run = self.store.get_agent_run(self.workspace_id, run.id, connection=connection)
                current_attempt = self.store.get_run_attempt(self.workspace_id, attempt.id, connection=connection)
                if current_run.state == "running":
                    current_run = self.store.transition_agent_run(self.workspace_id, run.id, "waiting_user", stage="waiting", waiting_reason="confirmation_required", now=occurred_at, connection=connection)
                if current_attempt.status == "running":
                    self.store.transition_run_attempt(self.workspace_id, attempt.id, "waiting", current_step_id=step.id, now=occurred_at, connection=connection)
                if step.status not in _TERMINAL_STEP_STATES and step.status != "waiting":
                    self.store.transition_agent_step(self.workspace_id, step.id, "waiting", now=occurred_at, connection=connection)
                self._append_in_tx(connection, "run.waiting", f"run.waiting:{step.id}", attempt=attempt, step=step, payload={"reason": "confirmation_required"}, refs={"tool_receipt_id": receipt.id}, status="waiting", occurred_at=occurred_at)
                self._telemetry_event(
                    "agent.decision.waiting",
                    span=self._telemetry_tools.get(receipt.id),
                    attributes={"tool.status": "waiting", "agent.stage": "confirmation_required"},
                    refs=self._telemetry_refs(step=step, receipt=receipt),
                    occurred_at=occurred_at,
                )
                return
            if kind == "tool_end":
                step, receipt = self._tool_objects(connection, event)
                self._telemetry_tool_start(event, step=step, receipt=receipt, occurred_at=receipt.started_at or occurred_at)
                current_run = self.store.get_agent_run(self.workspace_id, run.id, connection=connection)
                current_attempt = self.store.get_run_attempt(self.workspace_id, attempt.id, connection=connection)
                if current_run.state == "waiting_user":
                    current_run = self.store.transition_agent_run(self.workspace_id, run.id, "running", stage="running", now=occurred_at, connection=connection)
                    if current_attempt.status == "waiting":
                        current_attempt = self.store.transition_run_attempt(self.workspace_id, attempt.id, "running", now=occurred_at, connection=connection)
                    self._append_in_tx(connection, "run.resumed", f"run.resumed:{step.id}", attempt=current_attempt, step=step, payload={"reason": "decision_received"}, status="started", occurred_at=occurred_at)
                    self._telemetry_wait_end(occurred_at)
                ok = event.get("ok") is True
                receipt_status = "succeeded" if ok else "failed" if event.get("ok") is False else "unknown"
                step_status = "succeeded" if ok else "failed" if event.get("ok") is False else "unknown"
                summary = _safe_text(event.get("summary"), limit=240)
                if receipt.status not in _TERMINAL_ATTEMPT_STATES:
                    self.store.update_tool_receipt(self.workspace_id, receipt.id, status=receipt_status, output_summary={"summary": summary} if summary else {"status": receipt_status}, finished_at=occurred_at, duration_ms=max(0, int((occurred_at - receipt.started_at).total_seconds() * 1000)) if receipt.started_at else None, failure_reason=(summary or "工具回执未成功") if receipt_status == "failed" else None, connection=connection)
                current_step = self.store.get_agent_step(self.workspace_id, step.id, connection=connection)
                if current_step.status not in _TERMINAL_STEP_STATES:
                    self.store.transition_agent_step(self.workspace_id, step.id, step_status, progress=100 if ok else None, summary={"label": current_step.title, **({"summary": summary} if summary else {})}, error={"summary": summary or "工具回执未成功"} if step_status == "failed" else None, now=occurred_at, duration_ms=max(0, int((occurred_at - current_step.started_at).total_seconds() * 1000)) if current_step.started_at else None, connection=connection)
                event_type = "tool.completed" if ok else "tool.failed"
                self._append_in_tx(connection, event_type, f"tool.end:{step.id}", attempt=attempt, step=step, payload={"ok": ok, **({"summary": summary} if summary else {})}, refs={"tool_receipt_id": receipt.id}, status=receipt_status, occurred_at=occurred_at)
                self._telemetry_tool_end(
                    event,
                    step=step,
                    receipt=receipt,
                    status=receipt_status,
                    occurred_at=occurred_at,
                )
                return
            if kind in {"turn_start", "model_start", "agent_start"}:
                model_meta = self._telemetry_model_start(event, occurred_at=occurred_at)
                request_key = (
                    str(model_meta.get("request_id"))
                    if model_meta
                    else _safe_text(event.get("at") or event.get("timestamp") or "runtime", limit=80)
                )
                payload = {"stage": "model"}
                refs = None
                if model_meta:
                    payload.update(
                        {
                            "request_kind": model_meta["request_kind"],
                            "sequence": model_meta["sequence"],
                        }
                    )
                    refs = self._telemetry_model_refs(model_meta)
                self._append_in_tx(
                    connection,
                    "model.requested",
                    f"model.requested:{request_key}",
                    attempt=attempt,
                    payload=payload,
                    refs=refs,
                    status="requested",
                    occurred_at=occurred_at,
                )
                return
            if kind in {"turn_end", "model_end", "agent_end"}:
                model_meta = self._telemetry_model_end(event, occurred_at=occurred_at)
                request_key = (
                    str(model_meta.get("request_id"))
                    if model_meta
                    else _safe_text(
                        event.get("request_id")
                        or event.get("model_request_id")
                        or event.get("at")
                        or event.get("timestamp")
                        or "runtime",
                        limit=80,
                    )
                )
                payload = {"status": "completed"}
                refs = None
                if model_meta:
                    payload.update(
                        {
                            "request_kind": model_meta["request_kind"],
                            "sequence": model_meta["sequence"],
                        }
                    )
                    refs = self._telemetry_model_refs(model_meta)
                self._append_in_tx(
                    connection,
                    "model.completed",
                    f"model.completed:{request_key}",
                    attempt=attempt,
                    payload=payload,
                    refs=refs,
                    status="completed",
                    occurred_at=occurred_at,
                )
                self._model_completed_event_count += 1
                return
            if kind == "text_end":
                self._append_in_tx(connection, "output.observed", "output.observed:text_end", attempt=attempt, payload={"kind": "assistant_text"}, status="observed", occurred_at=occurred_at)
                self._telemetry_event(
                    "agent.output.observed",
                    attributes={"verification.status": "observed"},
                    refs=self._telemetry_refs(),
                    occurred_at=occurred_at,
                )
                self.telemetry.record_output_verification(
                    run_id=self.run_id,
                    status="observed",
                    reason_code="assistant_text_observed",
                    refs=self._telemetry_refs(),
                    occurred_at=occurred_at,
                )
                return
            if kind in {"unknown", "error", "context_compaction"}:
                self._append_in_tx(connection, "evaluation.recorded", f"evaluation:{kind}:{_safe_text(event.get('at') or event.get('timestamp') or 'runtime', limit=80)}", attempt=attempt, payload={"kind": kind, "status": "observed"}, status="observed", occurred_at=occurred_at)
                self._telemetry_event(
                    "agent.runtime.observed",
                    attributes={"agent.status": "unknown" if kind == "unknown" else "error"},
                    refs=self._telemetry_refs(),
                    occurred_at=occurred_at,
                )
                self.telemetry.record_log(
                    "error" if kind == "error" else "warn",
                    "agent.runtime.error" if kind == "error" else "agent.runtime.unknown",
                    run_id=self.run_id,
                    attributes={"agent.status": "unknown" if kind == "unknown" else "error"},
                    refs=self._telemetry_refs(),
                    occurred_at=occurred_at,
                )

    def record_runtime_result(self, result: object) -> None:
        run, attempt = self.ensure_started()
        preview = result[1] if isinstance(result, tuple) and len(result) > 1 else None
        usage = _runtime_usage(preview)
        usage_delta = None
        with self.store.transaction() as connection:
            current = self.store.get_run_attempt(self.workspace_id, attempt.id, connection=connection)
            terminal = current.status in _TERMINAL_ATTEMPT_STATES
            same_attempt_receipts = False
            if terminal and usage:
                saved_ids = {row["id"] for row in public_attempts((current.usage or {}).get("model_attempts"), legacy_ids=True)}
                observed_ids = {row["id"] for row in public_attempts(usage.get("model_attempts"), legacy_ids=True)}
                same_attempt_receipts = bool(observed_ids) and observed_ids <= saved_ids
            if usage and (not terminal or same_attempt_receipts):
                merged, usage_delta = _merge_runtime_usage(current.usage, usage)
                if merged != current.usage:
                    self.store.transition_run_attempt(self.workspace_id, attempt.id,
                        current.status if terminal else "running", usage=merged,
                        now=utc_now(), connection=connection)
            if self._model_completed_event_count == 0:
                self._append_in_tx(
                    connection,
                    "model.completed",
                    "model.completed:runtime-result",
                    attempt=attempt,
                    payload={"status": "returned", "usage_recorded": bool(usage)},
                    status="completed",
                )
            self._append_in_tx(connection, "output.observed", "output.observed:runtime-result", attempt=attempt, payload={"kind": "assistant_result"}, status="observed")
        if usage_delta:
            record_telemetry_usage(
                self.telemetry,
                run_id=run.id,
                attempt_id=attempt.id,
                usage=usage_delta,
            )
        for key, span in list(self._telemetry_models.items()):
            record = span.finish("ok")
            if record is not None and record.duration_ms is not None:
                self.telemetry.record_metric(
                    "agent.model.duration",
                    record.duration_ms,
                    unit="ms",
                    run_id=run.id,
                    attributes={"gen_ai.operation.name": "chat", "agent.status": "completed"},
                    refs=self._telemetry_refs(),
                )
            self._telemetry_models.pop(key, None)
        self._telemetry_event(
            "agent.model.completed",
            attributes={
                "agent.status": "completed",
                "gen_ai.provider.name": usage.get("provider") if usage else None,
                "gen_ai.response.model": usage.get("model") if usage else None,
            },
            refs=self._telemetry_refs(),
        )

    def resume(self, *, reason: str = "execution_resumed") -> AgentRun:
        run, attempt = self.ensure_started()
        with self.store.transaction() as connection:
            current = self.store.get_agent_run(self.workspace_id, run.id, connection=connection)
            current_attempt = self.store.get_run_attempt(self.workspace_id, attempt.id, connection=connection)
            if current.state in _TERMINAL_RUN_STATES:
                self.run, self.attempt = current, current_attempt
                return current
            if current.state in {"waiting_user", "waiting_resource", "interrupted", "unknown"}:
                current = self.store.transition_agent_run(
                    self.workspace_id,
                    run.id,
                    "running",
                    stage="running",
                    now=utc_now(),
                    connection=connection,
                )
            if current_attempt.status in {"waiting", "interrupted", "unknown"}:
                current_attempt = self.store.transition_run_attempt(
                    self.workspace_id,
                    attempt.id,
                    "running",
                    now=utc_now(),
                    connection=connection,
                )
            self._append_in_tx(
                connection,
                "run.resumed",
                f"run.resumed:{reason}",
                attempt=current_attempt,
                payload={"reason": reason},
                status="started",
            )
            self.run, self.attempt = current, current_attempt
            self._telemetry_wait_end(current.updated_at)
            self._telemetry_ensure_started()
            self._telemetry_event(
                "agent.run.resumed",
                attributes={"agent.status": "running"},
                refs=self._telemetry_refs(),
            )
            return current

    def wait_for_user(self, *, reason: str, decision_request_id: str | None = None) -> AgentRun:
        run, attempt = self.ensure_started()
        with self.store.transaction() as connection:
            current = self.store.get_agent_run(self.workspace_id, run.id, connection=connection)
            if current.state in _TERMINAL_RUN_STATES:
                self.run = current
                self.attempt = self.store.get_run_attempt(self.workspace_id, attempt.id, connection=connection)
                self._telemetry_finish(current.state, ended_at=current.finished_at)
                return current
            if current.state == "running":
                current = self.store.transition_agent_run(
                    self.workspace_id,
                    run.id,
                    "waiting_user",
                    stage="waiting",
                    waiting_reason=reason,
                    now=utc_now(),
                    connection=connection,
                )
            current_attempt = self.store.get_run_attempt(self.workspace_id, attempt.id, connection=connection)
            if current_attempt.status == "running":
                current_attempt = self.store.transition_run_attempt(
                    self.workspace_id,
                    attempt.id,
                    "waiting",
                    now=utc_now(),
                    connection=connection,
                )
            if decision_request_id:
                current = self.store.update_agent_run_links(
                    self.workspace_id,
                    run.id,
                    decision_request_id=decision_request_id,
                    connection=connection,
                )
            self._append_in_tx(
                connection,
                "run.waiting",
                f"run.waiting:user:{decision_request_id or reason}",
                attempt=current_attempt,
                payload={"reason": reason},
                refs={"decision_request_id": decision_request_id} if decision_request_id else None,
                status="waiting",
            )
            self.run, self.attempt = current, current_attempt
            self._telemetry_ensure_started()
            self._telemetry_wait_start(current.updated_at)
            self._telemetry_event(
                "agent.decision.waiting",
                attributes={"agent.status": "waiting", "agent.stage": "waiting_user"},
                refs=self._telemetry_refs(extra={"decision_request_id": decision_request_id} if decision_request_id else None),
            )
            return current

    def wait_for_resource(
        self,
        *,
        reason: str,
        job_id: str | None = None,
        device_request_id: str | None = None,
    ) -> AgentRun:
        """Pause the run and bind the exact device request when known.

        The request ID is an existing device scheduler fact. It is copied into
        the AgentRun link and event references for read-only projection. The
        bridge never creates or mutates a scheduler request.
        """
        run, attempt = self.ensure_started()
        with self.store.transaction() as connection:
            current = self.store.get_agent_run(self.workspace_id, run.id, connection=connection)
            if current.state in _TERMINAL_RUN_STATES:
                return current
            if current.state == "running":
                current = self.store.transition_agent_run(
                    self.workspace_id,
                    run.id,
                    "waiting_resource",
                    stage="waiting_resource",
                    waiting_reason=reason,
                    now=utc_now(),
                    connection=connection,
                )
            current_attempt = self.store.get_run_attempt(self.workspace_id, attempt.id, connection=connection)
            if current_attempt.status == "running":
                current_attempt = self.store.transition_run_attempt(
                    self.workspace_id, attempt.id, "waiting", now=utc_now(), connection=connection
                )
            if job_id or device_request_id:
                current = self.store.update_agent_run_links(
                    self.workspace_id,
                    run.id,
                    **({"current_job_id": job_id} if job_id else {}),
                    **({"current_device_request_id": device_request_id} if device_request_id else {}),
                    connection=connection,
                )
            wait_payload = {"reason": reason}
            wait_refs = {}
            if job_id:
                wait_payload["job_id"] = job_id
                wait_refs["job_id"] = job_id
            if device_request_id:
                wait_payload["device_request_id"] = device_request_id
                wait_refs["device_request_id"] = device_request_id
            self._append_in_tx(
                connection,
                "run.waiting",
                f"run.waiting:resource:{device_request_id or job_id or reason}",
                attempt=current_attempt,
                payload=wait_payload,
                refs=wait_refs or None,
                status="waiting",
            )
            self.run = current
            self.attempt = current_attempt
            self._telemetry_ensure_started()
            self._telemetry_wait_start(current.updated_at)
            self._telemetry_event(
                "agent.resource.waiting",
                attributes={"agent.status": "waiting", "agent.stage": "waiting_resource"},
                refs=self._telemetry_refs(extra={"job_id": job_id} if job_id else None),
            )
            return current

    def bind_business_facts(
        self,
        *,
        job_id: str | None = None,
        job_status: str | None = None,
        job_failure: str | None = None,
        job_queued_at: datetime | None = None,
        job_started_at: datetime | None = None,
        timeline_version_id: str | None = None,
    ) -> None:
        """Attach already-verified JobRun/TimelineVersion facts to the run."""
        run, attempt = self.ensure_started()
        if not job_id and not timeline_version_id:
            return
        with self.store.transaction() as connection:
            current = self.store.get_agent_run(self.workspace_id, run.id, connection=connection)
            if job_id:
                step_id = f"agent_step_job_{_digest(f'{run.id}:{job_id}')}"
                try:
                    step = self.store.get_agent_step(self.workspace_id, step_id, connection=connection)
                except KeyError:
                    steps = self.store.list_agent_steps(self.workspace_id, attempt.id, connection=connection)
                    job_step_status = "succeeded" if job_status == "succeeded" else "failed" if job_status in {"failed", "cancelled"} else "unknown" if job_status == "interrupted" else "waiting"
                    step = AgentStep(
                        id=step_id,
                        run_id=run.id,
                        attempt_id=attempt.id,
                        parent_step_id=None,
                        sequence=len(steps) + 1,
                        kind="job_run",
                        title="后台制作作业",
                        status=job_step_status,
                        progress=100 if job_status == "succeeded" else 0,
                        summary={"job_id": job_id, "status": job_status or "unknown"},
                        job_id=job_id,
                        error={"reason": job_failure or "后台作业未完成"} if job_step_status in {"failed", "unknown"} else None,
                        started_at=utc_now(),
                        finished_at=utc_now() if job_step_status in _TERMINAL_STEP_STATES else None,
                        created_at=utc_now(),
                        updated_at=utc_now(),
                    )
                    self.store.create_agent_step(step, connection=connection)
                else:
                    job_step_status = "succeeded" if job_status == "succeeded" else "failed" if job_status in {"failed", "cancelled"} else "unknown" if job_status == "interrupted" else "waiting"
                    if step.status != job_step_status and step.status not in _TERMINAL_STEP_STATES:
                        step = self.store.transition_agent_step(
                            self.workspace_id,
                            step.id,
                            job_step_status,
                            progress=100 if job_step_status == "succeeded" else 0,
                            summary={"job_id": job_id, "status": job_status or "unknown"},
                            error={"reason": job_failure or "后台作业未完成"}
                            if job_step_status in {"failed", "unknown"} else None,
                            now=utc_now(),
                            connection=connection,
                        )
                if job_id not in self._telemetry_jobs and self.attempt is not None:
                    try:
                        self._telemetry_jobs[job_id] = self.telemetry.start_span(
                            run_id=self.run_id,
                            attempt_id=self.attempt.id,
                            trace_id=self.attempt.trace_id,
                            name="job_run",
                            kind="job",
                            parent=self._telemetry_attempt,
                            step_id=step.id,
                            attributes={"job.kind": "creation", "job.status": job_status or "waiting"},
                            refs=self._telemetry_refs(step=step, extra={"job_id": job_id}),
                            started_at=step.started_at or utc_now(),
                        )
                    except Exception:
                        self._telemetry_jobs.pop(job_id, None)
                event_status = job_status or "unknown"
                self._append_in_tx(connection, "job.created", f"job.created:{job_id}", attempt=attempt, step=step, payload={"job_id": job_id}, refs={"job_id": job_id}, status="created")
                event_type = {"succeeded": "job.completed", "failed": "job.failed", "interrupted": "job.unknown", "cancelled": "job.failed"}.get(job_status, "job.progress")
                self._append_in_tx(connection, event_type, f"job.state:{job_id}:{event_status}", attempt=attempt, step=step, payload={"job_id": job_id, "status": event_status, **({"failure": job_failure} if job_failure else {})}, refs={"job_id": job_id}, status=event_status)
                if current.current_job_id != job_id:
                    current = self.store.update_agent_run_links(self.workspace_id, run.id, current_job_id=job_id, connection=connection)
                job_span = self._telemetry_jobs.get(job_id)
                if job_queued_at is not None and job_started_at is not None:
                    try:
                        self.telemetry.record_job_queue_delay(
                            run_id=self.run_id,
                            job_id=job_id,
                            queued_at=job_queued_at,
                            started_at=job_started_at,
                        )
                    except Exception:
                        pass
                if job_span is not None and job_status in {"succeeded", "failed", "cancelled", "interrupted", "unknown"}:
                    job_span.finish(
                        self._telemetry_status(job_status),
                        attributes={"job.status": job_status},
                    )
                    self._telemetry_jobs.pop(job_id, None)
                elif job_span is not None:
                    self._telemetry_event(
                        "agent.job.state",
                        span=job_span,
                        attributes={"job.status": job_status or "waiting"},
                        refs=self._telemetry_refs(step=step, extra={"job_id": job_id}),
                    )
            if timeline_version_id:
                step_id = f"agent_step_timeline_{_digest(f'{run.id}:{timeline_version_id}')}"
                try:
                    step = self.store.get_agent_step(self.workspace_id, step_id, connection=connection)
                except KeyError:
                    steps = self.store.list_agent_steps(self.workspace_id, attempt.id, connection=connection)
                    step = AgentStep(
                        id=step_id,
                        run_id=run.id,
                        attempt_id=attempt.id,
                        parent_step_id=None,
                        sequence=len(steps) + 1,
                        kind="timeline_edit",
                        title="提交时间线版本",
                        status="succeeded",
                        progress=100,
                        summary={"timeline_version_id": timeline_version_id},
                        timeline_version_id=timeline_version_id,
                        started_at=utc_now(),
                        finished_at=utc_now(),
                        created_at=utc_now(),
                        updated_at=utc_now(),
                    )
                    self.store.create_agent_step(step, connection=connection)
                if timeline_version_id not in self._telemetry_timelines and self.attempt is not None:
                    try:
                        self._telemetry_timelines[timeline_version_id] = self.telemetry.start_span(
                            run_id=self.run_id,
                            attempt_id=self.attempt.id,
                            trace_id=self.attempt.trace_id,
                            name="timeline_edit",
                            kind="timeline",
                            parent=self._telemetry_attempt,
                            step_id=step.id,
                            attributes={"agent.stage": "timeline_commit"},
                            refs=self._telemetry_refs(step=step, extra={"timeline_version_id": timeline_version_id}),
                            started_at=step.started_at or utc_now(),
                        )
                    except Exception:
                        self._telemetry_timelines.pop(timeline_version_id, None)
                self._append_in_tx(connection, "timeline.committed", f"timeline.committed:{timeline_version_id}", attempt=attempt, step=step, payload={"timeline_version_id": timeline_version_id}, refs={"timeline_version_id": timeline_version_id}, status="committed")
                timeline_span = self._telemetry_timelines.pop(timeline_version_id, None)
                if timeline_span is not None:
                    timeline_span.finish("ok", attributes={"agent.status": "committed"})
                if current.current_timeline_version_id != timeline_version_id:
                    current = self.store.update_agent_run_links(self.workspace_id, run.id, current_timeline_version_id=timeline_version_id, connection=connection)
            self.run = current
            self.attempt = self.store.get_run_attempt(self.workspace_id, attempt.id, connection=connection)
            self._telemetry_ensure_started()

    def finish(self, status: str, *, failure: dict[str, object] | None = None, unknown_result: dict[str, object] | None = None, usage: dict[str, object] | None = None, job_id: str | None = None, timeline_version_id: str | None = None) -> AgentRun:
        run, attempt = self.ensure_started()
        target = {"succeeded": "succeeded", "failed": "failed", "cancelled": "cancelled", "unknown": "unknown"}.get(status)
        if target is None:
            raise ValueError(f"未知 AgentRun 结束状态 {status}")
        with self.store.transaction() as connection:
            current = self.store.get_agent_run(self.workspace_id, run.id, connection=connection)
            if current.state in _TERMINAL_RUN_STATES:
                self.run = current
                return current
            current_attempt = self.store.get_run_attempt(self.workspace_id, attempt.id, connection=connection)
            if current.state in {"waiting_user", "waiting_resource"} and target != "cancelled":
                current = self.store.transition_agent_run(self.workspace_id, run.id, "running", stage="running", now=utc_now(), connection=connection)
            if current_attempt.status == "waiting" and target != "cancelled":
                current_attempt = self.store.transition_run_attempt(self.workspace_id, attempt.id, "running", now=utc_now(), connection=connection)
            attempt_updates = {"failure": failure} if failure is not None else {}
            usage_delta = None
            if usage is not None:
                attempt_updates["usage"], usage_delta = _merge_runtime_usage(current_attempt.usage, usage)
            current_attempt = self.store.transition_run_attempt(
                self.workspace_id,
                attempt.id,
                target,
                **attempt_updates,
                now=utc_now(),
                connection=connection,
            ) if current_attempt.status != target else current_attempt
            current = self.store.transition_agent_run(self.workspace_id, run.id, target, stage=target, progress=100 if target == "succeeded" else current.progress, failure=failure, unknown_result=unknown_result, now=utc_now(), connection=connection)
            if job_id or timeline_version_id:
                link_updates = {}
                if job_id:
                    link_updates["current_job_id"] = job_id
                if timeline_version_id:
                    link_updates["current_timeline_version_id"] = timeline_version_id
                current = self.store.update_agent_run_links(
                    self.workspace_id,
                    run.id,
                    **link_updates,
                    connection=connection,
                )
            event_type = {"succeeded": "run.succeeded", "failed": "run.failed", "cancelled": "run.cancelled", "unknown": "run.failed"}[target]
            self._append_in_tx(connection, event_type, f"run.terminal:{target}", attempt=current_attempt, payload={"state": target, **({"failure": failure} if failure else {}), **({"unknown": unknown_result} if unknown_result else {})}, status=target)
            self.run = current
            self.attempt = current_attempt
            if usage_delta is not None:
                record_telemetry_usage(
                    self.telemetry,
                    run_id=current.id,
                    attempt_id=current_attempt.id,
                    usage=usage_delta,
                    occurred_at=current.finished_at,
                )
            self._telemetry_event(
                "agent.run.terminal",
                attributes={"agent.outcome": target, "agent.status": target},
                refs=self._telemetry_refs(),
                occurred_at=current.finished_at,
            )
            if target in {"failed", "cancelled", "unknown"}:
                self.telemetry.record_log(
                    "error" if target == "failed" else "warn",
                    f"agent.run.{target}",
                    run_id=current.id,
                    attributes={"agent.outcome": target},
                    refs=self._telemetry_refs(),
                    occurred_at=current.finished_at,
                )
            self._telemetry_finish(target, ended_at=current.finished_at)
            return current


def assistant_run_failure(cause: object, budget_block_reason: object) -> dict[str, object]:
    """Record the same bounded host decision on live failure and durable reconciliation."""
    failure: dict[str, object] = {"cause": cause}
    if cause == "model_budget_blocked" and budget_block_reason in ("limit_exceeded", "rate_unavailable"):
        failure["budget_block_reason"] = budget_block_reason
    return failure


def run_with_agent_run(
    runner: Callable[..., object],
    *,
    store,
    kind: str,
    runner_args: tuple[object, ...],
    runner_kwargs: dict[str, object],
    local_execution: bool = False,
) -> object:
    """Run an assistant entry point while preserving its legacy callback."""
    turn_id = runner_kwargs.get("turn_id")
    if not isinstance(turn_id, str) or not turn_id:
        return runner(*runner_args, **runner_kwargs)
    parent_run_id = runner_kwargs.get("_agent_parent_run_id")
    message = str(runner_kwargs.get("message") or "")
    bridge = AgentRunRuntimeBridge(
        store,
        workspace_id=str(runner_kwargs["workspace_id"]),
        turn_id=turn_id,
        message=message,
        kind=kind,
        conversation_id=str(runner_kwargs["conversation_id"]) if runner_kwargs.get("conversation_id") else None,
        creation_task_id=str(runner_kwargs["task_id"]) if runner_kwargs.get("task_id") else None,
        caller_user_id=str(runner_kwargs["caller_user_id"]) if runner_kwargs.get("caller_user_id") else None,
        parent_run_id=str(parent_run_id) if parent_run_id else None,
    )
    bridge.ensure_started()
    original = runner_kwargs.get("on_event")
    if callable(original):
        original({
            "type": "agent_run_attached",
            "turn_id": turn_id,
            "agent_run_id": bridge.run_id,
        })

    def on_event(event: dict[str, object]) -> None:
        bridge.observe(event)
        if callable(original):
            original(event)

    values = dict(runner_kwargs)
    values.pop("_agent_parent_run_id", None)
    values["on_event"] = on_event
    try:
        result = runner(*runner_args, **values)
    except Exception as exc:
        name = type(exc).__name__
        if name == "AssistantStopped":
            bridge.finish("cancelled")
        elif name == "AssistantUnavailable":
            usage = None if local_execution else _runtime_usage(getattr(exc, "runtime_receipt", None))
            failure = assistant_run_failure(str(getattr(exc, "cause", "unknown")), getattr(exc, "budget_block_reason", None))
            bridge.finish("failed", failure=failure, usage=usage)
        else:
            bridge.finish("unknown", unknown_result={"reason": "runtime_exception", "exception": name})
        raise
    # A deterministic application call has no model response or provider usage.
    # Its actual version and terminal state are bound by turn finalization.
    if not local_execution:
        bridge.record_runtime_result(result)
    # Assistant task/home runners return ``(reply, preview)``. Keep the
    # business preview shape intact while carrying the runtime identity in
    # the existing receipt path. Leave a missing preview untouched so the
    # legacy runner contract remains unchanged.
    if isinstance(result, tuple) and len(result) == 2:
        answer, preview = result
        if not isinstance(preview, dict):
            return result
        preview = {**preview, "agent_run_id": bridge.run_id}
        return answer, preview
    return result

