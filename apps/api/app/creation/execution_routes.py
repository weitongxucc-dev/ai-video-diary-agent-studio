"""HTTP adapters for creation execution; persistence stays with the existing owners."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request

from app.creation.contracts import CreationTask, JobRun, TaskEvent
from app.creation.execution_control import CreationExecutionControl, ExecutionControlRejected
from app.device_resource_status import execution_runtime_before_submit
from app.creation_execution import ExecutionStartRequest
from app.creation.execution_submission_receipts import (
    ExecutionRequestReplay, ExecutionSubmission,
)
from app.creation.media_job_timing import DeviceQueueWindow, project_job_device_queue, project_job_media_timing
from app.device_accounts import DeviceAccountError
from app.device_scheduler import RecoveryBlocked
from app.job_progress import summarize_job_progress
from app.schemas import (
    CurrentJobProgressResponse,
    JobProgressResponse,
    SegmentVisualDecisionAdoptRequest,
    TaskJobProgressResponse,
)


def build_creation_execution_router(
    *,
    control_for: Callable[[], CreationExecutionControl],
    workspace_for: Callable[[Request], str],
    readable_task: Callable[[Request, str], CreationTask],
    task_for: Callable[[str, str], object],
    request_actor: Callable[[Request, str], object | None],
    require_actor: Callable[[Request, str], object],
    require_task_open: Callable[[Request, str, str], None],
    runtime_for_execution: Callable[[], object],
    current_runtime: Callable[[], object | None],
    list_job_progress_runs: Callable[[str, str, str | None], tuple[list[JobRun], set[str]]],
    read_job_progress_turn: Callable[[Request, JobRun], str | None],
    read_job_timing_facts: Callable[[str, str, str, str], tuple[list[TaskEvent], list[DeviceQueueWindow]]],
    assistant_source: Callable[
        [str, Request, UUID | None, str, str | None],
        tuple[dict[str, object] | None, dict[str, object] | None],
    ],
    bind_assistant_result: Callable[..., dict[str, object]],
    read_bound_result: Callable[[str, Request, str], dict[str, object]],
) -> APIRouter:
    """Bind finite HTTP ports without owning a runtime or importing the assembly.

    The three assistant ports still belong to the host's existing source/receipt
    orchestration. They are not new business implementations in this adapter.
    Runtime acquisition may start execution; current_runtime only observes it.
    """
    router = APIRouter()

    def execution_status(workspace_id: str, task_id: str, *, actor=None) -> dict[str, object]:
        try:
            return control_for().status(
                workspace_id, task_id, verify_media=current_runtime() is None, actor=actor)
        except ExecutionControlRejected as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.get("/api/creation-tasks/{task_id}/execution/preview")
    def preview_creation_execution(task_id: str, request: Request) -> dict[str, object]:
        readable_task(request, task_id)
        workspace_id = workspace_for(request)

        def preview_actor():
            try:
                return request_actor(request, workspace_id)
            except DeviceAccountError:
                return None
            except HTTPException as exc:
                if exc.status_code != 403:
                    raise
                return None

        try:
            return control_for().preview(workspace_id, task_id, actor_for=preview_actor)
        except ExecutionControlRejected as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.get("/api/creation-tasks/{task_id}/execution")
    def get_creation_execution(task_id: str, request: Request, job_id: str | None = None) -> dict[str, object]:
        readable_task(request, task_id)
        if job_id is not None:
            try:
                return read_bound_result(task_id, request, job_id)
            except KeyError as exc:
                raise HTTPException(status_code=404, detail="原制作作业不存在") from exc
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        return execution_status(workspace_for(request),task_id,
            actor=request_actor(request,workspace_for(request)))

    @router.get('/api/creation-tasks/{task_id}/execution/jobs/{job_id}/sections/{section_id}/visual-decision')
    def get_segment_visual_decision(task_id: str, job_id: str, section_id: str, request: Request,
            offset: int=Query(default=0,ge=0),limit: int=Query(default=8,ge=1,le=8)):
        readable_task(request,task_id)
        ws=workspace_for(request)
        try:
            return control_for().read_visual_decision(ws,task_id,job_id,section_id,
                require_actor(request,ws),offset=offset,limit=limit)
        except PermissionError as exc:
            raise HTTPException(status_code=403,detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404,detail='原画面决定不存在') from exc
        except ValueError as exc:
            raise HTTPException(status_code=409,detail=str(exc)) from exc

    @router.post('/api/creation-tasks/{task_id}/execution/jobs/{job_id}/sections/{section_id}/visual-decision')
    def adopt_segment_visual_decision(task_id: str, job_id: str, section_id: str, request: Request,
            payload: SegmentVisualDecisionAdoptRequest):
        readable_task(request,task_id)
        ws=workspace_for(request)
        require_task_open(request,ws,task_id)
        try:
            return control_for().adopt_visual_decision(ws,task_id,job_id,section_id,
                require_actor(request,ws),payload,runtime=runtime_for_execution())
        except ExecutionControlRejected as exc:
            raise HTTPException(status_code=exc.status_code,detail=exc.detail) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403,detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404,detail='原画面决定不存在') from exc
        except (ValueError,OSError,RecoveryBlocked) as exc:
            raise HTTPException(status_code=409,detail=str(exc)) from exc

    @router.get(
        "/api/creation-tasks/{task_id}/job-runs",
        response_model=TaskJobProgressResponse,
    )
    def get_task_job_progress(task_id: str, request: Request, job_id: str | None = None) -> TaskJobProgressResponse:
        """只读已登记的作业。指定 job_id 时只返回该作品的匹配作业，未命中时不回退到最新作业。

        进度、已耗时、更新时间和失败原因都来自这些记录；重开应用读到的是同一批
        作业，页面关闭不改变它们。等待与处理估时分开，没有可信样本就是未知。
        """
        workspace_id = workspace_for(request)
        readable_task(request, task_id)
        try:
            runs, missing_request_job_ids = list_job_progress_runs(workspace_id, task_id, job_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="creation task not found") from exc
        items, current = summarize_job_progress(runs, now=datetime.now(UTC),
                                                missing_request_job_ids=missing_request_job_ids)
        current_response = None
        if current is not None:
            run = next(run for run in reversed(runs) if run.id == current.id)
            current_response = CurrentJobProgressResponse.model_validate(current, from_attributes=True)
            current_response.assistant_turn_id = read_job_progress_turn(request, run)
        return TaskJobProgressResponse(
            task_id=task_id,
            current=current_response,
            items=[JobProgressResponse.model_validate(item, from_attributes=True) for item in items],
            total_count=len(items),
        )

    @router.get("/api/creation-tasks/{task_id}/job-runs/{job_id}/timing")
    def get_task_job_timing(task_id: str, job_id: str, request: Request) -> dict:
        workspace_id = workspace_for(request)
        readable_task(request, task_id)
        actor = require_actor(request, workspace_id)
        try:
            events, windows = read_job_timing_facts(workspace_id, task_id, job_id, actor.member_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="creation job not found") from exc
        queue = project_job_device_queue(windows, events)
        return {"workspace_id": workspace_id, "task_id": task_id, "job_id": job_id,
                "device_queue_ms": queue[0]["duration_ms"] if len(queue) == 1 else None,
                "device_queue_windows": queue, "media_units": project_job_media_timing(events)}

    def external_submission(request, task_id, request_id, action, inputs):
        workspace_id = workspace_for(request)
        task = readable_task(request, task_id)
        actor = require_actor(request, workspace_id)
        if task.owner_user_id != (actor.user_id or actor.member_id):
            raise HTTPException(status_code=404, detail="原制作请求不存在")
        return ExecutionSubmission(request_id, actor, task_id, action, inputs, task.current_timeline_version_id)

    def external_receipt(submission, *, check_inputs=False):
        try:
            repository = control_for().repository
            with repository.execution_inputs.creation_execution_read() as connection:
                return submission.find(repository, connection=connection, check_inputs=check_inputs)
        except KeyError as exc:
            raise HTTPException(status_code=409, detail="原制作回执的作业不可核验") from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    def submit_external(submission, operation):
        receipt = external_receipt(submission, check_inputs=True)
        if receipt is not None:
            return receipt
        try:
            operation(runtime_for_execution())
        except (ExecutionRequestReplay, ExecutionControlRejected) as exc:
            receipt = external_receipt(submission, check_inputs=True)
            if receipt is not None:
                return receipt
            if isinstance(exc, ExecutionControlRejected):
                raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
            raise HTTPException(status_code=409, detail="原制作提交待核对") from exc
        receipt = external_receipt(submission, check_inputs=True)
        if receipt is None:
            raise HTTPException(status_code=503, detail="制作提交结果未知，请查询原请求")
        return receipt

    @router.get("/api/creation-tasks/{task_id}/execution/requests/{request_id}")
    def get_creation_execution_request(task_id: str, request_id: UUID, request: Request) -> dict[str, object]:
        receipt = external_receipt(external_submission(request, task_id, request_id, "", {}))
        if receipt is None:
            raise HTTPException(status_code=404, detail="原制作请求不存在")
        return receipt

    @router.post("/api/creation-tasks/{task_id}/execution/start", status_code=202)
    def start_creation_execution(task_id: str, request: Request, payload: ExecutionStartRequest,
                                 assistant_turn_id: UUID | None = None, request_id: UUID | None = None,
                                 expected_timeline_version_id: str | None = None) -> dict[str, object]:
        workspace_id = workspace_for(request)
        require_task_open(request,workspace_id,task_id)
        if not payload.requirements_confirmed:
            raise HTTPException(status_code=409, detail="请先确认实际文案与本次制作要求")
        if request_id is not None:
            if assistant_turn_id is not None:
                raise HTTPException(status_code=422, detail="外部制作请求不能绑定助手回合")
            submission = external_submission(request, task_id, request_id, "start",
                                             {"script_id": payload.script_id, "input_digest": payload.input_digest,
                                              **({"timeline_version_id": expected_timeline_version_id or None}
                                                 if expected_timeline_version_id is not None else {})})
            return submit_external(submission, lambda runtime: control_for().start(
                workspace_id, task_id, payload.script_id, payload.input_digest, submission.actor, runtime,
                verify_media=False, submission=submission))
        source, replay = assistant_source(task_id, request, assistant_turn_id, "start", payload.input_digest)
        if replay is not None:
            return replay
        runtime = execution_runtime_before_submit(runtime_for_execution)
        actor = require_actor(request, workspace_id)
        try:
            # Only the creation transaction can distinguish a first start from
            # a later start that reuses an existing execution.
            result = control_for().start(workspace_id, task_id, payload.script_id, payload.input_digest,
                actor, runtime, verify_media=current_runtime() is None, execution_source=source)
        except ExecutionControlRejected as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
        return bind_assistant_result(task_id, request, str(assistant_turn_id), result, source=source) if source else result

    @router.post("/api/creation-tasks/{task_id}/execution/resume", status_code=202)
    def resume_creation_execution(task_id: str, request: Request, assistant_turn_id: UUID | None = None,
                                  request_id: UUID | None = None, expected_job_id: str | None = None,
                                  expected_input_digest: str | None = None,
                                  expected_timeline_version_id: str | None = None) -> dict[str, object]:
        workspace_id = workspace_for(request)
        require_task_open(request,workspace_id,task_id)
        task_for(workspace_id, task_id)
        if request_id is not None:
            if assistant_turn_id is not None or not expected_job_id or not expected_input_digest:
                raise HTTPException(status_code=422, detail="继续原制作需要作业与输入摘要，不能绑定助手回合")
            submission = external_submission(request, task_id, request_id, "resume",
                                             {"job_id": expected_job_id, "input_digest": expected_input_digest,
                                              **({"timeline_version_id": expected_timeline_version_id or None}
                                                 if expected_timeline_version_id is not None else {})})
            return submit_external(submission, lambda runtime: control_for().resume(
                workspace_id, task_id, submission.actor, runtime, verify_media=False, submission=submission))
        source, replay = assistant_source(task_id, request, assistant_turn_id, "resume", None)
        if replay is not None:
            return replay
        runtime = execution_runtime_before_submit(runtime_for_execution)
        actor = require_actor(request, workspace_id)
        try:
            result = control_for().resume(workspace_id, task_id, actor, runtime, verify_media=current_runtime() is None)
        except ExecutionControlRejected as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
        return bind_assistant_result(task_id, request, str(assistant_turn_id), result, source=source) if source else result

    @router.post("/api/creation-tasks/{task_id}/execution/cancel")
    def cancel_creation_execution(task_id: str, request: Request) -> dict[str, object]:
        workspace_id = workspace_for(request)
        task_for(workspace_id, task_id)
        # 取消不要求整机运行时在场：没有许可通道时也必须能把已经发起的作业停下来。
        runtime = current_runtime()
        actor = request_actor(request, workspace_id)
        if actor is None:
            raise HTTPException(status_code=403, detail="缺少可核查的原制作身份，不能取消")
        try:
            return control_for().cancel(workspace_id, task_id, actor, runtime, verify_media=current_runtime() is None)
        except ExecutionControlRejected as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    return router
