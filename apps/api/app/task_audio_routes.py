"""Task audio HTTP and artifact access; ingress, editing and recording transactions remain owner-owned."""
from uuid import UUID
from fastapi.responses import JSONResponse
from fastapi import APIRouter, Request, UploadFile, File, Query
from pydantic import BaseModel, ConfigDict, Field
from app.audio_timeline import AudioEditRequest, AudioListenRequest
from app.schemas import CreationTaskNarrationResponse, CreationTaskRecordingAdoptRequest, CreationTaskEditPreviewResponse


class CatalogAudioImportRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')

    resource_id: str = Field(min_length=1, max_length=160)
    version: int = Field(ge=1, strict=True)
    request_id: UUID | None = None
    assistant_turn_id: UUID | None = None
    retry_of: UUID | None = None


def build_task_audio_router(*, catalog_for, submit_for, workspace_for, task_for, ingress_for, outputs_for, ingress_error_type_for, http_error_type_for, narration_for, records_for, media_kind_for, actor_for, runtime_for, actor_type_for, audio_for, file_response_for, preview_for, route_names, resource_audio_for=None, resource_source_for=None) -> APIRouter:
    router = APIRouter()

    @router.post('/api/creation-tasks/{task_id}/audio/import')
    def import_creation_task_audio(task_id: str, request: Request, audio: UploadFile=File(...)):
        return submit_for()(task_id, request, 'audio_import', 'audio_source', audio=audio)

    @router.get('/api/creation-tasks/{task_id}/audio/resources/request-id')
    def read_creation_task_audio_resource_request_id(task_id: str, request: Request,
            resource_id: str = Query(min_length=1, max_length=160),
            version: int = Query(ge=1), retry_of: UUID | None = None):
        actor = actor_for()(request, workspace_for()(request))
        if resource_audio_for is None:
            raise http_error_type_for()(status_code=503,detail='资源音频用例尚未装配')
        try:
            return resource_audio_for().locate_manual_request(actor, task_id, resource_id=resource_id,
                version=version, retry_of=retry_of)
        except ingress_error_type_for() as exc:
            raise http_error_type_for()(status_code=exc.status_code,detail=exc.detail) from exc

    @router.post('/api/creation-tasks/{task_id}/audio/resources')
    def import_creation_task_audio_resource(task_id: str, request: Request, payload: CatalogAudioImportRequest):
        workspace_id = workspace_for()(request)
        actor = actor_for()(request, workspace_id)
        if resource_audio_for is None:
            raise http_error_type_for()(status_code=503,detail='资源音频用例尚未装配')
        case = resource_audio_for()
        if payload.assistant_turn_id is not None and (payload.request_id is None or resource_source_for is None):
            raise http_error_type_for()(status_code=409,detail='助手导入缺少可信原请求来源')
        if payload.retry_of is not None and (payload.request_id is None or payload.assistant_turn_id is not None):
            raise http_error_type_for()(status_code=422,detail='资源重试须提供手动导入的请求编号')
        source, guard = (resource_source_for(request,task_id,payload,actor)
                         if payload.assistant_turn_id is not None else (None,None))
        try:
            if payload.assistant_turn_id is None:
                request_id = case.manual_request_id(actor, task_id, resource_id=payload.resource_id,
                    version=payload.version, retry_of=payload.retry_of)
                if payload.request_id is not None and str(payload.request_id) != request_id:
                    raise ingress_error_type_for()(409, '导入请求编号与当前资源尝试不一致')
            else:
                request_id = str(payload.request_id)
            runtime=runtime_for()()
            receipt=case.submit(actor,task_id,resource_id=payload.resource_id,version=payload.version,
                request_id=request_id,source=source,write_guard=guard,runtime=runtime)
            if not receipt.get('job_id'):
                raise http_error_type_for()(status_code=409,detail=receipt)
            job,_=case.media.read(workspace_id,receipt['job_id'])
            body=case.receipt_for(case.media,job,actor,runtime)
            return JSONResponse(status_code=202,content=body)
        except ingress_error_type_for() as exc:
            raise http_error_type_for()(status_code=exc.status_code,detail=exc.detail) from exc

    @router.get('/api/creation-tasks/{task_id}/audio/resource-requests/{request_id}')
    def read_creation_task_audio_resource_request(task_id: str, request_id: UUID, request: Request):
        actor=actor_for()(request,workspace_for()(request))
        if resource_audio_for is None:
            raise http_error_type_for()(status_code=503,detail='资源音频用例尚未装配')
        try:
            return resource_audio_for().read(actor,task_id,str(request_id))
        except ingress_error_type_for() as exc:
            raise http_error_type_for()(status_code=exc.status_code,detail=exc.detail) from exc

    @router.get('/api/creation-tasks/{task_id}/audio/resources/{resource_id}/history')
    def read_creation_task_audio_resource_history(task_id: str, resource_id: str, request: Request, version: int):
        actor=actor_for()(request,workspace_for()(request))
        try:
            return records_for().resource_governance.read_production_history(actor.workspace_id,task_id,
                resource_id,version,user_id=actor.user_id or actor.member_id)
        except (KeyError,ValueError) as exc:
            raise http_error_type_for()(status_code=404 if isinstance(exc,KeyError) else 422,
                detail='资源生产来源不存在或条件无效') from exc

    @router.get('/api/creation-tasks/{task_id}/audio/recordings')
    def list_creation_task_recordings(task_id: str, request: Request):
        workspace_id = workspace_for()(request)
        task = task_for()(workspace_id, task_id)
        return ingress_for()().list_recordings(task, outputs=outputs_for()())

    @router.post('/api/creation-tasks/{task_id}/audio/recordings')
    def save_creation_task_recording(task_id: str, request: Request, audio: UploadFile=File(...)):
        return submit_for()(task_id, request, 'recording_save', 'recording', audio=audio)

    @router.post('/api/creation-tasks/{task_id}/audio/recordings/adopt', response_model=CreationTaskNarrationResponse)
    def adopt_creation_task_recording(task_id: str, request: Request, payload: CreationTaskRecordingAdoptRequest) -> CreationTaskNarrationResponse:
        workspace_id = workspace_for()(request)
        task = task_for()(workspace_id, task_id)
        try:
            task, record = ingress_for()().adopt_recording(task, script_id=payload.script_id, source_section_id=payload.source_section_id, source_ref=payload.source_ref, outputs=outputs_for()())
        except ingress_error_type_for() as exc:
            raise http_error_type_for()(status_code=exc.status_code, detail=exc.detail) from exc
        return narration_for()(task, record)

    def _require_task_media_artifact(record, actor):
        job = records_for().job_records.get_job_run(record.workspace_id, record.producer_job_id)
        if job.kind != media_kind_for():
            return
        if job.task_id != record.task_id or job.status != 'succeeded' or not outputs_for()().published_outputs_current(job):
            raise KeyError(record.id)
        # Fixed ingress files use the original actor and lineage checks in TaskAudio.source.
        if record.kind in {'audio_source', 'task_recording'}:
            return
        runtime = runtime_for()()
        media = runtime.registrations['creation_job'].owner.task_media
        original, event = media.read(record.workspace_id, job.id)
        if actor_type_for().from_event(record.workspace_id, event) != actor or media.verify_identity(actor) != 'ready':
            raise KeyError(record.id)
        if media.check(original, event, actor) != 'ready':
            raise KeyError(record.id)

    @router.get('/api/creation-tasks/{task_id}/audio/artifacts/{artifact_id}')
    def get_creation_task_audio_artifact(task_id: str, artifact_id: str, request: Request):
        workspace_id = workspace_for()(request)
        task_for()(workspace_id, task_id)
        try:
            record = records_for().execution_records.get_artifact_record(workspace_id, artifact_id)
            if record.task_id != task_id:
                raise KeyError(artifact_id)
            actor = actor_for()(request, workspace_id)
            _require_task_media_artifact(record, actor)
            path = audio_for()().source(workspace_id, task_id, record.logical_ref, actor=actor)
        except (KeyError, ValueError, FileNotFoundError, PermissionError) as exc:
            raise http_error_type_for()(status_code=404, detail='当前任务的音频不存在') from exc
        audio_media_types = {'.wav': 'audio/wav', '.webm': 'audio/webm', '.ogg': 'audio/ogg', '.m4a': 'audio/mp4', '.mp4': 'audio/mp4'}
        return file_response_for()(path, media_type=audio_media_types.get(path.suffix))

    @router.get('/api/creation-tasks/{task_id}/audio/waveform/{clip_id}')
    def get_creation_task_audio_waveform(task_id: str, clip_id: str, request: Request):
        return submit_for()(task_id, request, 'audio_waveform', 'waveform', arguments={'clip_id': clip_id})

    @router.post('/api/creation-tasks/{task_id}/audio/listen')
    def listen_creation_task_audio(task_id: str, request: Request, payload: AudioListenRequest):
        return submit_for()(task_id, request, 'audio_listen', 'audio_listen', arguments={'payload': payload.model_dump(mode='json', exclude_unset=True)})

    @router.post('/api/creation-tasks/{task_id}/audio/preview', response_model=CreationTaskEditPreviewResponse)
    def preview_creation_task_audio(task_id: str, request: Request, payload: AudioEditRequest):
        return preview_for()(task_id, request, payload, queue_on_required=True)
    # The manual request-ID read is part of the catalog import entry point.
    if 'import_creation_task_audio_resource' in route_names:
        route_names = (*route_names, 'read_creation_task_audio_resource_request_id')
    router.routes = [route for route in router.routes if route.name in route_names]
    return router
