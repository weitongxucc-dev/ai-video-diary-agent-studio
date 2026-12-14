"""任务作业进度：只读既有持久化的 JobRun，不新增进度事实源。

任务页读取已落库的 JobRun。自创建经过包含排队和中断；最近一次启动后的经过
从该行的 started_at 起算。两者均不代表媒体净执行时间。

等待与处理估时分开记录：只有作业行里真的有对应事实才给值，否则明确未知。
估时的计算依据和更新时间一起给出；没有任何可信样本时写「尚无法预计」，不编造
百分比或完成倒计时。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from app.creation.contracts import JobRun

# 作业正在占用设备的哪种状态：这些要分开说，忙碌不是错误。
# 作业正在占用设备的哪种状态：只有这两种还活着。interrupted 表示这次执行已经
# 终止（可另行重试），不算活跃，否则旧的中断记录会遮住后来的重试结果。
_ACTIVE_STATUSES = frozenset({"queued", "running"})


@dataclass(frozen=True)
class JobProgressView:
    """一条作业在任务页上的真实读数。"""

    id: str
    kind: str
    status: str
    progress: int
    attempt: int
    started_at: datetime | None
    finished_at: datetime | None
    updated_at: datetime
    elapsed_seconds: float | None
    failure_reason: str | None
    impact: str | None
    repair_action: str | None
    # 等待估时和处理估时各自独立；没有可信依据就是 None（界面写未知）。
    wait_estimate_seconds: float | None = None
    processing_estimate_seconds: float | None = None
    estimate_basis: str | None = None
    missing_device_request: bool = False
    since_created_seconds: float | None = None


def _seconds_between(start: datetime | None, end: datetime | None) -> float | None:
    if start is None or end is None or start.utcoffset() is None or end.utcoffset() is None or end < start:
        return None
    return (end - start).total_seconds()


def job_progress_view(run: JobRun, *, now: datetime, missing_device_request: bool = False) -> JobProgressView:
    """把一条 JobRun 投影成任务页读数，并显式说明哪些估时未知。"""
    active = run.status in _ACTIVE_STATUSES
    job_end = now if active else run.finished_at
    elapsed = _seconds_between(run.started_at, run.finished_at or job_end)
    if not active and run.started_at is not None and elapsed is None:
        job_end = None  # The terminal endpoint must also follow the last recorded start.
    return JobProgressView(
        id=run.id,
        kind=run.kind,
        status=run.status,
        # 只报告作业自己写下来的进度；阶段序号不是进度。
        progress=run.progress,
        attempt=run.attempt,
        started_at=run.started_at,
        finished_at=run.finished_at,
        updated_at=run.updated_at,
        elapsed_seconds=elapsed,
        since_created_seconds=_seconds_between(run.created_at, job_end),
        failure_reason=run.failure_reason,
        impact=run.impact,
        repair_action=run.repair_action,
        # 本单不产出估时：当前这一次已耗时不是对下一次的可信预测样本，没有
        # 排队的可考依据，两项都保持未知，界面写明尚无法预计。
        wait_estimate_seconds=None,
        processing_estimate_seconds=None,
        estimate_basis=None,
        missing_device_request=missing_device_request,
    )


def summarize_job_progress(
    runs: list[JobRun], *, now: datetime, missing_request_job_ids: set[str]
) -> tuple[list[JobProgressView], JobProgressView | None]:
    """Preserve all records and select the latest active job with a valid binding."""
    views = [job_progress_view(run, now=now, missing_device_request=run.id in missing_request_job_ids) for run in runs]
    trackable = [view for view in views if not view.missing_device_request]
    active = [view for view in trackable if view.status in _ACTIVE_STATUSES]
    current = active[-1] if active else (trackable[-1] if trackable else None)
    return views, current
