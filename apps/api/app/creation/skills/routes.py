"""Member-scoped HTTP entry points for the speech editing use case."""
from contextlib import nullcontext

from fastapi import APIRouter, HTTPException, Request
from fastapi.encoders import jsonable_encoder

from app.creation.editing.metadata_use_case import EditPreviewRejected

from .semantic_trim import TrimRequest, read_speech_facts, run_semantic_trim, select_deletions


def build_semantic_trim_router(*, repository_for, access_for, actor_for, settings_for, exact_case_for):
    router = APIRouter(prefix='/api/creation-tasks/{task_id}/skills')

    @router.get('/compact-speech-document')
    def compact_speech_document(task_id: str, request: Request):
        task, member = access_for(task_id, request)
        try:
            return jsonable_encoder(read_speech_facts(repository_for(), task, member).response())
        except EditPreviewRejected as exc:
            raise HTTPException(exc.status_code, exc.detail) from exc

    @router.post('/semantic-trim')
    def semantic_trim(task_id: str, payload: TrimRequest, request: Request):
        task, member = access_for(task_id, request, write=True)
        actor = actor_for(request, task.workspace_id, member)
        if actor is None:
            raise HTTPException(403, '请先登录后再准备精剪。')
        repository = repository_for()
        identity = {'member_id': member, 'local_diagnostic': False}

        def guard(connection):
            with (repository._connect() if connection is None else nullcontext(connection)) as conn:
                current = repository.task_records.get_creation_task(task.workspace_id, task.id, connection=conn)
                if current.owner_user_id and current.owner_user_id != member:
                    raise EditPreviewRejected(403, '当前成员不能修改此作品。')

        def submit(edit, verify_evidence):
            result = exact_case_for(write_guard=verify_evidence).submit_preview(
                None, actor, task, edit, identity=identity, project_media=None, draft_only=True)
            if result.status_code >= 400:
                raise EditPreviewRejected(result.status_code, result.value.get('detail', result.value))
            return result.value

        instruction = '按目标时长精简口播。'
        try:
            return run_semantic_trim(repository, task, member, payload, instruction=instruction,
                select=lambda document: select_deletions(settings_for(task.workspace_id), document,
                    payload.target_duration_ms, instruction, payload.request_id),
                submit=submit, write_guard=guard)
        except EditPreviewRejected as exc:
            raise HTTPException(exc.status_code, exc.detail) from exc

    return router
