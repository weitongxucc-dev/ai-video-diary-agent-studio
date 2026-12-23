"""Member-scoped HTTP entry points for the speech editing use case."""
from contextlib import nullcontext

from fastapi import APIRouter, HTTPException, Request
from fastapi.encoders import jsonable_encoder

from app.creation.editing.metadata_use_case import EditPreviewRejected

from .semantic_trim import TrimRequest, read_speech_facts, run_semantic_trim, select_deletions


def build_semantic_trim_router(*, repository_for, access_for, actor_for, settings_for, exact_case_for,
                               conversations_for=None, turn_settings_for=None):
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

        instruction = '按目标时长精简口播。'
        conversations = conversations_for() if conversations_for is not None else None
        scope = None
        selected_settings = None
        origin = None
        if conversations is not None:
            if payload.assistant_turn_id:
                try:
                    source = conversations.task_turn_source(payload.assistant_turn_id, task.workspace_id, member, task.id)
                except ValueError as exc:
                    raise HTTPException(409, '原对话轮次已失效，请打开作品重新发起精剪。') from exc
                scope = (task.workspace_id, member, source['conversation_id'], payload.assistant_turn_id)
                if source.get('raw_command'):
                    instruction = source['raw_command']
                origin = {**source, 'assistant_turn_id': payload.assistant_turn_id}
                if turn_settings_for is not None:
                    from app.assistant.failures import AssistantUnavailable

                    goal = {
                        'original_turn_id': payload.assistant_turn_id,
                        'workspace_id': task.workspace_id,
                        'member_id': member,
                        'conversation_id': source['conversation_id'],
                        'request_context': source.get('context') or {},
                    }
                    try:
                        selected_settings = turn_settings_for(goal)
                    except AssistantUnavailable as exc:
                        raise HTTPException(409, str(exc)) from exc
            else:
                conv = conversations.get_current(task.workspace_id, member, 'task', task.id)
                if conv is not None:
                    turns = [t for t in conversations.list_turns(conv['id'])
                             if (t.get('result') or {}).get('kind') != 'task_progress' and (t.get('user_message') or '').strip()]
                    if turns:
                        turn = turns[-1]
                        scope = (task.workspace_id, member, conv['id'], turn['id'])
                        if turn.get('user_message'):
                            instruction = turn['user_message']
                        if turn_settings_for is not None:
                            from app.assistant.failures import AssistantUnavailable

                            goal = {
                                'original_turn_id': turn['id'],
                                'workspace_id': task.workspace_id,
                                'member_id': member,
                                'conversation_id': conv['id'],
                                'request_context': {},
                            }
                            try:
                                selected_settings = turn_settings_for(goal)
                            except AssistantUnavailable as exc:
                                raise HTTPException(409, str(exc)) from exc

        def submit(edit, verify_evidence, on_commit=None):
            result = exact_case_for(write_guard=verify_evidence).submit_preview(
                None, actor, task, edit, identity=identity, origin=origin, project_media=None,
                draft_only=True, on_commit=on_commit)
            if result.status_code >= 400:
                raise EditPreviewRejected(result.status_code, result.value.get('detail', result.value))
            return result.value

        try:
            return run_semantic_trim(repository, task, member, payload, instruction=instruction,
                select=lambda document: select_deletions(
                    selected_settings if selected_settings is not None else settings_for(task.workspace_id),
                    document, payload.target_duration_ms, instruction, payload.request_id,
                    conversations=conversations, scope=scope),
                submit=submit, write_guard=guard, origin=origin)
        except EditPreviewRejected as exc:
            raise HTTPException(exc.status_code, exc.detail) from exc

    return router
