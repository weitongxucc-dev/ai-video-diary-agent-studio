"""The conversation composer reads and compacts its own Pi context."""
from __future__ import annotations

import subprocess
from json import JSONDecodeError
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, ValidationError

from app.assistant.context_capacity import inspect_capacity, recovered_compaction, run_context_compaction
from app.assistant.context_compaction_repository import ContextCompactionSourceUnavailable
from app.assistant.failures import AssistantUnavailable
from app.assistant.model_budget import ModelAdmission, model_connection_identity
from app.assistant.runtime_configuration import _configured_model
from app.assistant.turn_control import AssistantStopped
from app.conversation_repository import ConversationTurnAlreadyRunning, ConversationTurnRequestConflict
from app.llm_connections import (
    LlmConnectionSelectionError, _default_binding, _require_thinking_level, _selected_connection, _selected_slot,
)
from app.schemas import TaskLlmConnectionSelection
from app.workspace_settings import WorkspaceSecretStoreError, observe_workspace_connection, workspace_connection_lock


class ContextCompactionRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_id: UUID
    binding: TaskLlmConnectionSelection | None = None


_MESSAGES = {
    'history_changed': '对话内容已变化，请重新查看容量。',
    'not_allowed': '暂时无法确认压缩权限或费用。请检查设置后再试。',
    'not_enough_history': '这段对话还没有足够的内容可以压缩。',
    'failed': '这次没有压缩成功。',
    'interrupted': '暂时无法确认压缩结果。请查看这次操作的结果。',
}


_CONFIG_READ_ERRORS = (WorkspaceSecretStoreError, OSError, UnicodeDecodeError, JSONDecodeError)


def _selected_model(workspace_id, observed, selection, revision):
    """Resolve catalog facts only, without obtaining a credential."""
    if selection is None:
        if observed.llm_provider_needs_observation:
            return None
        provider, endpoint, model = (observed.effective_llm_provider, observed.effective_llm_base_url,
                                     observed.effective_llm_model)
        origin = 'default'
    elif selection['connection_id'] == 'default':
        if observed.llm_provider_needs_observation or revision != selection['revision']:
            return None
        if (not observed.llm_allows_anonymous_local
                and observed.effective_llm_api_key_status in ('missing', 'unavailable')):
            return None
        provider, endpoint, model = _default_binding(observed, selection)
        origin = 'default'
    else:
        with workspace_connection_lock(workspace_id):
            saved = _selected_connection(_selected_slot(workspace_id, selection), selection)
        provider, endpoint, model = saved['provider'], saved['base_url'], selection['model']
        origin = 'extra'
    if selection is not None and (level := selection.get('thinking_level')) is not None:
        _require_thinking_level(provider, endpoint, model, level)
    connections = {model_connection_identity(provider, endpoint, origin)}
    if origin == 'default':
        # Earlier default replies recorded the endpoint without an origin tag.
        connections.add(model_connection_identity(provider, endpoint, None))
    return dict(provider=provider, baseUrl=endpoint, id=model), connections


def _binding(settings, selection):
    return dict(selection=selection, provider=settings.effective_llm_provider, model=settings.effective_llm_model,
                connection=model_connection_identity(settings.effective_llm_provider, settings.effective_llm_base_url,
                                                     settings.llm_connection_origin))


def _public_receipt(receipt, local_settings_for, scope):
    if receipt is None:
        return None
    outcome = receipt['result']['outcome']
    reason = receipt['result'].get('reason')
    if outcome == 'unknown':
        try:
            snapshot = inspect_capacity(local_settings_for(), scope,
                                        before_entry_id=receipt['request_context']['before_entry_id'])
        except AssistantUnavailable:
            snapshot = {}
        if recovered_compaction(receipt, snapshot):
            outcome, reason = 'completed', None
    value = dict(request_id=receipt['request_id'], status=outcome)
    if reason in _MESSAGES:
        value['message'] = _MESSAGES[reason]
    return value


def build_context_capacity_router(*, conversations_for, owned_conversation, validate_scope, task_access,
                                  require_actor, observed_settings_for, settings_for, connection_access,
                                  selected_settings_for, local_settings_for):
    from app.assistant_pi import _run_pi_streaming, _session_control

    router = APIRouter(prefix='/api/assistant/conversations/{conversation_id}/context')

    def owned(request, conversation_id):
        workspace_id, member_id, row = owned_conversation(request, conversation_id)
        validate_scope(request, row['scope_kind'], row['scope_id'])
        return dict(workspace_id=workspace_id, member_id=member_id, conversation_id=conversation_id), row

    @router.get('')
    def read_capacity(conversation_id: str, request: Request, binding: str | None = Query(default=None, max_length=1024)):
        scope, _ = owned(request, conversation_id)
        workspace_id = scope['workspace_id']
        selection = None
        if binding is not None:
            connection_access(request, workspace_id)
            try:
                selection = TaskLlmConnectionSelection.model_validate_json(binding).model_dump(exclude_none=True)
            except ValidationError:
                raise HTTPException(422, '请重新选择这次使用的文字服务。') from None
        repo = conversations_for()
        busy = repo.has_running_turn(conversation_id)
        receipt = repo.read_context_compaction(**scope)
        response = dict(usage=None, busy=busy, can_compact=False)
        try:
            if selection is not None and selection['connection_id'] == 'default':
                observed, revision = observe_workspace_connection(workspace_id, observed_settings_for)
            else:
                observed, revision = observed_settings_for(workspace_id), None
            selected = _selected_model(workspace_id, observed, selection, revision)
        except (*_CONFIG_READ_ERRORS, LlmConnectionSelectionError):
            selected = None
            response['binding_unavailable'] = True
        if selected is None:
            if selection is not None:
                response['binding_unavailable'] = True
        else:
            model, connections = selected
            try:
                snapshot = inspect_capacity(observed, scope, model=model)
            except AssistantUnavailable:
                snapshot = {}
            source = snapshot.get('source_entry_id')
            if source:
                matching = [result for turn in repo.list_turns(conversation_id)
                            if (result := turn.get('result')) and turn['status'] == 'completed'
                            and result.get('session_id') == snapshot['session_id']
                            and result.get('context_source_entry_id') == source]
                if len(matching) == 1:
                    pending = repo.read_context_compaction(**scope, session_id=snapshot['session_id'], source_entry_id=source)
                    if pending is not None:
                        receipt = pending
                    if matching[0].get('context_source_connection') in connections:
                        response['usage'] = snapshot.get('usage')
                    response['can_compact'] = bool(selection and not busy and snapshot.get('compactable') and pending is None)
        return {**response, 'compaction': _public_receipt(receipt, local_settings_for, scope)}

    @router.get('/compactions')
    def read_latest_compaction(conversation_id: str, request: Request):
        scope, _ = owned(request, conversation_id)
        receipt = conversations_for().read_context_compaction(**scope)
        return _public_receipt(receipt, local_settings_for, scope)

    @router.get('/compactions/{request_id}')
    def read_compaction(conversation_id: str, request_id: UUID, request: Request):
        scope, _ = owned(request, conversation_id)
        receipt = conversations_for().read_context_compaction(**scope, request_id=str(request_id))
        if receipt is None:
            raise HTTPException(404, '找不到这次压缩。可以回到容量入口重新查看。')
        return _public_receipt(receipt, local_settings_for, scope)

    @router.post('/compactions')
    def start_compaction(conversation_id: str, payload: ContextCompactionRequest, request: Request):
        scope, conversation = owned(request, conversation_id)
        workspace_id, member_id = scope['workspace_id'], scope['member_id']
        selection = payload.binding.model_dump(exclude_none=True) if payload.binding else None
        repo = conversations_for()
        request_id = str(payload.request_id)
        previous = repo.read_context_compaction(**scope, request_id=request_id)
        if previous is not None:
            if selection is not None and previous['request_context']['binding']['selection'] != selection:
                raise HTTPException(409, '这次压缩已绑定原来选择的文字服务。')
            return _public_receipt(previous, local_settings_for, scope)
        if selection is None:
            raise HTTPException(409, '请重新查看对话容量，核对这次使用的文字服务。')

        def authorize():
            fresh_scope, fresh_conversation = owned(request, conversation_id)
            if fresh_scope != scope or (fresh_conversation['scope_kind'], fresh_conversation['scope_id']) != (
                    conversation['scope_kind'], conversation['scope_id']):
                raise HTTPException(403, '现在无法压缩这段对话。')
            require_actor(request, workspace_id)
            if conversation['scope_kind'] == 'task':
                task_access(conversation['scope_id'], request, write=True)
            connection_access(request, workspace_id)
            return selected_settings_for(workspace_id, selection)

        try:
            settings = authorize()
            endpoint, model, _ = _configured_model(settings)
            snapshot = inspect_capacity(settings, scope, model=dict(
                provider=settings.effective_llm_provider, baseUrl=endpoint, id=model,
            ))
        except LlmConnectionSelectionError as exc:
            raise HTTPException(exc.status_code, dict(error=exc.code, reason=exc.message,
                                                      submission_effect='not_submitted')) from None
        except HTTPException as exc:
            if exc.status_code != 503:
                raise
            raise HTTPException(503, dict(reason='暂时无法核对这次压缩的权限。',
                                          submission_effect='not_submitted'), headers=exc.headers) from None
        except _CONFIG_READ_ERRORS:
            raise HTTPException(503, dict(error='llm_connection_unavailable', submission_effect='not_submitted',
                                          reason='暂时无法核对文字服务，请重新查看对话容量。')) from None
        except AssistantUnavailable:
            raise HTTPException(409, '暂时无法压缩这段对话。请核对当前文字服务和对话容量。') from None
        if not snapshot.get('compactable'):
            raise HTTPException(409, '这段对话目前没有可以压缩的内容。')
        admission = ModelAdmission.from_settings(settings)
        local = settings.llm_allows_anonymous_local
        if not local and (admission is None or admission.policy is None or admission.rate is None):
            raise HTTPException(409, _MESSAGES['not_allowed'])
        binding = {**_binding(settings, selection), 'requires_reservation': not local}
        lock = _session_control.get(snapshot['session_id'])
        if not lock.acquire(blocking=False):
            previous = repo.read_context_compaction(**scope, request_id=request_id)
            if previous is not None and previous['request_context']['binding'] == binding:
                return _public_receipt(previous, local_settings_for, scope)
            raise HTTPException(409, '这段对话正在处理，稍后可再压缩。')
        try:
            try:
                receipt, created = repo.begin_context_compaction(
                    **scope, request_id=request_id, session_id=snapshot['session_id'],
                    before_entry_id=snapshot['before_entry_id'], source_entry_id=snapshot['source_entry_id'], binding=binding,
                )
            except (ContextCompactionSourceUnavailable, ConversationTurnAlreadyRunning, ConversationTurnRequestConflict) as exc:
                raise HTTPException(409, str(exc)) from None
            except KeyError:
                raise HTTPException(404, '找不到这段对话。') from None
            if not created:
                return _public_receipt(receipt, local_settings_for, scope)

            def reserve(event):
                try:
                    current = authorize()
                except (*_CONFIG_READ_ERRORS, HTTPException, LlmConnectionSelectionError):
                    return False
                expected = (binding['provider'], binding['model'], binding['connection'])
                attempt = event.get('attempt', {})
                if ({**_binding(current, selection), 'requires_reservation': not current.llm_allows_anonymous_local} != binding
                        or current.effective_llm_api_key != settings.effective_llm_api_key
                        or (attempt.get('provider'), attempt.get('model'), attempt.get('connection')) != expected):
                    return False
                if local:
                    return current.llm_allows_anonymous_local
                if ModelAdmission.from_settings(current) != admission:
                    return False
                return repo.reserve_model_attempt(workspace_id, member_id, conversation_id, receipt['turn_id'],
                                                  admission, event, detailed=True)

            try:
                outcome = run_context_compaction(settings, scope, conversation, receipt, run_process=_run_pi_streaming,
                                                 reserve_model=reserve, attempt_sink=repo.record_model_attempt)
            except (AssistantUnavailable, AssistantStopped, OSError, subprocess.TimeoutExpired):
                outcome = dict(outcome='unknown', reason='interrupted')
            except Exception:
                repo.finish_context_compaction(**scope, request_id=request_id, outcome='unknown', reason='interrupted')
                raise
            result = repo.finish_context_compaction(**scope, request_id=request_id, **outcome)
            return _public_receipt(result, local_settings_for, scope)
        finally:
            lock.release()

    return router
