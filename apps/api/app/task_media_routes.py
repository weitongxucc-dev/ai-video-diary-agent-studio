"""Task-media job HTTP adapters; persistence and scheduling remain with their original owners."""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from app.creation.media_result_use_case import MediaResultRejected, is_exact_clip_preview
from app.device_resource_status import preparation_error_detail
from app.task_media_submission_use_case import TaskMediaSubmissionRejected, TaskMediaSubmissionUseCase, read_bound_media_submission


def _public_job(media, task_id, job_id, actor):
    try:
        job, event = media.read_public(actor.workspace_id, job_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail='任务媒体作业不存在') from exc
    if job.task_id != task_id or media.actor_for_media(job, event) != actor:
        raise HTTPException(status_code=404, detail='任务媒体作业不存在')
    return job, event


def build_task_media_router(*, workspace_for, actor_for, task_for, list_for, read_for, read_components_for, runtime_for, repository_for, receipt_for, observations_for, output_for=None, file_response_for=None, submit_for=None, route_names) -> APIRouter:
    router = APIRouter()

    @router.get('/api/creation-tasks/{task_id}/media-cut-source')
    def check_task_media_cut_source(task_id: str, request: Request, base_version_id: str, asset_id: str):
        actor = actor_for()(request, workspace_for()(request))
        task_for()(actor.workspace_id, task_id)
        try:
            TaskMediaSubmissionUseCase(repository_for(), task_media=None).check_source(
                actor, task_id, base_version_id, asset_id)
        except TaskMediaSubmissionRejected as exc:
            raise HTTPException(exc.status_code, exc.detail) from exc
        return {'ready': True}

    @router.post('/api/creation-tasks/{task_id}/media-cut-source', status_code=202)
    def prepare_task_media_cut_source(task_id: str, request: Request, base_version_id: str, asset_id: str):
        actor = actor_for()(request, workspace_for()(request))
        task_for()(actor.workspace_id, task_id)
        try:
            use_case = TaskMediaSubmissionUseCase(repository_for(), task_media=None)

            def current_owned_source(connection=None):
                asset = use_case.current_source(actor, task_id, base_version_id, asset_id, connection=connection)
                if asset.owner_user_id != (actor.user_id or actor.member_id):
                    raise PermissionError("请由素材所有者发起截取素材检测。")
                if asset.analysis_status != "ready":
                    raise ValueError("请先在素材库完成原素材分析。")
                return asset

            asset = current_owned_source()
            runtime = runtime_for()()
            request_id = runtime.registrations["material_asset"].executor.request_completed_source_probe(
                asset, current_owned_source)
            runtime.wake()
            return {"request_id": request_id}
        except TaskMediaSubmissionRejected as exc:
            raise HTTPException(exc.status_code, exc.detail) from exc
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        except (ValueError, OSError) as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.post('/api/creation-tasks/{task_id}/media-jobs')
    def submit_task_media_job(task_id: str, request: Request, payload: dict):
        actor = actor_for()(request, workspace_for()(request))
        if submit_for is None:
            raise HTTPException(status_code=404, detail='媒体提交入口不可用')
        try:
            job, runtime = submit_for()(task_id, actor, payload)
            receipt = receipt_for()(runtime.registrations['creation_job'].owner.task_media, job, actor, runtime)
            return JSONResponse(status_code=202, content=receipt)
        except TaskMediaSubmissionRejected as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
        except HTTPException as exc:
            detail = preparation_error_detail(exc.detail) if exc.status_code == 503 else None
            if detail is None:
                raise
            raise HTTPException(status_code=503, detail=detail) from exc

    @router.get('/api/creation-tasks/{task_id}/media-jobs')
    def list_task_media_jobs(task_id: str, request: Request, cursor: str | None=None, limit: int=20,
                             request_id: UUID | None=None):
        actor = actor_for()(request, workspace_for()(request))
        task = task_for()(actor.workspace_id, task_id)
        if request_id is not None:
            if cursor is not None:
                raise HTTPException(status_code=422, detail='原请求查询不能使用分页位置')
            try:
                job_id, submitted_input = read_bound_media_submission(repository_for(), actor, task.id, str(request_id))
            except KeyError as exc:
                raise HTTPException(status_code=404, detail='任务媒体作业不存在') from exc
            job = read_for()(task_id, job_id, request)
            return {'request_id': str(request_id), 'items': [job], 'next_cursor': None,
                    'submitted_input': submitted_input}
        try:
            return list_for()(task, actor, cursor=cursor, limit=limit)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail='媒体作业分页位置不存在') from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get('/api/creation-tasks/{task_id}/media-jobs/{job_id}')
    def get_task_media_job(task_id: str, job_id: str, request: Request):
        return read_for()(task_id, job_id, request)

    @router.get('/api/creation-tasks/{task_id}/media-jobs/{job_id}/outputs/{output_index}')
    def get_task_media_output(task_id: str, job_id: str, output_index: int, request: Request):
        if output_for is None or file_response_for is None:
            raise HTTPException(status_code=404, detail='媒体输出读取入口不可用')
        try:
            path = output_for()(task_id, job_id, output_index, request)
        except MediaResultRejected as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
        return file_response_for()(path, media_type='video/mp4', filename=path.name,
                                   content_disposition_type='inline', headers={'Cache-Control': 'no-store'})

    @router.post('/api/creation-tasks/{task_id}/media-jobs/{job_id}/cancel')
    def cancel_task_media_job(task_id: str, job_id: str, request: Request):
        actor = actor_for()(request, workspace_for()(request))
        observed_media, _requests = read_components_for()()
        observed_job, _ = _public_job(observed_media, task_id, job_id, actor)
        if not observed_media.cancellation_pending(observed_job):
            return read_for()(task_id, job_id, request)
        runtime = runtime_for()()
        media = runtime.registrations['creation_job'].owner.task_media
        job, _ = _public_job(media, task_id, job_id, actor)
        media.cancel(runtime, job, actor)
        return receipt_for()(media, job, actor, runtime)

    @router.post('/api/creation-tasks/{task_id}/media-jobs/{job_id}/retry')
    def retry_task_media_job(task_id: str, job_id: str, request: Request,
                             expected_attempt_number: Annotated[int | None, Query(ge=1)] = None):
        actor = actor_for()(request, workspace_for()(request))
        observed_media, _requests = read_components_for()()
        _, event = _public_job(observed_media, task_id, job_id, actor)
        if expected_attempt_number is not None and not is_exact_clip_preview(event):
            raise HTTPException(status_code=422, detail='这项作业不支持按原处理记录重试。')
        runtime = runtime_for()()
        media = runtime.registrations['creation_job'].owner.task_media
        job, _ = _public_job(media, task_id, job_id, actor)
        reason = 'result_invalid' if job.status == 'succeeded' and (not observations_for()().published_outputs_current(job)) else job.status
        if reason not in {'failed', 'cancelled', 'result_invalid'}:
            raise HTTPException(status_code=409, detail='只有失败或已取消的媒体作业可以显式重试')
        with repository_for()._connect() as conn:
            saved = conn.execute("SELECT id FROM device_work_requests WHERE workspace_id=? AND owner_id=? AND owner_type='creation_job'", (job.workspace_id, job.id)).fetchone()
        if saved is None:
            raise HTTPException(status_code=409, detail='媒体作业没有可核验的原设备请求')

        def require_expected_attempt(conn):
            current = conn.execute('SELECT attempt_number FROM device_work_requests WHERE id=?', (saved['id'],)).fetchone()
            if current is None or current['attempt_number'] != expected_attempt_number:
                raise ValueError('原预览的处理记录已变化，请重新查看当前进度。')

        try:
            runtime.scheduler.retry_existing(saved['id'], actor, reason=reason,
                write_guard=require_expected_attempt if expected_attempt_number is not None else None)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        runtime.wake()
        receipt = receipt_for()(media, job, actor, runtime)
        receipt['result'] = None
        return JSONResponse(status_code=202, content=receipt)

    @router.post('/api/creation-tasks/{task_id}/media-jobs/{job_id}/restore-resume', status_code=202)
    def resume_restored_media_job(task_id: str, job_id: str, request_id: UUID, request: Request):
        actor = actor_for()(request, workspace_for()(request))
        media, _ = read_components_for()()
        try:
            queue_id, replay = media.release_restored_request(actor, task_id, job_id, str(request_id))
        except KeyError as exc:
            raise HTTPException(404, '找不到可继续的原作业与请求') from exc
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        try:
            runtime_for()().wake()
        except HTTPException as exc:
            return {"job_id": job_id, "request_id": str(request_id), "device_request_id": queue_id,
                    "recovered": replay, "status": "waiting_for_runtime", "detail": exc.detail}
        return {"job_id": job_id, "request_id": str(request_id), "device_request_id": queue_id,
                "recovered": replay, "status": "released"}
    router.routes = [route for route in router.routes if route.name in route_names]
    return router
