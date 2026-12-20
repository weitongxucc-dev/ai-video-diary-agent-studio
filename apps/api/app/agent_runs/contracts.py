"""Durable AgentRun contracts.

The contracts in this module describe product run facts. They deliberately do
not contain provider-specific tracing, UI labels, or model private reasoning.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Literal

from app.models import utc_now
from app.persistence_json import _json_object


AgentRunKind = Literal[
    "conversation",
    "creation",
    "edit",
    "material_analysis",
    "publish",
    "automation",
    "recovery",
]
AgentRunSource = Literal[
    "desktop",
    "mobile",
    "conversation",
    "scheduled_task",
    "automation",
    "system",
]
AgentRunState = Literal[
    "created",
    "planning",
    "running",
    "waiting_user",
    "waiting_resource",
    "interrupted",
    "unknown",
    "succeeded",
    "failed",
    "cancelled",
]
RunAttemptStatus = Literal[
    "created",
    "running",
    "waiting",
    "succeeded",
    "failed",
    "cancelled",
    "interrupted",
    "unknown",
]
AgentStepKind = Literal[
    "understand",
    "plan",
    "retrieve",
    "material_analysis",
    "model_call",
    "tool_call",
    "job_run",
    "decision",
    "timeline_edit",
    "render",
    "observe_output",
    "evaluate",
]
AgentStepStatus = Literal[
    "pending",
    "running",
    "waiting",
    "succeeded",
    "failed",
    "skipped",
    "unknown",
]
ToolReceiptStatus = Literal[
    "requested",
    "started",
    "succeeded",
    "failed",
    "cancelled",
    "unknown",
]
ToolEffect = Literal[
    "none",
    "read",
    "created",
    "modified",
    "published",
    "scheduled",
]
DecisionRequestKind = Literal[
    "approval",
    "input",
    "selection",
    "permission",
    "repair",
    "publish_confirmation",
]
DecisionRequestStatus = Literal["open", "answered", "expired", "cancelled"]
EventVisibility = Literal["user", "workspace", "diagnostic"]


AGENT_RUN_KINDS = frozenset(
    {"conversation", "creation", "edit", "material_analysis", "publish", "automation", "recovery"}
)
AGENT_RUN_SOURCES = frozenset(
    {"desktop", "mobile", "conversation", "scheduled_task", "automation", "system"}
)
AGENT_RUN_STATES = frozenset(
    {
        "created",
        "planning",
        "running",
        "waiting_user",
        "waiting_resource",
        "interrupted",
        "unknown",
        "succeeded",
        "failed",
        "cancelled",
    }
)
RUN_ATTEMPT_STATUSES = frozenset(
    {"created", "running", "waiting", "succeeded", "failed", "cancelled", "interrupted", "unknown"}
)
AGENT_STEP_KINDS = frozenset(
    {
        "understand",
        "plan",
        "retrieve",
        "material_analysis",
        "model_call",
        "tool_call",
        "job_run",
        "decision",
        "timeline_edit",
        "render",
        "observe_output",
        "evaluate",
    }
)
AGENT_STEP_STATUSES = frozenset(
    {"pending", "running", "waiting", "succeeded", "failed", "skipped", "unknown"}
)
TOOL_RECEIPT_STATUSES = frozenset(
    {"requested", "started", "succeeded", "failed", "cancelled", "unknown"}
)
TOOL_EFFECTS = frozenset({"none", "read", "created", "modified", "published", "scheduled"})
DECISION_REQUEST_KINDS = frozenset(
    {"approval", "input", "selection", "permission", "repair", "publish_confirmation"}
)
DECISION_REQUEST_STATUSES = frozenset({"open", "answered", "expired", "cancelled"})
EVENT_VISIBILITIES = frozenset({"user", "workspace", "diagnostic"})

STANDARD_AGENT_EVENT_TYPES = frozenset(
    {
        "run.created",
        "run.started",
        "planning.started",
        "planning.completed",
        "model.requested",
        "model.completed",
        "retrieval.started",
        "retrieval.completed",
        "tool.requested",
        "tool.started",
        "tool.progress",
        "tool.completed",
        "tool.failed",
        "decision.requested",
        "decision.responded",
        "decision.expired",
        "job.created",
        "job.started",
        "job.progress",
        "job.completed",
        "job.failed",
        "job.unknown",
        "timeline.proposed",
        "timeline.committed",
        "output.observed",
        "evaluation.recorded",
        "run.waiting",
        "run.resumed",
        "run.succeeded",
        "run.failed",
        "run.cancelled",
    }
)


_UNSET = object()


def _required_text(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} 不能为空")
    return value


def _optional_text(value: object, field_name: str) -> str | None:
    if value is None:
        return None
    return _required_text(value, field_name)


def _string_list(value: object, field_name: str) -> list[str]:
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item.strip() for item in value
    ):
        raise ValueError(f"{field_name} 必须是非空字符串列表或空列表")
    return list(value)


def _object(value: object, field_name: str, *, allow_none: bool = False) -> dict[str, object] | None:
    if value is None and allow_none:
        return None
    if not isinstance(value, dict):
        raise ValueError(f"{field_name} 必须是对象")
    _json_object(value)
    return dict(value)


def _optional_datetime(value: object, field_name: str) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, datetime):
        raise ValueError(f"{field_name} 必须是时间")
    return value


def _validate_progress(progress: int) -> None:
    if not isinstance(progress, int) or isinstance(progress, bool) or not 0 <= progress <= 100:
        raise ValueError("进度必须是 0 到 100 之间的整数")


def _validate_revision(revision: int) -> None:
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
        raise ValueError("修订号必须从 1 开始")


def _validate_common_identity(*, id: str, workspace_id: str) -> None:
    _required_text(id, "ID")
    _required_text(workspace_id, "工作区")


@dataclass(frozen=True)
class AgentRun:
    id: str
    workspace_id: str
    kind: AgentRunKind
    source: AgentRunSource
    title: str
    goal_summary: str
    state: AgentRunState = "created"
    stage: str = "created"
    progress: int = 0
    needs_user_action: bool = False
    waiting_reason: str | None = None
    conversation_id: str | None = None
    automation_id: str | None = None
    automation_run_id: str | None = None
    creation_request_id: str | None = None
    creation_task_id: str | None = None
    parent_run_id: str | None = None
    idempotency_key: str = ""
    authorization_ref: str | None = None
    current_attempt_id: str | None = None
    current_step_id: str | None = None
    current_job_id: str | None = None
    current_device_request_id: str | None = None
    current_timeline_version_id: str | None = None
    decision_request_id: str | None = None
    input_refs: list[str] = field(default_factory=list)
    output_refs: list[str] = field(default_factory=list)
    failure: dict[str, object] | None = None
    unknown_result: dict[str, object] | None = None
    trace_group_id: str = ""
    created_by: str = ""
    created_at: datetime = field(default_factory=utc_now)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    updated_at: datetime = field(default_factory=utc_now)
    revision: int = 1

    def __post_init__(self) -> None:
        validate_agent_run(self)

    def transition(
        self,
        state: AgentRunState,
        *,
        stage: str | None = None,
        progress: int | None = None,
        waiting_reason: str | None | object = _UNSET,
        failure: dict[str, object] | None | object = _UNSET,
        unknown_result: dict[str, object] | None | object = _UNSET,
        needs_user_action: bool | None = None,
        now: datetime | None = None,
    ) -> "AgentRun":
        now = now or utc_now()
        allowed = {
            "created": {"planning", "cancelled"},
            "planning": {"running", "cancelled"},
            "running": {
                "waiting_user",
                "waiting_resource",
                "interrupted",
                "unknown",
                "succeeded",
                "failed",
                "cancelled",
            },
            "waiting_user": {"running", "cancelled"},
            "waiting_resource": {"running", "failed", "cancelled"},
            "interrupted": {"running", "cancelled"},
            "unknown": {"running", "succeeded", "failed", "cancelled"},
            "succeeded": set(),
            "failed": set(),
            "cancelled": set(),
        }
        if state not in AGENT_RUN_STATES:
            raise ValueError(f"未知 AgentRun 状态 {state}")
        if state == self.state:
            raise ValueError(f"AgentRun 已经处于 {state}")
        if state not in allowed[self.state]:
            raise ValueError(f"AgentRun 不能从 {self.state} 转为 {state}")
        next_waiting_reason = self.waiting_reason if waiting_reason is _UNSET else waiting_reason
        next_failure = self.failure if failure is _UNSET else failure
        next_unknown = self.unknown_result if unknown_result is _UNSET else unknown_result
        if state not in {"waiting_user", "waiting_resource"}:
            next_waiting_reason = None
        if state != "failed":
            next_failure = None
        if state != "unknown":
            next_unknown = None
        next_needs_user_action = (
            state == "waiting_user" if needs_user_action is None else needs_user_action
        )
        next_started_at = self.started_at
        if next_started_at is None and state in {"planning", "running"}:
            next_started_at = now
        next_finished_at = now if state in {"succeeded", "failed", "cancelled"} else None
        return replace(
            self,
            state=state,
            stage=stage or self.stage,
            progress=self.progress if progress is None else progress,
            needs_user_action=next_needs_user_action,
            waiting_reason=next_waiting_reason,
            failure=next_failure,
            unknown_result=next_unknown,
            started_at=next_started_at,
            finished_at=next_finished_at,
            updated_at=now,
            revision=self.revision + 1,
        )


def validate_agent_run(run: AgentRun) -> None:
    _validate_common_identity(id=run.id, workspace_id=run.workspace_id)
    if run.kind not in AGENT_RUN_KINDS:
        raise ValueError(f"未知 AgentRun 类型 {run.kind}")
    if run.source not in AGENT_RUN_SOURCES:
        raise ValueError(f"未知 AgentRun 来源 {run.source}")
    _required_text(run.title, "运行标题")
    _required_text(run.goal_summary, "目标摘要")
    if run.state not in AGENT_RUN_STATES:
        raise ValueError(f"未知 AgentRun 状态 {run.state}")
    _required_text(run.stage, "运行阶段")
    _validate_progress(run.progress)
    if not isinstance(run.needs_user_action, bool):
        raise ValueError("needs_user_action 必须是布尔值")
    _optional_text(run.waiting_reason, "等待原因")
    for name in (
        "conversation_id",
        "automation_id",
        "automation_run_id",
        "creation_request_id",
        "creation_task_id",
        "parent_run_id",
        "authorization_ref",
        "current_attempt_id",
        "current_step_id",
        "current_job_id",
        "current_device_request_id",
        "current_timeline_version_id",
        "decision_request_id",
    ):
        _optional_text(getattr(run, name), name)
    _required_text(run.idempotency_key, "幂等键")
    _string_list(run.input_refs, "输入引用")
    _string_list(run.output_refs, "输出引用")
    _object(run.failure, "失败信息", allow_none=True)
    _object(run.unknown_result, "未知结果", allow_none=True)
    _required_text(run.trace_group_id, "轨迹组")
    _required_text(run.created_by, "创建者")
    for name in ("created_at", "updated_at"):
        if not isinstance(getattr(run, name), datetime):
            raise ValueError(f"{name} 必须是时间")
    _optional_datetime(run.started_at, "started_at")
    _optional_datetime(run.finished_at, "finished_at")
    _validate_revision(run.revision)
    if run.state in {"waiting_user", "waiting_resource"} and not run.waiting_reason:
        raise ValueError("等待状态必须包含等待原因")
    if run.state == "failed" and not run.failure:
        raise ValueError("失败状态必须包含失败信息")
    if run.state == "unknown" and not run.unknown_result:
        raise ValueError("结果未知状态必须包含未知结果信息")
    if run.state == "waiting_user" and not run.needs_user_action:
        raise ValueError("等待用户状态必须标记需要用户处理")
    if run.state not in {"waiting_user", "waiting_resource"} and run.waiting_reason:
        raise ValueError("非等待状态不能保留等待原因")


@dataclass(frozen=True)
class RunAttempt:
    id: str
    run_id: str
    workspace_id: str
    attempt_number: int
    parent_attempt_id: str | None = None
    trace_id: str = ""
    status: RunAttemptStatus = "created"
    executor_kind: str = ""
    runtime_version: str = ""
    input_digest: str = ""
    output_digest: str | None = None
    resume_from_event_id: str | None = None
    checkpoint_ref: str | None = None
    current_step_id: str | None = None
    last_heartbeat_at: datetime | None = None
    usage: dict[str, object] | None = None
    failure: dict[str, object] | None = None
    created_at: datetime = field(default_factory=utc_now)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    updated_at: datetime = field(default_factory=utc_now)
    revision: int = 1

    def __post_init__(self) -> None:
        validate_run_attempt(self)


def validate_run_attempt(attempt: RunAttempt) -> None:
    for name, value in (("ID", attempt.id), ("运行 ID", attempt.run_id), ("工作区", attempt.workspace_id),
                        ("trace ID", attempt.trace_id), ("执行器", attempt.executor_kind),
                        ("运行时版本", attempt.runtime_version), ("输入摘要", attempt.input_digest)):
        _required_text(value, name)
    if not isinstance(attempt.attempt_number, int) or isinstance(attempt.attempt_number, bool) or attempt.attempt_number < 1:
        raise ValueError("尝试编号必须从 1 开始")
    if attempt.status not in RUN_ATTEMPT_STATUSES:
        raise ValueError(f"未知执行尝试状态 {attempt.status}")
    for name in ("parent_attempt_id", "output_digest", "resume_from_event_id", "checkpoint_ref", "current_step_id"):
        _optional_text(getattr(attempt, name), name)
    _object(attempt.usage, "用量", allow_none=True)
    _object(attempt.failure, "失败信息", allow_none=True)
    for name in ("created_at", "updated_at"):
        if not isinstance(getattr(attempt, name), datetime):
            raise ValueError(f"{name} 必须是时间")
    _optional_datetime(attempt.last_heartbeat_at, "last_heartbeat_at")
    _optional_datetime(attempt.started_at, "started_at")
    _optional_datetime(attempt.finished_at, "finished_at")
    _validate_revision(attempt.revision)


@dataclass(frozen=True)
class AgentStep:
    id: str
    run_id: str
    attempt_id: str
    parent_step_id: str | None
    sequence: int
    kind: AgentStepKind
    title: str
    status: AgentStepStatus = "pending"
    progress: int = 0
    summary: dict[str, object] = field(default_factory=dict)
    input_refs: list[str] = field(default_factory=list)
    output_refs: list[str] = field(default_factory=list)
    tool_receipt_id: str | None = None
    job_id: str | None = None
    decision_request_id: str | None = None
    creation_task_id: str | None = None
    timeline_version_id: str | None = None
    retry_of_step_id: str | None = None
    child_count: int = 0
    error: dict[str, object] | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_ms: int | None = None
    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)
    revision: int = 1

    def __post_init__(self) -> None:
        validate_agent_step(self)


def validate_agent_step(step: AgentStep) -> None:
    for name, value in (("ID", step.id), ("运行 ID", step.run_id), ("尝试 ID", step.attempt_id), ("步骤标题", step.title)):
        _required_text(value, name)
    _optional_text(step.parent_step_id, "父步骤 ID")
    if not isinstance(step.sequence, int) or isinstance(step.sequence, bool) or step.sequence < 1:
        raise ValueError("步骤序号必须从 1 开始")
    if step.kind not in AGENT_STEP_KINDS:
        raise ValueError(f"未知步骤类型 {step.kind}")
    if step.status not in AGENT_STEP_STATUSES:
        raise ValueError(f"未知步骤状态 {step.status}")
    _validate_progress(step.progress)
    _object(step.summary, "步骤摘要")
    _string_list(step.input_refs, "步骤输入引用")
    _string_list(step.output_refs, "步骤输出引用")
    for name in ("tool_receipt_id", "job_id", "decision_request_id", "creation_task_id", "timeline_version_id", "retry_of_step_id"):
        _optional_text(getattr(step, name), name)
    if not isinstance(step.child_count, int) or isinstance(step.child_count, bool) or step.child_count < 0:
        raise ValueError("子步骤数量不能为负数")
    _object(step.error, "步骤错误", allow_none=True)
    if step.duration_ms is not None and (
        not isinstance(step.duration_ms, int)
        or isinstance(step.duration_ms, bool)
        or step.duration_ms < 0
    ):
        raise ValueError("步骤耗时不能为负数")
    for name in ("created_at", "updated_at"):
        if not isinstance(getattr(step, name), datetime):
            raise ValueError(f"{name} 必须是时间")
    _optional_datetime(step.started_at, "started_at")
    _optional_datetime(step.finished_at, "finished_at")
    _validate_revision(step.revision)


@dataclass(frozen=True)
class ToolReceipt:
    id: str
    run_id: str
    attempt_id: str
    step_id: str
    invocation_id: str
    tool_name: str
    tool_version: str
    capability_id: str
    request_digest: str
    input_summary: dict[str, object] = field(default_factory=dict)
    input_refs: list[str] = field(default_factory=list)
    status: ToolReceiptStatus = "requested"
    effect: ToolEffect = "none"
    output_summary: dict[str, object] = field(default_factory=dict)
    output_refs: list[str] = field(default_factory=list)
    business_refs: list[str] = field(default_factory=list)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_ms: int | None = None
    retry_count: int = 0
    failure_reason: str | None = None
    impact: str | None = None
    repair_action: str | None = None
    permission_scope: dict[str, object] = field(default_factory=dict)
    idempotency_key: str = ""
    created_at: datetime = field(default_factory=utc_now)
    revision: int = 1

    def __post_init__(self) -> None:
        validate_tool_receipt(self)


def validate_tool_receipt(receipt: ToolReceipt) -> None:
    for name, value in (("ID", receipt.id), ("运行 ID", receipt.run_id), ("尝试 ID", receipt.attempt_id),
                        ("步骤 ID", receipt.step_id), ("调用 ID", receipt.invocation_id),
                        ("工具名", receipt.tool_name), ("工具版本", receipt.tool_version),
                        ("能力 ID", receipt.capability_id), ("请求摘要", receipt.request_digest),
                        ("幂等键", receipt.idempotency_key)):
        _required_text(value, name)
    _object(receipt.input_summary, "工具输入摘要")
    _string_list(receipt.input_refs, "工具输入引用")
    if receipt.status not in TOOL_RECEIPT_STATUSES:
        raise ValueError(f"未知工具回执状态 {receipt.status}")
    if receipt.effect not in TOOL_EFFECTS:
        raise ValueError(f"未知工具效果 {receipt.effect}")
    _object(receipt.output_summary, "工具输出摘要")
    _string_list(receipt.output_refs, "工具输出引用")
    _string_list(receipt.business_refs, "业务引用")
    if receipt.duration_ms is not None and (
        not isinstance(receipt.duration_ms, int)
        or isinstance(receipt.duration_ms, bool)
        or receipt.duration_ms < 0
    ):
        raise ValueError("工具耗时不能为负数")
    if not isinstance(receipt.retry_count, int) or isinstance(receipt.retry_count, bool) or receipt.retry_count < 0:
        raise ValueError("工具重试次数不能为负数")
    for name in ("failure_reason", "impact", "repair_action"):
        _optional_text(getattr(receipt, name), name)
    _object(receipt.permission_scope, "权限范围")
    _optional_datetime(receipt.started_at, "started_at")
    _optional_datetime(receipt.finished_at, "finished_at")
    if not isinstance(receipt.created_at, datetime):
        raise ValueError("created_at 必须是时间")
    _validate_revision(receipt.revision)
    if receipt.status == "failed" and not receipt.failure_reason:
        raise ValueError("工具失败回执必须包含失败原因")


@dataclass(frozen=True)
class DecisionRequest:
    id: str
    workspace_id: str
    run_id: str
    attempt_id: str
    step_id: str
    kind: DecisionRequestKind
    title: str
    question: str
    context_summary: dict[str, object] = field(default_factory=dict)
    target_refs: list[str] = field(default_factory=list)
    impact_summary: dict[str, object] = field(default_factory=dict)
    options: list[dict[str, object]] = field(default_factory=list)
    default_option_id: str | None = None
    status: DecisionRequestStatus = "open"
    response: dict[str, object] | None = None
    requested_by: str = ""
    required_authority: str = ""
    blocking: bool = True
    expires_at: datetime | None = None
    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)
    revision: int = 1

    def __post_init__(self) -> None:
        validate_decision_request(self)


def validate_decision_request(request: DecisionRequest) -> None:
    for name, value in (("ID", request.id), ("工作区", request.workspace_id), ("运行 ID", request.run_id),
                        ("尝试 ID", request.attempt_id), ("步骤 ID", request.step_id),
                        ("标题", request.title), ("问题", request.question),
                        ("请求者", request.requested_by), ("所需权限", request.required_authority)):
        _required_text(value, name)
    if request.kind not in DECISION_REQUEST_KINDS:
        raise ValueError(f"未知决定请求类型 {request.kind}")
    _object(request.context_summary, "决定上下文")
    _string_list(request.target_refs, "决定目标引用")
    _object(request.impact_summary, "决定影响")
    if not isinstance(request.options, list) or not all(isinstance(item, dict) for item in request.options):
        raise ValueError("决定选项必须是对象列表")
    for item in request.options:
        _json_object(item)
    _optional_text(request.default_option_id, "默认选项 ID")
    if request.status not in DECISION_REQUEST_STATUSES:
        raise ValueError(f"未知决定请求状态 {request.status}")
    _object(request.response, "决定响应", allow_none=True)
    if not isinstance(request.blocking, bool):
        raise ValueError("blocking 必须是布尔值")
    _optional_datetime(request.expires_at, "expires_at")
    for name in ("created_at", "updated_at"):
        if not isinstance(getattr(request, name), datetime):
            raise ValueError(f"{name} 必须是时间")
    _validate_revision(request.revision)
    if request.status == "answered" and request.response is None:
        raise ValueError("已回答的决定请求必须包含响应")
    if request.status != "answered" and request.response is not None:
        raise ValueError("未回答的决定请求不能包含响应")


@dataclass(frozen=True)
class AgentRunEvent:
    event_id: str
    workspace_id: str
    run_id: str
    sequence: int
    event_type: str
    schema_version: int
    occurred_at: datetime
    source: str
    payload_schema: str
    payload: dict[str, object]
    attempt_id: str | None = None
    step_id: str | None = None
    parent_step_id: str | None = None
    recorded_at: datetime = field(default_factory=utc_now)
    actor: dict[str, object] = field(default_factory=dict)
    causation_id: str | None = None
    correlation_id: str | None = None
    idempotency_key: str = ""
    trace_id: str | None = None
    span_id: str | None = None
    refs: dict[str, object] = field(default_factory=dict)
    status: str | None = None
    visibility: EventVisibility = "workspace"
    redaction: dict[str, object] = field(default_factory=dict)
    producer_version: str = ""

    def __post_init__(self) -> None:
        validate_agent_run_event(self)


def validate_agent_run_event(event: AgentRunEvent) -> None:
    for name, value in (("事件 ID", event.event_id), ("工作区", event.workspace_id), ("运行 ID", event.run_id),
                        ("事件类型", event.event_type), ("事件来源", event.source),
                        ("载荷 schema", event.payload_schema), ("幂等键", event.idempotency_key),
                        ("生产者版本", event.producer_version)):
        _required_text(value, name)
    if not isinstance(event.sequence, int) or isinstance(event.sequence, bool) or event.sequence < 1:
        raise ValueError("事件序号必须从 1 开始")
    if not isinstance(event.schema_version, int) or isinstance(event.schema_version, bool) or event.schema_version < 1:
        raise ValueError("事件 schema 版本必须从 1 开始")
    if not isinstance(event.occurred_at, datetime) or not isinstance(event.recorded_at, datetime):
        raise ValueError("事件时间必须是时间")
    for name in ("attempt_id", "step_id", "parent_step_id", "causation_id", "correlation_id", "trace_id", "span_id", "status"):
        _optional_text(getattr(event, name), name)
    _object(event.actor, "事件操作者")
    _object(event.refs, "事件引用")
    _object(event.redaction, "事件脱敏")
    _object(event.payload, "事件载荷")
    if event.visibility not in EVENT_VISIBILITIES:
        raise ValueError(f"未知事件可见性 {event.visibility}")
    if event.event_type not in STANDARD_AGENT_EVENT_TYPES:
        raise ValueError(f"未知 AgentRun 事件类型 {event.event_type}")
    if event.step_id is not None and event.attempt_id is None:
        raise ValueError("事件关联步骤时必须同时关联执行尝试")
    if event.parent_step_id is not None and event.step_id is None:
        raise ValueError("事件关联父步骤时必须同时关联步骤")
