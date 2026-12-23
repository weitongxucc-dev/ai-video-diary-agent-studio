"""Read-only projections for AgentRun trajectories and the home run feed.

The projection layer reads AgentRun facts and references to existing business
records. It never changes a run, creates a second status store, or treats a
sampled trace as proof of business completion.
"""
from __future__ import annotations

import base64
from datetime import datetime
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .contracts import AgentRun, AgentStep, DecisionRequest, RunAttempt
from app.models import utc_now


_SAFE_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,255}$")
_SAFE_PATH = re.compile(r"^(?:/|[A-Za-z]:[\\/])")
_EVENT_VISIBILITIES = {"user", "workspace"}
_USAGE_STATUSES = {"known", "estimated", "unknown"}
_TERMINAL_RUN_STATES = {"succeeded", "failed", "cancelled"}
_ACTIVE_RUN_STATES = {"running"}
_HOME_GROUPS = (
    "needs_user_decision",
    "running",
    "recent_completed",
    "failed_unknown",
)


class ProjectionReference(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str
    id: str
    label: str | None = None


class TrajectoryRunSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    kind: str
    source: str
    title: str
    goal_summary: str
    state: str | None
    stage: str
    progress: int = Field(ge=0, le=100)
    needs_user_action: bool
    waiting_reason: str | None = None
    sub_reason: str | None = None
    conversation_id: str | None = None
    automation_id: str | None = None
    automation_run_id: str | None = None
    creation_request_id: str | None = None
    creation_task_id: str | None = None
    parent_run_id: str | None = None
    current_attempt_id: str | None = None
    current_step_id: str | None = None
    current_job_id: str | None = None
    current_device_request_id: str | None = None
    current_timeline_version_id: str | None = None
    decision_request_id: str | None = None
    input_refs: list[str] = Field(default_factory=list)
    output_refs: list[str] = Field(default_factory=list)
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    updated_at: datetime
    revision: int


class TrajectoryToolProjection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    receipt_id: str
    invocation_id: str
    tool_name: str
    status: str
    effect: str
    output_summary: dict[str, object] = Field(default_factory=dict)
    output_refs: list[str] = Field(default_factory=list)
    business_refs: list[str] = Field(default_factory=list)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_ms: int | None = None
    failure_reason: str | None = None
    impact: str | None = None
    repair_action: str | None = None
    references: list[ProjectionReference] = Field(default_factory=list)


class TrajectoryJobProjection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: str
    task_id: str | None = None
    device_request_id: str | None = None
    resource_wait: "TrajectoryResourceWaitProjection | None" = None
    kind: str | None = None
    status: str
    progress: int | None = Field(default=None, ge=0, le=100)
    output_refs: list[str] = Field(default_factory=list)
    failure_reason: str | None = None
    impact: str | None = None
    repair_action: str | None = None
    created_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    updated_at: datetime | None = None
    references: list[ProjectionReference] = Field(default_factory=list)


class TrajectoryResourceWaitProjection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    state: str
    wait_reason: str | None = None
    resource_wait: dict[str, object] | None = None


class TrajectoryTimelineProjection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    timeline_version_id: str
    task_id: str | None = None
    sequence: int | None = Field(default=None, ge=1)
    parent_version_id: str | None = None
    created_by_operation_id: str | None = None
    created_at: datetime | None = None
    references: list[ProjectionReference] = Field(default_factory=list)


class TrajectoryDecisionProjection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    kind: str
    title: str
    question: str
    status: str
    blocking: bool
    required_authority: str
    target_refs: list[str] = Field(default_factory=list)
    options: list[dict[str, object]] = Field(default_factory=list)
    default_option_id: str | None = None
    response: dict[str, object] | None = None
    expires_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    references: list[ProjectionReference] = Field(default_factory=list)


class TrajectoryEventProjection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str
    sequence: int
    event_type: str
    occurred_at: datetime
    attempt_id: str | None = None
    step_id: str | None = None
    status: str | None = None
    summary: dict[str, object] = Field(default_factory=dict)
    references: list[ProjectionReference] = Field(default_factory=list)


class TrajectoryStepProjection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_id: str
    attempt_id: str
    parent_step_id: str | None = None
    sequence: int
    kind: str
    title: str
    status: str
    progress: int = Field(ge=0, le=100)
    summary: dict[str, object] = Field(default_factory=dict)
    output_refs: list[str] = Field(default_factory=list)
    error: dict[str, object] | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_ms: int | None = None
    references: list[ProjectionReference] = Field(default_factory=list)
    tool: TrajectoryToolProjection | None = None
    job: TrajectoryJobProjection | None = None
    timeline: TrajectoryTimelineProjection | None = None
    children: list["TrajectoryStepProjection"] = Field(default_factory=list)


class TrajectoryAttemptProjection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attempt_id: str
    attempt_number: int
    parent_attempt_id: str | None = None
    trace_id: str
    status: str
    executor_kind: str
    runtime_version: str
    output_digest: str | None = None
    current_step_id: str | None = None
    usage: dict[str, object] | None = None
    failure: dict[str, object] | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    updated_at: datetime
    steps: list[TrajectoryStepProjection] = Field(default_factory=list)


class TrajectoryAttemptDiagnostics(BaseModel):
    """Safe, read-only facts for comparing attempts of one AgentRun."""

    model_config = ConfigDict(extra="forbid")

    attempt_id: str
    attempt_number: int
    parent_attempt_id: str | None = None
    trace_id: str
    status: str
    provider: str | None = None
    model: str | None = None
    usage_status: Literal["known", "estimated", "unknown", "mixed"] = "unknown"
    model_request_count: int = Field(ge=0)
    model_retry_count: int = Field(ge=0)
    resumed_from_event_id: str | None = None
    duration_ms: int | None = None
    step_count: int = Field(ge=0)
    failed_step_count: int = Field(ge=0)
    unknown_step_count: int = Field(ge=0)
    failure_reason: str | None = None


class TrajectoryDiagnostics(BaseModel):
    """Cross-attempt diagnostic summary derived from durable AgentRun facts."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    status: Literal["complete", "partial", "unknown"]
    attempt_count: int = Field(ge=0)
    recovery_count: int = Field(ge=0)
    current_attempt_id: str | None = None
    current_attempt_number: int | None = Field(default=None, ge=1)
    resource_wait: TrajectoryResourceWaitProjection | None = None
    usage_status_counts: dict[str, int] = Field(default_factory=dict)
    model_request_count: int = Field(ge=0)
    model_retry_count: int = Field(ge=0)
    model_names: list[str] = Field(default_factory=list)
    tool_call_count: int = Field(ge=0)
    tool_failure_count: int = Field(ge=0)
    job_count: int = Field(ge=0)
    job_succeeded_count: int = Field(ge=0)
    job_failed_or_unknown_count: int = Field(ge=0)
    output_observed_count: int = Field(ge=0)
    timeline_version_count: int = Field(ge=0)
    failure_reasons: list[str] = Field(default_factory=list)
    attempts: list[TrajectoryAttemptDiagnostics] = Field(default_factory=list)


class TrajectoryConsistency(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ready", "reconciling", "waiting", "unknown"]
    label: str
    reason: str | None = None
    last_event_sequence: int
    run_revision: int


class TrajectoryPage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    after_sequence: int = Field(ge=0)
    next_after: int | None = Field(default=None, ge=1)
    has_more: bool
    limit: int = Field(ge=1)
    returned: int = Field(ge=0)
    total_matching: int = Field(ge=0)
    search: str | None = None


class TrajectoryProjectionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    projection_version: int = 1
    reconcile_available: bool = False
    run: TrajectoryRunSummary
    attempts: list[TrajectoryAttemptProjection]
    events: list[TrajectoryEventProjection]
    jobs: list[TrajectoryJobProjection]
    decisions: list[TrajectoryDecisionProjection]
    timelines: list[TrajectoryTimelineProjection]
    outputs: list[str]
    evaluations: list[TrajectoryEventProjection]
    consistency: TrajectoryConsistency
    diagnostics: TrajectoryDiagnostics
    page: TrajectoryPage


class HomeRunCard(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    kind: str
    source: str
    title: str
    goal_summary: str
    state: str | None
    display_state: str
    stage: str
    progress: int = Field(ge=0, le=100)
    needs_user_action: bool
    waiting_reason: str | None = None
    sub_reason: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    updated_at: datetime
    conversation_id: str | None = None
    automation_id: str | None = None
    automation_run_id: str | None = None
    creation_task_id: str | None = None
    parent_run_id: str | None = None
    current_attempt_id: str | None = None
    current_step_id: str | None = None
    current_job_id: str | None = None
    current_device_request_id: str | None = None
    current_timeline_version_id: str | None = None
    attempt_count: int = Field(ge=0)
    recovery_count: int = Field(ge=0)
    output_count: int = Field(ge=0)
    failure_summary: dict[str, object] | None = None
    references: list[ProjectionReference] = Field(default_factory=list)


class HomeRunProjectionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    projection_version: int = 1
    as_of: datetime
    groups: dict[str, list[HomeRunCard]]
    counts: dict[str, int]
    next_cursor: str | None = None
    has_more: bool
    limit: int = Field(ge=1)
    search: str | None = None
    state: str | None = None
    kind: str | None = None
    updated_after: datetime | None = None


TrajectoryJobProjection.model_rebuild()
TrajectoryStepProjection.model_rebuild()


def _safe_text(value: object, *, limit: int = 240) -> str:
    text = str(value or "").replace("\x00", " ").replace("\n", " ").strip()
    return text[:limit]


def _safe_ref(value: object) -> str | None:
    if not isinstance(value, str) or not value or len(value) > 256 or _SAFE_PATH.match(value):
        return None
    return value if _SAFE_REF.fullmatch(value) else None


def _safe_refs(values: object) -> list[str]:
    if not isinstance(values, list):
        return []
    return list(dict.fromkeys(ref for value in values if (ref := _safe_ref(value))))


def _safe_object(value: object, *, depth: int = 0) -> object:
    if depth > 2:
        return "…"
    if isinstance(value, str):
        return _safe_text(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, list):
        return [_safe_object(item, depth=depth + 1) for item in value[:16]]
    if isinstance(value, dict):
        return {
            _safe_text(key, limit=48): _safe_object(item, depth=depth + 1)
            for key, item in list(value.items())[:24]
            if isinstance(key, str)
        }
    return _safe_text(value)


def _safe_summary(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        return {}
    return _safe_object(value)  # type: ignore[return-value]


def _public_attempt_usage(usage: dict[str, object] | None) -> dict[str, object] | None:
    if not usage:
        return None
    attempts = usage.get("model_attempts")
    if isinstance(attempts, list):
        usage = {**usage, "model_attempts": [
            {key: value for key, value in row.items() if key not in ("_provider_counts", "_usage_conflict")}
            if isinstance(row, dict) else row for row in attempts]}
    return _safe_summary(usage)


def _usage_status(value: object, *, provider_usage: object = None) -> str:
    if value in _USAGE_STATUSES:
        return str(value)
    return "known" if isinstance(provider_usage, dict) else "unknown"


def _attempt_usage_facts(
    usage: object,
) -> tuple[str | None, str | None, str, int, int, dict[str, int]]:
    """Return safe model-request facts from the durable attempt usage receipt.

    The projection intentionally keeps counts and status only. Request IDs are
    used for attribution and deduplication in the accounting layer, but are not
    returned to the ordinary home surface.
    """
    if not isinstance(usage, dict):
        return None, None, "unknown", 0, 0, {status: 0 for status in _USAGE_STATUSES}

    provider = _safe_text(usage.get("provider"), limit=120) if isinstance(usage.get("provider"), str) else None
    model = _safe_text(usage.get("model"), limit=120) if isinstance(usage.get("model"), str) else None
    rows = usage.get("model_attempts")
    statuses: list[str] = []
    request_count = 0
    retry_count = 0
    counts = {status: 0 for status in _USAGE_STATUSES}
    if isinstance(rows, list):
        unique_rows = {
            _safe_ref(row.get("id")) or index: row
            for index, row in enumerate(rows) if isinstance(row, dict)
        }
        for row in unique_rows.values():
            request_count += 1
            status = _usage_status(row.get("usage_status"), provider_usage=row.get("provider_usage"))
            statuses.append(status)
            counts[status] += 1
            if _safe_ref(row.get("retry_of")):
                retry_count += 1
            if provider is None and isinstance(row.get("provider"), str):
                provider = _safe_text(row["provider"], limit=120)
            if model is None and isinstance(row.get("model"), str):
                model = _safe_text(row["model"], limit=120)
    if not statuses:
        status = _usage_status(usage.get("usage_status"), provider_usage=usage.get("provider_usage"))
        if not isinstance(rows, list) or status != "unknown":
            counts[status] += 1
    elif len(set(statuses)) == 1:
        status = statuses[0]
    else:
        status = "mixed"
    return provider, model, status, request_count, retry_count, counts


def _references(*items: tuple[str, object, str | None]) -> list[ProjectionReference]:
    result: list[ProjectionReference] = []
    seen: set[tuple[str, str]] = set()
    for kind, value, label in items:
        ref = _safe_ref(value)
        if ref is None or (kind, ref) in seen:
            continue
        seen.add((kind, ref))
        result.append(ProjectionReference(kind=kind, id=ref, label=label))
    return result


def _duration_ms(started_at: datetime | None, finished_at: datetime | None) -> int | None:
    if started_at is None or finished_at is None:
        return None
    return max(0, int((finished_at - started_at).total_seconds() * 1000))


def _reason_from_object(value: object, *, diagnostic: bool = False) -> str | None:
    """Return a user-safe reason without exposing provider codes or payloads."""
    if not isinstance(value, dict):
        return None
    if diagnostic and isinstance(value.get("reason"), str):
        return _safe_text(value["reason"])
    if value.get("cause") == "model_budget_blocked":
        if value.get("budget_block_reason") == "limit_exceeded":
            return "本次创作剩余额度不足，已暂停付费步骤。请核对费用上限和已用额度。"
        if value.get("budget_block_reason") == "rate_unavailable":
            return "暂时无法核对当前模型的价格，已暂停付费步骤。请核对费用设置。"
        return "已暂停付费步骤，请核对本次创作的费用设置和用量。"
    return {
        "server_error": "这一步因服务异常中止。请先查看作品中已保存的内容。",
        "runtime_exception": "这一步因服务异常中止。请先查看作品中已保存的内容。",
        "tool_failed": "这一步未完成。请查看作品中已保存的内容，再决定是否继续。",
        "model_billing_required": "文字服务拒绝了这次请求。请在服务商平台核对余额和付费状态。",
        "timeout": "这次等待时间过长。请先查看已保存的内容，再决定是否继续。",
        "rate_limited": "文字服务暂时无法接收更多请求。请稍后继续。",
        "step_limit": "这次创作已到处理上限。请查看已保存的内容，再分步继续。",
    }.get(value.get("cause"), "这一步未完成，请打开作品查看已保存的内容。")


def _display_state(state: str) -> str:
    return {
        "running": "正在处理",
        "needs_confirmation": "待你确认",
        "succeeded": "已完成",
        "failed": "未完成",
        "cancelled": "已停止",
    }.get(state, "正在核对")


def _run_wait_message(run: AgentRun) -> str | None:
    reason = run.sub_reason
    if not reason:
        return None
    if run.state == "needs_confirmation":
        return "请查看待确认的内容，再选择是否继续。"
    return {
        "job_pending": "已安排制作，完成后可在作品中查看。",
        "verifying_output": "成片还在核对，核对完成后可在作品中查看。",
        "verifying_saved_version": "正在核对这次修改是否已保存。",
        "verifying_original_request": "正在核对之前操作的结果，请先查看已保存的内容。",
        "legacy_result_unverified": "这次的历史结果需要核对，请打开原作品查看。",
    }.get(reason, "请打开作品查看当前进度。")


def _verified_run_state(run: AgentRun) -> str | None:
    return None if run.sub_reason == "legacy_result_unverified" else run.state


def _cursor_encode(value: tuple[datetime, str]) -> str:
    raw = f"{value[0].isoformat()}|{value[1]}".encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _cursor_decode(value: str | None) -> tuple[datetime, str] | None:
    if not value:
        return None
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)).decode("utf-8")
        timestamp, run_id = raw.split("|", 1)
        return datetime.fromisoformat(timestamp), run_id
    except (ValueError, TypeError):
        raise ValueError("分页游标无效")


class AgentRunProjection:
    """Projection reader backed by AgentRunRecordStore and optional production records."""

    def __init__(self, records, *, production=None, reconcile_available_for=None):
        self.records = records
        self.production = production
        self.reconcile_available_for = reconcile_available_for

    @staticmethod
    def _attempt_diagnostics(
        attempt: RunAttempt,
        steps: list[AgentStep],
    ) -> TrajectoryAttemptDiagnostics:
        failed_steps = [step for step in steps if step.status == "failed"]
        unknown_steps = [step for step in steps if step.status == "unknown"]
        reason = _reason_from_object(attempt.failure)
        if reason is None:
            for step in failed_steps + unknown_steps:
                reason = _reason_from_object(step.error)
                if reason is not None:
                    break
        provider, model, usage_status, request_count, retry_count, _status_counts = _attempt_usage_facts(
            attempt.usage
        )
        return TrajectoryAttemptDiagnostics(
            attempt_id=attempt.id,
            attempt_number=attempt.attempt_number,
            parent_attempt_id=_safe_ref(attempt.parent_attempt_id),
            trace_id=_safe_text(attempt.trace_id, limit=256),
            status=attempt.status,
            provider=provider,
            model=model,
            usage_status=usage_status,
            model_request_count=request_count,
            model_retry_count=retry_count,
            resumed_from_event_id=_safe_ref(attempt.resume_from_event_id),
            duration_ms=_duration_ms(attempt.started_at, attempt.finished_at),
            step_count=len(steps),
            failed_step_count=len(failed_steps),
            unknown_step_count=len(unknown_steps),
            failure_reason=reason,
        )

    @classmethod
    def _diagnostics(
        cls,
        run: AgentRun,
        attempts: list[RunAttempt],
        all_steps: dict[str, AgentStep],
        all_events: list,
        jobs: dict[str, TrajectoryJobProjection],
        timelines: dict[str, TrajectoryTimelineProjection],
        *, local_diagnostic: bool = False,
    ) -> TrajectoryDiagnostics:
        attempt_steps = {
            attempt.id: [step for step in all_steps.values() if step.attempt_id == attempt.id]
            for attempt in attempts
        }
        attempt_diagnostics = [
            cls._attempt_diagnostics(attempt, attempt_steps[attempt.id])
            for attempt in attempts
        ]
        model_names = list(
            dict.fromkeys(
                item.model for item in attempt_diagnostics if item.model is not None
            )
        )
        usage_status_counts = {status: 0 for status in _USAGE_STATUSES}
        model_request_count = 0
        model_retry_count = 0
        for attempt in attempts:
            _provider, _model, _status, request_count, retry_count, status_counts = _attempt_usage_facts(
                attempt.usage
            )
            model_request_count += request_count
            model_retry_count += retry_count
            for status, count in status_counts.items():
                usage_status_counts[status] += count
        tool_steps = [
            step for step in all_steps.values()
            if step.kind == "tool_call" or step.tool_receipt_id
        ]
        failure_reasons: list[str] = []
        for candidate in (
            _reason_from_object(run.failure),
            _reason_from_object(run.unknown_result),
            *(item.failure_reason for item in attempt_diagnostics),
            *(job.failure_reason for job in jobs.values()),
            *(
                _reason_from_object(payload, diagnostic=local_diagnostic and event.visibility == "diagnostic")
                for event in all_events
                if event.event_type == "run.failed"
                for payload in (
                    event.payload.get("failure"),
                    event.payload.get("unknown"),
                )
            ),
        ):
            if candidate and candidate not in failure_reasons:
                failure_reasons.append(candidate)
        status = "partial"
        if run.unknown_result or run.sub_reason == "legacy_result_unverified":
            status = "unknown"
        elif run.state in _TERMINAL_RUN_STATES and run.finished_at is not None:
            status = "complete"
        current_attempt = next(
            (item for item in attempts if item.id == run.current_attempt_id),
            None,
        )
        job_failed_or_unknown = sum(
            1 for job in jobs.values() if job.status in {"failed", "unknown", "interrupted"}
        )
        return TrajectoryDiagnostics(
            run_id=run.id,
            status=status,
            attempt_count=len(attempts),
            recovery_count=max(0, len(attempts) - 1),
            current_attempt_id=_safe_ref(current_attempt.id) if current_attempt else None,
            current_attempt_number=current_attempt.attempt_number if current_attempt else None,
            resource_wait=(
                jobs.get(run.current_job_id).resource_wait
                if run.current_job_id and jobs.get(run.current_job_id) is not None
                else None
            ),
            usage_status_counts=usage_status_counts,
            model_request_count=model_request_count,
            model_retry_count=model_retry_count,
            model_names=model_names,
            tool_call_count=len(tool_steps),
            tool_failure_count=sum(1 for step in tool_steps if step.status == "failed"),
            job_count=len(jobs),
            job_succeeded_count=sum(1 for job in jobs.values() if job.status == "succeeded"),
            job_failed_or_unknown_count=job_failed_or_unknown,
            output_observed_count=sum(
                1
                for event in all_events
                if event.event_type == "output.observed"
                and event.visibility in _EVENT_VISIBILITIES
            ),
            timeline_version_count=len(timelines),
            failure_reasons=failure_reasons,
            attempts=attempt_diagnostics,
        )

    @staticmethod
    def can_view(run: AgentRun, *, viewer_user_id: str | None, local_diagnostic: bool) -> bool:
        if local_diagnostic:
            return True
        if viewer_user_id is None:
            return False
        return run.created_by in {viewer_user_id, "assistant", "system"}

    @staticmethod
    def _event_visible(event, *, local_diagnostic: bool) -> bool:
        """Keep diagnostic events behind the explicitly trusted local reader."""

        return event.visibility in _EVENT_VISIBILITIES or (
            local_diagnostic and event.visibility == "diagnostic"
        )

    def _resource_wait(
        self,
        workspace_id: str,
        task_id: str | None,
        job_id: str | None,
        request_id: str | None,
    ) -> TrajectoryResourceWaitProjection | None:
        if self.production is None or not task_id or not job_id or not request_id:
            return None
        from app.device_scheduler import DeviceRequestReadAccess

        raw = DeviceRequestReadAccess(
            self.production.database_path,
            owners=None,
        ).resource_wait_for_creation_job(workspace_id, task_id, job_id, request_id)
        if raw is None:
            return None
        return TrajectoryResourceWaitProjection(
            request_id=_safe_text(raw["request_id"], limit=256),
            state=_safe_text(raw["state"], limit=64),
            wait_reason=_safe_text(raw["wait_reason"], limit=240)
            if raw.get("wait_reason") else None,
            resource_wait=_safe_summary(raw["resource_wait"])
            if isinstance(raw.get("resource_wait"), dict) else None,
        )

    def _run_or_none(self, workspace_id: str, run_id: str) -> AgentRun | None:
        try:
            return self.records.get_agent_run(workspace_id, run_id)
        except KeyError:
            return None

    def _job(
        self,
        workspace_id: str,
        job_id: str,
        *,
        device_request_id: str | None = None,
    ) -> TrajectoryJobProjection:
        job = None
        if self.production is not None:
            try:
                job = self.production.job_records.get_job_run(workspace_id, job_id)
            except (KeyError, ValueError):
                job = None
        if job is None:
            return TrajectoryJobProjection(
                job_id=job_id,
                status="unknown",
                device_request_id=_safe_ref(device_request_id),
                references=_references(("job", job_id, "作业")),
            )
        resource_wait = self._resource_wait(
            workspace_id,
            job.task_id,
            job.id,
            device_request_id,
        )
        return TrajectoryJobProjection(
            job_id=job.id,
            task_id=job.task_id,
            device_request_id=_safe_ref(device_request_id),
            resource_wait=resource_wait,
            kind=job.kind,
            status=job.status,
            progress=job.progress,
            output_refs=_safe_refs(job.output_refs),
            failure_reason=_safe_text(job.failure_reason) if job.failure_reason else None,
            impact=_safe_text(job.impact) if job.impact else None,
            repair_action=_safe_text(job.repair_action) if job.repair_action else None,
            created_at=job.created_at,
            started_at=job.started_at,
            finished_at=job.finished_at,
            updated_at=job.updated_at,
            references=_references(
                ("job", job.id, "作业"),
                ("task", job.task_id, "作品"),
            ),
        )

    def _timeline(self, workspace_id: str, timeline_version_id: str) -> TrajectoryTimelineProjection:
        version = None
        if self.production is not None:
            try:
                version = self.production.timeline_records.get_timeline_version(
                    workspace_id, timeline_version_id
                )
            except (KeyError, ValueError):
                version = None
        if version is None:
            return TrajectoryTimelineProjection(
                timeline_version_id=timeline_version_id,
                references=_references(("timeline", timeline_version_id, "时间线版本")),
            )
        return TrajectoryTimelineProjection(
            timeline_version_id=version.id,
            task_id=version.task_id,
            sequence=version.sequence,
            parent_version_id=version.parent_version_id,
            created_by_operation_id=version.created_by_operation_id,
            created_at=version.created_at,
            references=_references(
                ("timeline", version.id, "时间线版本"),
                ("task", version.task_id, "作品"),
            ),
        )

    def _tool(
        self,
        workspace_id: str,
        step: AgentStep,
        receipt_id: str | None = None,
    ) -> TrajectoryToolProjection | None:
        receipt_id = step.tool_receipt_id or receipt_id
        if not receipt_id:
            return None
        try:
            receipt = self.records.get_tool_receipt(workspace_id, receipt_id)
        except KeyError:
            return None
        return TrajectoryToolProjection(
            receipt_id=receipt.id,
            invocation_id=_safe_text(receipt.invocation_id, limit=256),
            tool_name=_safe_text(receipt.tool_name, limit=120),
            status=receipt.status,
            effect=receipt.effect,
            output_summary=_safe_summary(receipt.output_summary),
            output_refs=_safe_refs(receipt.output_refs),
            business_refs=_safe_refs(receipt.business_refs),
            started_at=receipt.started_at,
            finished_at=receipt.finished_at,
            duration_ms=receipt.duration_ms,
            failure_reason=_safe_text(receipt.failure_reason) if receipt.failure_reason else None,
            impact=_safe_text(receipt.impact) if receipt.impact else None,
            repair_action=_safe_text(receipt.repair_action) if receipt.repair_action else None,
            references=_references(
                ("tool_receipt", receipt.id, "工具结果"),
                ("tool_call", receipt.invocation_id, "工具调用"),
                *[("output", item, "输出") for item in _safe_refs(receipt.output_refs)],
                *[("business", item, "业务回执") for item in _safe_refs(receipt.business_refs)],
            ),
        )

    def _decision(self, decision: DecisionRequest) -> TrajectoryDecisionProjection:
        return TrajectoryDecisionProjection(
            request_id=decision.id,
            kind=decision.kind,
            title=_safe_text(decision.title, limit=120),
            question=_safe_text(decision.question, limit=500),
            status=decision.status,
            blocking=decision.blocking,
            required_authority=_safe_text(decision.required_authority, limit=120),
            target_refs=_safe_refs(decision.target_refs),
            options=[_safe_summary(option) for option in decision.options if isinstance(option, dict)],
            default_option_id=_safe_ref(decision.default_option_id),
            response=_safe_summary(decision.response) if decision.response else None,
            expires_at=decision.expires_at,
            created_at=decision.created_at,
            updated_at=decision.updated_at,
            references=_references(
                ("decision", decision.id, "待处理决定"),
                *[("reference", item, "目标") for item in _safe_refs(decision.target_refs)],
            ),
        )

    def _step_projection(
        self,
        workspace_id: str,
        step: AgentStep,
        all_steps: dict[str, AgentStep],
        *,
        search: str | None,
        tool_receipt_ids: dict[str, str],
    ) -> tuple[TrajectoryStepProjection | None, bool]:
        children: list[TrajectoryStepProjection] = []
        child_matches = False
        for child in sorted(
            (item for item in all_steps.values() if item.parent_step_id == step.id),
            key=lambda item: (item.sequence, item.id),
        ):
            projected, matched = self._step_projection(
                workspace_id,
                child,
                all_steps,
                search=search,
                tool_receipt_ids=tool_receipt_ids,
            )
            child_matches = child_matches or matched
            if projected is not None:
                children.append(projected)
        haystack = " ".join(
            [step.id, step.kind, step.title, str(step.summary), str(step.error or "")]
        ).lower()
        own_match = not search or search.lower() in haystack
        if search and not own_match and not child_matches:
            return None, False
        tool = self._tool(workspace_id, step, tool_receipt_ids.get(step.id))
        job = self._job(workspace_id, step.job_id) if step.job_id else None
        timeline = (
            self._timeline(workspace_id, step.timeline_version_id)
            if step.timeline_version_id
            else None
        )
        references = _references(
            ("step", step.id, "步骤"),
            ("attempt", step.attempt_id, "执行尝试"),
            ("tool_receipt", step.tool_receipt_id, "工具结果"),
            ("job", step.job_id, "作业"),
            ("timeline", step.timeline_version_id, "时间线版本"),
            *[("output", item, "输出") for item in _safe_refs(step.output_refs)],
        )
        return (
            TrajectoryStepProjection(
                step_id=step.id,
                attempt_id=step.attempt_id,
                parent_step_id=step.parent_step_id,
                sequence=step.sequence,
                kind=step.kind,
                title=_safe_text(step.title, limit=160),
                status=step.status,
                progress=step.progress,
                summary=_safe_summary(step.summary),
                output_refs=_safe_refs(step.output_refs),
                error=_safe_summary(step.error) if step.error else None,
                started_at=step.started_at,
                finished_at=step.finished_at,
                duration_ms=step.duration_ms,
                references=references,
                tool=tool,
                job=job,
                timeline=timeline,
                children=children,
            ),
            own_match or child_matches,
        )

    def _event_projection(self, event) -> TrajectoryEventProjection:
        refs = [
            ProjectionReference(kind=_safe_text(key, limit=48), id=ref, label=None)
            for key, value in event.refs.items()
            if (ref := _safe_ref(value))
        ]
        summary_keys = {
            "kind", "stage", "status", "reason", "summary", "progress", "ok",
            "failure", "unknown", "state", "usage_recorded", "attempt_number",
        }
        summary = {
            key: _safe_object(value)
            for key, value in event.payload.items()
            if key in summary_keys
        }
        return TrajectoryEventProjection(
            event_id=event.event_id,
            sequence=event.sequence,
            event_type=event.event_type,
            occurred_at=event.occurred_at,
            attempt_id=event.attempt_id,
            step_id=event.step_id,
            status=event.status,
            summary=summary,
            references=refs,
        )

    def trajectory(
        self,
        workspace_id: str,
        run_id: str,
        *,
        viewer_user_id: str | None = None,
        local_diagnostic: bool = False,
        after_sequence: int = 0,
        limit: int = 200,
        search: str | None = None,
    ) -> TrajectoryProjectionResponse:
        if after_sequence < 0 or limit < 1 or limit > 500:
            raise ValueError("轨迹分页参数无效")
        run = self._run_or_none(workspace_id, run_id)
        if run is None or not self.can_view(
            run, viewer_user_id=viewer_user_id, local_diagnostic=local_diagnostic
        ):
            raise KeyError(run_id)
        attempts = self.records.list_run_attempts(workspace_id, run.id)
        all_steps: dict[str, AgentStep] = {}
        for attempt in attempts:
            all_steps.update(
                {step.id: step for step in self.records.list_agent_steps(workspace_id, attempt.id)}
            )
        all_events = self.records.list_events(workspace_id, run.id, after_sequence=0)
        visible_all_events = [
            event for event in all_events
            if self._event_visible(event, local_diagnostic=local_diagnostic)
        ]
        tool_receipt_ids = {
            event.step_id: receipt_id
            for event in visible_all_events
            if event.step_id
            and (receipt_id := _safe_ref(event.refs.get("tool_receipt_id")))
        }
        visible_events = [
            event
            for event in visible_all_events
            if event.sequence > after_sequence
        ]
        if search:
            needle = search.lower()
            visible_events = [
                event
                for event in visible_events
                if needle in " ".join(
                    [event.event_type, str(event.payload), str(event.refs), event.status or ""]
                ).lower()
            ]
        total_matching = len(visible_events)
        page_events = visible_events[:limit]
        next_after = page_events[-1].sequence if len(visible_events) > limit else None
        decisions = [
            self._decision(item)
            for item in self.records.list_decision_requests(workspace_id, run.id)
        ]
        jobs_by_id: dict[str, TrajectoryJobProjection] = {}
        timelines_by_id: dict[str, TrajectoryTimelineProjection] = {}
        attempt_projections: list[TrajectoryAttemptProjection] = []
        for attempt in attempts:
            roots: list[TrajectoryStepProjection] = []
            attempt_steps = {
                step.id: step for step in all_steps.values() if step.attempt_id == attempt.id
            }
            for step in sorted(
                (item for item in attempt_steps.values() if item.parent_step_id is None),
                key=lambda item: (item.sequence, item.id),
            ):
                projected, _matched = self._step_projection(
                    workspace_id,
                    step,
                    attempt_steps,
                    search=search,
                    tool_receipt_ids=tool_receipt_ids,
                )
                if projected is not None:
                    roots.append(projected)
            for step in attempt_steps.values():
                if step.job_id:
                    jobs_by_id[step.job_id] = self._job(workspace_id, step.job_id)
                if step.timeline_version_id:
                    timelines_by_id[step.timeline_version_id] = self._timeline(
                        workspace_id, step.timeline_version_id
                    )
            attempt_projections.append(
                TrajectoryAttemptProjection(
                    attempt_id=attempt.id,
                    attempt_number=attempt.attempt_number,
                    parent_attempt_id=attempt.parent_attempt_id,
                    trace_id=attempt.trace_id,
                    status=attempt.status,
                    executor_kind=attempt.executor_kind,
                    runtime_version=attempt.runtime_version,
                    output_digest=attempt.output_digest,
                    current_step_id=attempt.current_step_id,
                    usage=_public_attempt_usage(attempt.usage),
                    failure=_safe_summary(attempt.failure) if attempt.failure else None,
                    created_at=attempt.created_at,
                    started_at=attempt.started_at,
                    finished_at=attempt.finished_at,
                    updated_at=attempt.updated_at,
                    steps=roots,
                )
            )
        if run.current_job_id:
            jobs_by_id[run.current_job_id] = self._job(
                workspace_id,
                run.current_job_id,
                device_request_id=run.current_device_request_id,
            )
        if run.current_timeline_version_id:
            timelines_by_id[run.current_timeline_version_id] = self._timeline(
                workspace_id, run.current_timeline_version_id
            )
        output_refs = _safe_refs(run.output_refs)
        for step in all_steps.values():
            output_refs.extend(_safe_refs(step.output_refs))
            if step.tool_receipt_id:
                tool = self._tool(workspace_id, step, tool_receipt_ids.get(step.id))
                if tool:
                    output_refs.extend(tool.output_refs)
        for job in jobs_by_id.values():
            output_refs.extend(job.output_refs)
        output_refs = list(dict.fromkeys(output_refs))
        evaluations = [
            self._event_projection(event)
            for event in visible_all_events
            if event.event_type == "evaluation.recorded"
        ]
        diagnostics = self._diagnostics(
            run,
            attempts,
            all_steps,
            visible_all_events,
            jobs_by_id,
            timelines_by_id,
            local_diagnostic=local_diagnostic,
        )
        last_sequence = visible_all_events[-1].sequence if visible_all_events else 0
        if run.unknown_result or run.sub_reason == "legacy_result_unverified":
            consistency = TrajectoryConsistency(
                status="unknown", label="结果未知", reason="运行结果还没有足够事实可以确认。",
                last_event_sequence=last_sequence, run_revision=run.revision,
            )
        elif run.state == "needs_confirmation" or run.waiting_reason:
            consistency = TrajectoryConsistency(
                status="waiting", label="等待处理", reason=_run_wait_message(run),
                last_event_sequence=last_sequence, run_revision=run.revision,
            )
        elif run.state in _TERMINAL_RUN_STATES and not any(
            event.event_type.startswith("run.") and event.event_type in {
                "run.succeeded", "run.failed", "run.cancelled"
            }
            for event in all_events
        ):
            consistency = TrajectoryConsistency(
                status="reconciling", label="正在核对", reason="运行已保存，但最后结果事件尚未补齐。",
                last_event_sequence=last_sequence, run_revision=run.revision,
            )
        else:
            consistency = TrajectoryConsistency(
                status="ready", label=_display_state(run.state),
                last_event_sequence=last_sequence, run_revision=run.revision,
            )
        summary = TrajectoryRunSummary(
            run_id=run.id,
            kind=run.kind,
            source=run.source,
            title=_safe_text(run.title, limit=160),
            goal_summary=_safe_text(run.goal_summary, limit=500),
            state=_verified_run_state(run),
            stage=run.stage,
            progress=run.progress,
            needs_user_action=run.needs_user_action,
            waiting_reason=_run_wait_message(run),
            sub_reason=_safe_ref(run.sub_reason),
            conversation_id=_safe_ref(run.conversation_id),
            automation_id=_safe_ref(run.automation_id),
            automation_run_id=_safe_ref(run.automation_run_id),
            creation_request_id=_safe_ref(run.creation_request_id),
            creation_task_id=_safe_ref(run.creation_task_id),
            parent_run_id=_safe_ref(run.parent_run_id),
            current_attempt_id=_safe_ref(run.current_attempt_id),
            current_step_id=_safe_ref(run.current_step_id),
            current_job_id=_safe_ref(run.current_job_id),
            current_device_request_id=_safe_ref(run.current_device_request_id),
            current_timeline_version_id=_safe_ref(run.current_timeline_version_id),
            decision_request_id=_safe_ref(run.decision_request_id),
            input_refs=_safe_refs(run.input_refs),
            output_refs=output_refs,
            created_at=run.created_at,
            started_at=run.started_at,
            finished_at=run.finished_at,
            updated_at=run.updated_at,
            revision=run.revision,
        )
        return TrajectoryProjectionResponse(
            reconcile_available=(
                bool(self.reconcile_available_for(run, viewer_user_id, local_diagnostic))
                if self.reconcile_available_for is not None else False
            ),
            run=summary,
            attempts=attempt_projections,
            events=[self._event_projection(event) for event in page_events],
            jobs=list(jobs_by_id.values()),
            decisions=decisions,
            timelines=list(timelines_by_id.values()),
            outputs=output_refs,
            evaluations=evaluations,
            consistency=consistency,
            diagnostics=diagnostics,
            page=TrajectoryPage(
                after_sequence=after_sequence,
                next_after=next_after,
                has_more=next_after is not None,
                limit=limit,
                returned=len(page_events),
                total_matching=total_matching,
                search=search,
            ),
        )

    def _home_card(self, run: AgentRun) -> HomeRunCard:
        attempts = self.records.list_run_attempts(run.workspace_id, run.id)
        outputs = _safe_refs(run.output_refs)
        if run.current_job_id:
            outputs.extend(self._job(run.workspace_id, run.current_job_id).output_refs)
        outputs = list(dict.fromkeys(outputs))
        return HomeRunCard(
            run_id=run.id,
            kind=run.kind,
            source=run.source,
            title=_safe_text(run.title, limit=160),
            goal_summary=_safe_text(run.goal_summary, limit=500),
            state=_verified_run_state(run),
            display_state="历史结果待核对" if run.sub_reason == "legacy_result_unverified" else _display_state(run.state),
            stage=run.stage,
            progress=run.progress,
            needs_user_action=run.needs_user_action,
            waiting_reason=_run_wait_message(run),
            sub_reason=_safe_ref(run.sub_reason),
            created_at=run.created_at,
            started_at=run.started_at,
            finished_at=run.finished_at,
            updated_at=run.updated_at,
            conversation_id=_safe_ref(run.conversation_id),
            automation_id=_safe_ref(run.automation_id),
            automation_run_id=_safe_ref(run.automation_run_id),
            creation_task_id=_safe_ref(run.creation_task_id),
            parent_run_id=_safe_ref(run.parent_run_id),
            current_attempt_id=_safe_ref(run.current_attempt_id),
            current_step_id=_safe_ref(run.current_step_id),
            current_job_id=_safe_ref(run.current_job_id),
            current_device_request_id=_safe_ref(run.current_device_request_id),
            current_timeline_version_id=_safe_ref(run.current_timeline_version_id),
            attempt_count=len(attempts),
            recovery_count=max(0, len(attempts) - 1),
            output_count=len(outputs),
            failure_summary={"reason": reason} if (reason := _reason_from_object(run.failure)) else None,
            references=_references(
                ("run", run.id, "运行"),
                ("conversation", run.conversation_id, "对话"),
                ("task", run.creation_task_id, "作品"),
                ("job", run.current_job_id, "作业"),
                ("device_request", run.current_device_request_id, "资源请求"),
                ("timeline", run.current_timeline_version_id, "时间线版本"),
                ("automation", run.automation_run_id or run.automation_id, "自动任务"),
            ),
        )

    @staticmethod
    def _home_group(run: AgentRun) -> str:
        if run.state == "needs_confirmation":
            return "needs_user_decision"
        if run.state in {"failed", "cancelled"} or run.sub_reason == "legacy_result_unverified":
            return "failed_unknown"
        if run.state == "running":
            return "running"
        return "recent_completed"

    def home(
        self,
        workspace_id: str,
        *,
        viewer_user_id: str | None = None,
        local_diagnostic: bool = False,
        limit: int = 20,
        cursor: str | None = None,
        group: str | None = None,
        state: str | None = None,
        kind: str | None = None,
        search: str | None = None,
        updated_after: datetime | None = None,
    ) -> HomeRunProjectionResponse:
        if limit < 1 or limit > 100 or group not in {None, *_HOME_GROUPS}:
            raise ValueError("首页运行查询参数无效")
        decoded_cursor = _cursor_decode(cursor)
        runs = [
            run
            for run in self.records.list_agent_runs(workspace_id)
            if self.can_view(run, viewer_user_id=viewer_user_id, local_diagnostic=local_diagnostic)
            and (state is None or _verified_run_state(run) == state)
            and (kind is None or run.kind == kind)
            and (updated_after is None or run.updated_at > updated_after)
            and (
                not search
                or search.lower() in " ".join([run.title, run.goal_summary, run.kind, run.state]).lower()
            )
        ]
        if decoded_cursor:
            cursor_time, cursor_id = decoded_cursor
            runs = [
                run
                for run in runs
                if (run.updated_at, run.id) < (cursor_time, cursor_id)
            ]
        cards = [(self._home_group(run), self._home_card(run), run) for run in runs]
        counts = {name: 0 for name in _HOME_GROUPS}
        for group_name, _card, _run in cards:
            counts[group_name] += 1
        if group:
            cards = [item for item in cards if item[0] == group]
        page_cards = cards[:limit]
        next_cursor = (
            _cursor_encode((page_cards[-1][2].updated_at, page_cards[-1][2].id))
            if len(cards) > limit and page_cards
            else None
        )
        groups = {name: [] for name in _HOME_GROUPS}
        for group_name, card, _run in page_cards:
            groups[group_name].append(card)
        return HomeRunProjectionResponse(
            as_of=utc_now(),
            groups=groups,
            counts=counts,
            next_cursor=next_cursor,
            has_more=next_cursor is not None,
            limit=limit,
            search=search,
            state=state,
            kind=kind,
            updated_after=updated_after,
        )
