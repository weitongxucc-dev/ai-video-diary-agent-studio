"""Owned conversation management HTTP routes and current read projections.

Conversation/Admission owners retain persistence, CAS and frozen input rules.
The host supplies finite, lazy identity/source readers, not an application bag.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Literal
from uuid import UUID
from app.assistant.failures import FAILURE_BILLING_REQUIRED, _fail, turn_billing_failure
from app.assistant.model_usage import DiagnosticReason, report_usage
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from app.assistant.inputs import (
    AssistantInputConflict, AssistantInputTurnEnded, answer_progress, is_progress_question, routed_input_locations,
    message_options, validate_content_parts,
)
from app.assistant.turn_attachments import PDF_KIND, VIDEO_KIND, attachment_items, reference_items, without_attachments
from app.assistant.turn_pdf import MAX_PDF_BASE64, TurnPdfError, TurnPdfStore, TurnPdfUpload
from app.assistant.turn_video import (
    MAX_VIDEO_BASE64, AssistantTurnVideoReference, TurnVideoError, TurnVideoStore, TurnVideoUpload,
)
from app.conversation_repository import (
    ConversationDraftVersionConflict, ConversationReferenceVersionConflict,
    ConversationTurnRequestConflict,
)
from app.schemas import (
    AssistantConversationCreateRequest,
    AssistantConversationCurrentRequest,
    AssistantConversationDraftRestoreRequest,
    AssistantConversationDraftRestoreResponse,
    AssistantConversationInputRequest,
    AssistantConversationListResponse,
    AssistantConversationReferenceRequest,
    AssistantConversationReferenceResponse,
    AssistantConversationRequestResponse,
    AssistantConversationResponse,
    AssistantConversationUpdateRequest,
    CreationPlanPreviewRequest,
    CreationPlanPreviewResponse,
    CreationTaskAssistantTurnRequest,
)
from app.assistant.trace import project_turn_trace, project_usage_ledger, safe_runtime_trace_events
from app.assistant.projection import public_history_turn
from app.knowledge_files import KnowledgeFileError


class ConversationHTTPAdapter:
    def __init__(self, *,
                 conversations_for,
                 workspace_for,
                 member_for,
                 validate_scope,
                 owned_conversation,
                 clean_text,
                 clean_text_factory=None,
                 validate_reference,
                 recover_request,
                 require_actor,
                 segment_for,
                 restore_for,
                 input_context,
                 preflight,
                 render_plan,
                 turn_video_probe=None, video_runtime_for=None,
                 read_task_progress=None, dispatch_follow_up=None,
                 ):
        self._conversations_for = conversations_for
        self._workspace_for = workspace_for
        self._member_for = member_for
        self._validate_scope = validate_scope
        self._owned_conversation = owned_conversation
        self._clean_text = clean_text
        self._clean_text_factory = clean_text_factory
        self._validate_reference = validate_reference
        self._recover_request = recover_request
        self._require_actor = require_actor
        self._segment_for = segment_for
        self._restore_for = restore_for
        self._input_context = input_context
        self._preflight = preflight
        self._render_plan = render_plan
        self._turn_video_probe = turn_video_probe
        self._video_runtime_for = video_runtime_for
        self._read_task_progress = read_task_progress
        self._dispatch_follow_up = dispatch_follow_up

    def history(self, row: dict, request: Request) -> dict:
        turns = self._conversations_for().list_turns(row['id'])
        routed_inputs = routed_input_locations(self._conversations_for(), row['id'], row['workspace_id'], row['member_id'])
        for index, turn in enumerate(turns):
            result = turn.get('result')
            if locator := routed_inputs.get(turn['id']):
                result = {**(result or {}), 'conversation_input': locator}
                turn = turns[index] = {**turn, 'result': result}
            if turn_billing_failure(turn):
                result = {**result, 'message': str(_fail(FAILURE_BILLING_REQUIRED))}
                turn = turns[index] = {**turn, 'result': result}
            if isinstance(result, dict) and 'trace_events' in result:
                turn = {**turn, 'result': {**result, 'trace_events': safe_runtime_trace_events(result['trace_events'])}}
                turns[index] = turn
            if (turn.get('result') or {}).get('kind') == 'task_turn':
                context = self._conversations_for().consumed_turn_request_context(turn['id'], row['id'], row['workspace_id'], row['member_id'])
                if context.get('kind') == 'task' and context.get('task_id') and (row['scope_kind'] != 'task' or context['task_id'] == row['scope_id']):
                    from app.assistant.inputs import latest_consumed_input
                    from app.assistant.result_projection import refresh_original_receipts
                    consumed = latest_consumed_input(turn['events'])
                    input_id = consumed['input_id'] if consumed else context.get('source_input_id')
                    task_id, ws = (context['task_id'], row['workspace_id'])

                    def read_actor():
                        try:
                            return self._require_actor(request, ws)
                        except HTTPException as exc:
                            raise PermissionError('当前原请求读取身份不可核实') from exc
                    turns[index] = refresh_original_receipts(turn, task_id=task_id, input_id=input_id, read_segment=lambda request_id: self._segment_for().read_request(ws, task_id, request_id, read_actor()), read_restore=lambda request_id: self._restore_for().read_request(ws, task_id, request_id, read_actor()))
            if turn['status'] != 'completed' or (turn.get('result') or {}).get('kind') != 'conversation':
                continue
            from app.assistant.inputs import latest_consumed_input
            interrupted_input = latest_consumed_input(turn['events'])
            if interrupted_input and interrupted_input['status'] == 'interrupted':
                continue
            saved = self._recover_request(request, turn)
            if saved is not None:
                turn['result'] = {**turn['result'], 'kind': 'creation_request', 'creation_request_id': saved['id']}
        redact = (self._clean_text_factory(row['workspace_id'])
            if self._clean_text_factory is not None else
            lambda value: self._clean_text(value, row['workspace_id']))
        turns = [public_history_turn(turn, redact) for turn in turns]
        if turns:
            from app.assistant.skill_references import project_skill_usage, skill_references

            sources = self._conversations_for().turn_attachment_sources(row['id'], row['workspace_id'], row['member_id'])
            references = self._conversations_for().turn_request_references(row['id'], row['workspace_id'], row['member_id'])
            skills = {turn_id: [(None, ref) for ref in refs if ref['kind'] == 'skill'] for turn_id, refs in references.items()}
            for turn in turns:
                for item in turn['events']:
                    if item.get('type') != 'assistant_input':
                        continue
                    context = item.get('request_context')
                    if context is None:
                        continue
                    catalog = [ref for ref in reference_items(context.get('selected_reference')) if ref['kind'] == 'catalog_resource']
                    if catalog:
                        item['catalog_references'] = [{**ref, 'label': redact(ref['label'])} for ref in catalog]
                    if item['status'] not in {'consumed', 'completed', 'interrupted'}:
                        continue
                    refs = skill_references(context)
                    if refs:
                        skills.setdefault(item.get('delivery_turn_id') or turn['id'], []).extend(
                            (item['input_id'], ref) for ref in refs)
            for turn in turns:
                for kind, source in sources.get(turn['id'], {}).items():
                    turn[kind] = {**source, 'label': redact(source['label'])}
                if turn.get("content_parts") is not None:
                    turn["selected_references"] = [{**ref, "label": redact(ref["label"])}
                                                   for ref in references.get(turn["id"], [])]
                catalog = [ref for ref in references.get(turn['id'], []) if ref['kind'] == 'catalog_resource']
                if catalog:
                    turn['catalog_references'] = [{**ref, 'label': redact(ref['label'])} for ref in catalog]
                if refs := skills.get(turn['id']):
                    turn['skill_usage'] = project_skill_usage(turn, refs, redact)
        return {**row, 'turns': turns}

    def current(self, request: Request, payload: AssistantConversationCurrentRequest):
        workspace_id = self._workspace_for(request)
        member_id = self._member_for(request, workspace_id)
        self._validate_scope(request, payload.scope_kind, payload.scope_id)
        row = self._conversations_for().current_or_create(workspace_id, member_id, payload.scope_kind, payload.scope_id)
        return AssistantConversationResponse.model_validate(self.history(row, request))

    def create(self, request: Request, payload: AssistantConversationCreateRequest):
        workspace_id = self._workspace_for(request)
        member_id = self._member_for(request, workspace_id)
        if self._clean_text(payload.title, workspace_id) != payload.title:
            raise HTTPException(status_code=422, detail='会话名称不能包含密钥或口令。')
        self._validate_scope(request, payload.scope_kind, payload.scope_id)
        row = self._conversations_for().create(workspace_id, member_id, payload.scope_kind, payload.scope_id, payload.title)
        return AssistantConversationResponse.model_validate(self.history(row, request))

    def list_conversations(self, request: Request, scope_kind: str, scope_id: str):
        workspace_id = self._workspace_for(request)
        member_id = self._member_for(request, workspace_id)
        self._validate_scope(request, scope_kind, scope_id)
        rows = self._conversations_for().list_for_scope(workspace_id, member_id, scope_kind, scope_id)
        if scope_kind == 'material' and scope_id == 'library':
            visible_rows = []
            for row in rows:
                try:
                    self._validate_scope(request, row['scope_kind'], row['scope_id'])
                except HTTPException as exc:
                    if exc.status_code not in {404, 422}:
                        raise
                    continue
                visible_rows.append(row)
            rows = visible_rows
        return AssistantConversationListResponse.model_validate({'items': [self.history(row, request) for row in rows]})

    def usage(self, request, start, end, group_by, selected, offset, limit, failure_reason=None):
        if end < start or (end - start).days >= 93 or end == date.max:
            raise HTTPException(422, '请选择最多 93 天的有效日期范围。')
        workspace = self._workspace_for(request)
        turns = self._conversations_for().usage_turns(workspace, self._member_for(request, workspace),
            start.isoformat(), (end + timedelta(days=1)).isoformat(), include_without_usage=failure_reason is not None)

        return report_usage(turns, self._usage_visibility(request), group_by, selected, offset, limit, failure_reason)

    def _usage_visibility(self, request):
        def visible(kind, identity):
            try:
                self._validate_scope(request, kind, identity)
            except HTTPException as exc:
                if exc.status_code in {403, 404, 422}:
                    return False
                raise
            return True
        return visible

    def conversation_usage(self, conversation_id: str, request: Request):
        workspace, member, row = self._owned_conversation(request, conversation_id)
        self._validate_scope(request, row['scope_kind'], row['scope_id'])
        turns = self._conversations_for().usage_turns(workspace, member, conversation_id=conversation_id)
        return report_usage(turns, self._usage_visibility(request), 'conversation', None, 0, 0, cost_only=True)

    def get_conversation(self, conversation_id: str, request: Request):
        _workspace_id, _member_id, row = self._owned_conversation(request, conversation_id)
        return AssistantConversationResponse.model_validate(self.history(row, request))

    def get_request(self, conversation_id: str, client_request_id: UUID, request: Request):
        workspace_id, member_id, _row = self._owned_conversation(request, conversation_id)
        receipt = self._conversations_for().get_request_receipt(str(client_request_id), conversation_id, workspace_id, member_id)
        if receipt is None:
            raise HTTPException(status_code=404, detail='当前对话中没有这次请求的保存回执。')
        return AssistantConversationRequestResponse.model_validate(receipt)

    def trace(self, turn_id: str, request: Request, *, before: int | None = None, limit: int = 200):
        """Return a redacted, read-only execution trace for an owned turn.

        The persisted conversation event stream is the source of truth for
        diagnostics.  Keep the projection deliberately small: callers need
        correlation, tool outcomes and known provider usage, never prompts,
        raw tool arguments, file paths or credentials.
        """
        turn = self._conversations_for().get_turn(turn_id)
        if turn is None:
            raise HTTPException(status_code=404, detail='对话轮次不存在。')
        self._owned_conversation(request, turn['conversation_id'])
        turns = self._conversations_for().list_turns(turn['conversation_id'])
        turn = {**turn, 'usage_ledger': project_usage_ledger(turns)}
        return project_turn_trace(turn, before=before, limit=limit)

    def resume(self, conversation_id: str, request: Request):
        workspace_id, member_id, row = self._owned_conversation(request, conversation_id)
        selected = self._conversations_for().select_current(conversation_id, workspace_id, member_id)
        assert selected is not None
        return AssistantConversationResponse.model_validate(self.history(selected, request))

    def plan_preview(self, conversation_id: str, turn_id: UUID, request: Request, payload: CreationPlanPreviewRequest):
        workspace_id, _member_id, conversation = self._owned_conversation(request, conversation_id)
        turn = self._conversations_for().get_turn(str(turn_id))
        if turn is None or turn['conversation_id'] != conversation_id or turn['status'] != 'completed' or (not isinstance(turn['result'], dict)) or (turn['result'].get('kind') != 'plan_preview'):
            raise HTTPException(status_code=409, detail='所选对话轮次没有可更新的制作方案预览。')
        plan = self._preflight(request, workspace_id, payload)
        response = self._render_plan(plan)
        if not self._conversations_for().update_completed_plan_preview(str(turn_id), response.model_dump(mode='json')):
            raise HTTPException(status_code=409, detail='方案轮次已变化，请重新读取这段对话后再调整。')
        return response

    def reference_response(self, request: Request, row: dict) -> dict:
        reference = row['selected_reference']
        reason = None
        try:
            self._validate_reference(request, without_attachments(reference))
            for attachment in attachment_items(reference):
                owner = (row['workspace_id'], row['member_id'], row['id'])
                database = self._conversations_for().database_path
                if attachment['kind'] == PDF_KIND:
                    TurnPdfStore(database).read(*owner, attachment)
                else:
                    TurnVideoStore(database).read(*owner, AssistantTurnVideoReference.model_validate(attachment))
        except (TurnPdfError, TurnVideoError) as exc:
            reason = str(exc)
        except HTTPException as exc:
            if exc.status_code not in (404, 409):
                raise
            reason = str(exc.detail)
        return {'selected_reference': reference, 'reference_version': row['reference_version'], 'status': 'unavailable' if reason else 'ready', 'reason': reason}

    def get_reference(self, conversation_id: str, request: Request):
        _workspace_id, _member_id, row = self._owned_conversation(request, conversation_id)
        return self.reference_response(request, row)

    def save_reference(self, conversation_id: str, request: Request, payload: AssistantConversationReferenceRequest):
        workspace_id, member_id, _row = self._owned_conversation(request, conversation_id)
        reference = payload.selected_reference.model_dump(mode='json', exclude_none=True) if payload.selected_reference else None
        if attachments := attachment_items(reference):
            others = self._validate_reference(request, without_attachments(reference))
            reference = {'kind': 'selection', 'items': [*reference_items(others), *attachments]}
        else:
            reference = self._validate_reference(request, reference)
        try:
            saved = self._conversations_for().save_reference(conversation_id, workspace_id, member_id, reference, payload.expected_reference_version)
        except ConversationReferenceVersionConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return self.reference_response(request, saved)

    def attach_pdf(self, conversation_id: str, request: Request, payload: TurnPdfUpload):
        workspace_id, member_id, row = self._owned_conversation(request, conversation_id)
        repository = self._conversations_for()
        if row['scope_kind'] != 'home':
            raise HTTPException(409, '本地 PDF 只能添加到新创作对话的第一轮。')
        if row['reference_version'] != payload.expected_reference_version:
            raise HTTPException(409, '引用已变化，请重新读取后再添加附件。')
        store = TurnPdfStore(repository.database_path)
        try:
            attachment, data, text = store.prepare(payload)
            if self._clean_text(text, workspace_id) != text or self._clean_text(payload.filename, workspace_id) != payload.filename:
                raise HTTPException(422, 'PDF 名称或正文包含密钥或口令，请处理后重新选择。')
            saved = repository.save_reference(conversation_id, workspace_id, member_id, None,
                payload.expected_reference_version, new_turn_attachment=(attachment, data))
        except KnowledgeFileError as exc:
            raise HTTPException(422, self._clean_text(str(exc), workspace_id)) from exc
        except TurnPdfError as exc:
            raise HTTPException(exc.status_code, str(exc)) from exc
        except ConversationReferenceVersionConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        if saved is None:
            raise HTTPException(404, '对话不存在或当前成员无权访问。')
        return self.reference_response(request, saved)

    def _bound_attachment(self, conversation_id: str, attachment_id: str, turn_id: UUID | None, kind: str, request: Request):
        workspace_id, member_id, row = self._owned_conversation(request, conversation_id)
        repository = self._conversations_for()
        if turn_id:
            attachment = repository.turn_attachment_sources(conversation_id, workspace_id, member_id).get(str(turn_id), {}).get(kind)
        else:
            attachment = next((item for item in attachment_items(row['selected_reference']) if item['kind'] == kind), None)
        if not attachment or attachment["attachment_id"] != attachment_id:
            raise HTTPException(404, '当前草稿或轮次没有这份附件。')
        return workspace_id, member_id, attachment

    def preview_pdf(self, conversation_id: str, attachment_id: str, turn_id: UUID | None, request: Request):
        workspace_id, member_id, attachment = self._bound_attachment(conversation_id, attachment_id, turn_id, PDF_KIND, request)
        try:
            pages = TurnPdfStore(self._conversations_for().database_path).pages(workspace_id, member_id, conversation_id, attachment)
        except TurnPdfError as exc:
            raise HTTPException(exc.status_code, str(exc)) from exc
        return JSONResponse({'pages': [
            {**page, 'text': self._clean_text(page['text'], workspace_id)} for page in pages
        ]}, headers={'Cache-Control': 'no-store'})

    def video_availability(self, conversation_id: str, request: Request):
        workspace_id, member_id, row = self._owned_conversation(request, conversation_id)
        probe = self._turn_video_probe
        if row['scope_kind'] != 'home' or self._conversations_for().has_turns(conversation_id):
            reason = '本地视频只能添加到新创作对话的第一轮。'
        else:
            reason = probe.availability() if probe else '本机的会话视频核验尚未接通。'
        pending = None
        if reason is None:
            actor = self._require_actor(request, workspace_id)
            pending = probe.status((workspace_id, member_id, conversation_id), actor)
        return JSONResponse({'available': reason is None, 'reason': reason, 'probe': pending},
                            headers={'Cache-Control': 'no-store'})

    def require_video_upload(self, conversation_id: str, request: Request):
        workspace_id, member_id, _row = self._owned_conversation(request, conversation_id)
        if self._turn_video_probe is None or self._video_runtime_for is None:
            raise HTTPException(503, '本机的会话视频核验尚未接通。')
        return (workspace_id, member_id, conversation_id), self._require_actor(request, workspace_id)

    def submit_video(self, conversation_id: str, request: Request, payload: TurnVideoUpload):
        owner, actor = self.require_video_upload(conversation_id, request)
        if self._clean_text(payload.filename, owner[0]) != payload.filename:
            raise HTTPException(422, '视频名称不能包含密钥或口令。')
        try:
            result = self._turn_video_probe.start(owner, payload, actor, self._video_runtime_for)
        except TurnVideoError as exc:
            raise HTTPException(exc.status_code, str(exc)) from None
        return JSONResponse(result, status_code=202, headers={'Cache-Control': 'no-store'})

    def video_probe_status(self, conversation_id: str, probe_id: UUID, request: Request):
        owner, actor = self.require_video_upload(conversation_id, request)
        try:
            status = self._turn_video_probe.status(owner, actor, str(probe_id))
        except TurnVideoError as exc:
            raise HTTPException(exc.status_code, str(exc)) from None
        return JSONResponse(status, headers={'Cache-Control': 'no-store'})

    def attach_probed_video(self, conversation_id: str, probe_id: UUID, request: Request):
        owner, actor = self.require_video_upload(conversation_id, request)
        try:
            saved = self._turn_video_probe.attach(owner, actor, str(probe_id))
        except TurnVideoError as exc:
            raise HTTPException(exc.status_code, str(exc)) from None
        return self.reference_response(request, saved)

    def preview_video(self, conversation_id: str, attachment_id: str, turn_id: UUID | None, request: Request):
        workspace_id, member_id, attachment = self._bound_attachment(conversation_id, attachment_id, turn_id, VIDEO_KIND, request)
        try:
            reference = AssistantTurnVideoReference.model_validate(attachment)
            data = TurnVideoStore(self._conversations_for().database_path).read(workspace_id, member_id, conversation_id, reference)
        except TurnVideoError as exc:
            raise HTTPException(exc.status_code, str(exc)) from exc
        return Response(data, media_type='video/mp4', headers={
            'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
        })

    def update(self, conversation_id: str, request: Request, payload: AssistantConversationUpdateRequest):
        workspace_id, member_id, _row = self._owned_conversation(request, conversation_id)
        if payload.title is not None and self._clean_text(payload.title, workspace_id) != payload.title:
            raise HTTPException(status_code=422, detail='会话名称不能包含密钥或口令。')
        if payload.draft_text is not None and self._clean_text(payload.draft_text, workspace_id) != payload.draft_text:
            raise HTTPException(status_code=422, detail='对话草稿不能包含密钥或口令。')
        if payload.draft_text is not None:
            try:
                updated = self._conversations_for().save_draft(
                    conversation_id, workspace_id, member_id, payload.draft_text, payload.expected_draft_version,
                    draft_write_id=str(payload.draft_write_id) if payload.draft_write_id else None,
                    after_draft_write_id=str(payload.after_draft_write_id) if payload.after_draft_write_id else None,
                )
            except ConversationDraftVersionConflict as exc:
                raise HTTPException(status_code=409, detail={'error': 'assistant_draft_conflict', 'message': '草稿已在其他位置更新；当前较新的草稿已保留，请重新读取后继续。', 'current_draft_version': exc.current['draft_version']}) from exc
        else:
            updated = self._conversations_for().get(conversation_id, workspace_id, member_id)
        if updated is not None and payload.title is not None:
            updated = self._conversations_for().update_title(conversation_id, workspace_id, member_id, payload.title)
        assert updated is not None
        return AssistantConversationResponse.model_validate(self.history(updated, request))

    def restore_draft(self, conversation_id: str, request: Request, payload: AssistantConversationDraftRestoreRequest):
        workspace_id, member_id, _row = self._owned_conversation(request, conversation_id)
        if self._clean_text(payload.user_message, workspace_id) != payload.user_message:
            raise HTTPException(status_code=422, detail='未发送草稿不能包含密钥或口令。')
        try:
            conversation, status = self._conversations_for().restore_unpersisted_turn_draft(conversation_id, workspace_id, member_id, str(payload.client_request_id), payload.user_message, payload.expected_draft_version)
        except ConversationDraftVersionConflict as exc:
            raise HTTPException(status_code=409, detail={'error': 'assistant_draft_conflict', 'message': '草稿版本已经变化；较新的草稿已保留，未恢复旧句子。', 'current_draft_version': exc.current['draft_version']}) from exc
        except ConversationTurnRequestConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if conversation is None:
            raise HTTPException(status_code=404, detail='对话不存在或当前成员无权访问。')
        return AssistantConversationDraftRestoreResponse.model_validate({'status': status, 'conversation': self.history(conversation, request)})

    def list_inputs(self, conversation_id: str, request: Request):
        workspace_id, member_id, _row = self._owned_conversation(request, conversation_id)
        return {'items': self._conversations_for().list_inputs(conversation_id, workspace_id, member_id)}

    def enqueue_input(self, conversation_id: str, request: Request, payload: AssistantConversationInputRequest):
        workspace_id, member_id, conversation = self._owned_conversation(request, conversation_id)
        if self._clean_text(payload.message, workspace_id) != payload.message:
            raise HTTPException(status_code=422, detail='请勿在对话中粘贴密钥或口令。')
        conversations = self._conversations_for()
        target_id, input_id = str(payload.target_turn_id), str(payload.client_request_id)
        context = conversations.consumed_turn_request_context(target_id, conversation_id, workspace_id, member_id)
        if not context:
            raise HTTPException(status_code=404, detail='目标轮次不存在或当前不可访问。')
        if context.get('kind') == 'context_compaction':
            raise HTTPException(status_code=409, detail='正在整理对话。草稿已保留，可以稍后发送。')
        options = message_options(payload.execution_mode, payload.model_dump()["content_parts"])
        if options and context.get("kind") not in {"task", "task_progress"}:
            raise HTTPException(422, "请在作品对话中使用这项操作。")
        binding = dict(**options, input_id=input_id, target_turn_id=target_id, message=payload.message, mode=payload.mode,
                       expected_draft_version=payload.expected_draft_version,
                       expected_reference_version=payload.expected_reference_version)
        previous = next((item for item in conversations.list_inputs(conversation_id, workspace_id, member_id)
                         if item['input_id'] == input_id), None)
        if previous is not None:
            if (any(previous.get(key) != value for key, value in binding.items())
                    or any(previous.get(key) != options.get(key) for key in ("content_parts", "execution_mode"))):
                raise HTTPException(409, '这条消息的发送记录已用于其他内容。草稿已保留。')
            return {'input': previous, 'draft_version': payload.expected_draft_version + 1}
        if conversation['reference_version'] != payload.expected_reference_version:
            raise HTTPException(status_code=409, detail='选中引用已变化，请重新读取后发送。')
        try:
            validate_content_parts(options.get("content_parts"), conversation["selected_reference"],
                                   lambda text: self._clean_text(text, workspace_id))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        # Each newly consumed input owns its mode and inline ordering.
        for key in ("content_parts", "execution_mode", "conversation_input"):
            context.pop(key, None)
        context.update(options)
        task_id = conversation['scope_id'] if conversation['scope_kind'] == 'task' else None
        if task_id and context.get('task_id') == task_id and is_progress_question(payload.message):
            self._validate_scope(request, 'task', task_id)
            try:
                answer_progress(conversations, self._read_task_progress, request, conversation=conversation,
                    task_id=task_id, request_id=input_id, message=payload.message, stage=context.get('stage', 'montage'),
                    draft_version=payload.expected_draft_version, reference_version=payload.expected_reference_version,
                    reference=conversation['selected_reference'], input_binding=binding, options=options)
            except AssistantInputConflict as exc:
                raise HTTPException(409, str(exc)) from exc
            except KeyError as exc:
                raise HTTPException(404, '暂时无法打开这段对话。草稿已保留。') from exc
            return self._input_response(conversations, conversation, input_id, payload.expected_draft_version)
        if attachment_items(conversation['selected_reference']) or conversations.turn_attachment_sources(
            conversation_id, workspace_id, member_id
        ).get(target_id):
            raise HTTPException(409, '请将补充要求和需要的资料一起发送。草稿已保留。')
        if context.get('kind') == 'task_progress' and task_id:
            context = {**context, 'kind': 'task'}
        reference = self._validate_reference(request, conversation['selected_reference'])
        context = self._input_context(request, context, reference, conversation_id=conversation_id,
                                      target_turn_id=target_id)
        context['expected_reference_version'] = payload.expected_reference_version
        try:
            item, _created = conversations.enqueue_input(conversation_id, workspace_id, member_id,
                target_turn_id=target_id, client_request_id=input_id, message=payload.message, mode=payload.mode,
                expected_draft_version=payload.expected_draft_version,
                expected_reference_version=payload.expected_reference_version, request_context=context)
        except AssistantInputTurnEnded as exc:
            if self._dispatch_follow_up is None or not task_id or context.get('task_id') != task_id:
                raise HTTPException(409, str(exc)) from exc
            if len(payload.message) > 1000:
                raise HTTPException(422, '请把补充要求缩短到 1000 字以内。草稿已保留。') from exc
            follow_up = CreationTaskAssistantTurnRequest(
                **options,
                conversation_id=conversation_id, client_request_id=payload.client_request_id,
                message=payload.message, expected_draft_version=payload.expected_draft_version,
                expected_reference_version=payload.expected_reference_version,
                context_stage=context['stage'], selected_object_refs=context['selected_object_refs'],
                expected_timeline_version_id=context['expected_timeline_version_id'],
                expected_timeline_sequence=context['expected_timeline_sequence'],
                selected_profile_reference=context.get('profile_reference'),
                selected_knowledge_reference=context.get('knowledge_reference'),
                llm_connection=context.get('llm_connection'), local_only=context.get('local_only', False),
                protect_manual_timeline_draft=context.get('protect_manual_timeline_draft', False),
            )
            self._dispatch_follow_up(task_id, request, follow_up, binding)
            return self._input_response(conversations, conversation, input_id, payload.expected_draft_version)
        except AssistantInputConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail='目标会话或轮次不存在。') from exc
        return {'input': item, 'draft_version': payload.expected_draft_version + 1}

    @staticmethod
    def _input_response(conversations, conversation, input_id, expected_draft_version):
        items = conversations.list_inputs(conversation['id'], conversation['workspace_id'], conversation['member_id'])
        item = next((item for item in items if item['input_id'] == input_id), None)
        if item is None:
            raise RuntimeError('Persisted assistant input receipt unavailable')
        return {'input': item, 'draft_version': expected_draft_version + 1}

    def promote_input(self, conversation_id: str, input_id: str, request: Request):
        workspace_id, member_id, conversation = self._owned_conversation(request, conversation_id)
        self._validate_scope(request, conversation['scope_kind'], conversation['scope_id'])
        try:
            return self._conversations_for().promote_input(conversation_id, workspace_id, member_id, input_id)
        except AssistantInputConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(404, '这条消息已无法打开。') from exc

    def withdraw_input(self, conversation_id: str, input_id: str, request: Request):
        workspace_id, member_id, _row = self._owned_conversation(request, conversation_id)
        try:
            return self._conversations_for().transition_input(conversation_id, workspace_id, member_id, input_id, 'withdrawn')
        except AssistantInputConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail='追加输入不存在。') from exc

def build_conversation_router(adapter_for):
    router = APIRouter()

    @router.post('/api/assistant/conversations/current', response_model=AssistantConversationResponse)
    def current_assistant_conversation(request: Request, payload: AssistantConversationCurrentRequest):
        return adapter_for().current(request, payload)

    @router.post('/api/assistant/conversations', response_model=AssistantConversationResponse)
    def create_assistant_conversation(request: Request, payload: AssistantConversationCreateRequest):
        return adapter_for().create(request, payload)

    @router.get('/api/assistant/conversations', response_model=AssistantConversationListResponse)
    def list_assistant_conversations(request: Request, scope_kind: str, scope_id: str):
        return adapter_for().list_conversations(request, scope_kind, scope_id)

    @router.get('/api/assistant/usage')
    def get_assistant_usage(request: Request, start: date, end: date,
            group_by: Literal['day', 'provider', 'model', 'connection', 'conversation', 'task'] = 'day',
            selected: str | None = None, offset: int = Query(0, ge=0), limit: int = Query(25, ge=1, le=100),
            failure_reason: DiagnosticReason | None = None):
        return adapter_for().usage(request, start, end, group_by, selected, offset, limit, failure_reason)

    @router.get('/api/assistant/conversations/{conversation_id}/usage')
    def get_conversation_usage(conversation_id: str, request: Request):
        return adapter_for().conversation_usage(conversation_id, request)

    @router.get('/api/assistant/conversations/{conversation_id}', response_model=AssistantConversationResponse)
    def get_assistant_conversation(conversation_id: str, request: Request):
        return adapter_for().get_conversation(conversation_id, request)

    @router.get('/api/assistant/conversations/{conversation_id}/requests/{client_request_id}', response_model=AssistantConversationRequestResponse)
    def get_assistant_conversation_request(conversation_id: str, client_request_id: UUID, request: Request):
        return adapter_for().get_request(conversation_id, client_request_id, request)

    @router.get('/api/assistant/turns/{turn_id}/trace')
    def get_assistant_turn_trace(turn_id: str, request: Request, before: int | None = Query(default=None, ge=0), limit: int = Query(default=200, ge=1, le=200)):
        return adapter_for().trace(turn_id, request, before=before, limit=limit)

    @router.post('/api/assistant/conversations/{conversation_id}/resume', response_model=AssistantConversationResponse)
    def resume_assistant_conversation(conversation_id: str, request: Request):
        return adapter_for().resume(conversation_id, request)

    @router.post('/api/assistant/conversations/{conversation_id}/turns/{turn_id}/plan-preview', response_model=CreationPlanPreviewResponse)
    def update_assistant_plan_preview(conversation_id: str, turn_id: UUID, request: Request, payload: CreationPlanPreviewRequest):
        return adapter_for().plan_preview(conversation_id, turn_id, request, payload)

    @router.get('/api/assistant/conversations/{conversation_id}/reference', response_model=AssistantConversationReferenceResponse)
    def get_assistant_conversation_reference(conversation_id: str, request: Request):
        return adapter_for().get_reference(conversation_id, request)

    @router.patch('/api/assistant/conversations/{conversation_id}/reference', response_model=AssistantConversationReferenceResponse)
    def save_assistant_conversation_reference(conversation_id: str, request: Request, payload: AssistantConversationReferenceRequest):
        return adapter_for().save_reference(conversation_id, request, payload)

    @router.post('/api/assistant/conversations/{conversation_id}/turn-pdf', response_model=AssistantConversationReferenceResponse)
    async def attach_turn_pdf(conversation_id: str, request: Request):
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_PDF_BASE64 + 4096:
                raise HTTPException(413, '本轮 PDF 不能超过 2 MiB。')
            body.extend(chunk)
        try:
            payload = TurnPdfUpload.model_validate_json(body)
        except ValidationError:
            raise HTTPException(422, '请选择不超过 2 MiB 的 PDF 并重新添加。') from None
        return await run_in_threadpool(adapter_for().attach_pdf, conversation_id, request, payload)

    @router.get('/api/assistant/conversations/{conversation_id}/turn-pdf/{attachment_id}')
    def preview_turn_pdf(conversation_id: str, attachment_id: str, request: Request, turn_id: UUID | None = None):
        return adapter_for().preview_pdf(conversation_id, attachment_id, turn_id, request)

    @router.get('/api/assistant/conversations/{conversation_id}/turn-video')
    def turn_video_availability(conversation_id: str, request: Request):
        return adapter_for().video_availability(conversation_id, request)

    @router.post('/api/assistant/conversations/{conversation_id}/turn-video', status_code=202)
    async def attach_turn_video(conversation_id: str, request: Request):
        adapter = adapter_for()
        await run_in_threadpool(adapter.require_video_upload, conversation_id, request)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_VIDEO_BASE64 + 4096:
                raise HTTPException(413, '本轮视频原片不能超过 4 MiB。')
            body.extend(chunk)
        try:
            payload = TurnVideoUpload.model_validate_json(body)
        except ValidationError:
            raise HTTPException(422, '请选择不超过 4 MiB 的 MP4 和有效片段范围。') from None
        return await run_in_threadpool(adapter.submit_video, conversation_id, request, payload)

    @router.get('/api/assistant/conversations/{conversation_id}/turn-video/probes/{probe_id}')
    def turn_video_probe_status(conversation_id: str, probe_id: UUID, request: Request):
        return adapter_for().video_probe_status(conversation_id, probe_id, request)

    @router.post('/api/assistant/conversations/{conversation_id}/turn-video/probes/{probe_id}/attach',
                 response_model=AssistantConversationReferenceResponse)
    def attach_probed_video(conversation_id: str, probe_id: UUID, request: Request):
        return adapter_for().attach_probed_video(conversation_id, probe_id, request)

    @router.get('/api/assistant/conversations/{conversation_id}/turn-video/{attachment_id}')
    def preview_turn_video(conversation_id: str, attachment_id: str, request: Request, turn_id: UUID | None = None):
        return adapter_for().preview_video(conversation_id, attachment_id, turn_id, request)

    @router.patch('/api/assistant/conversations/{conversation_id}', response_model=AssistantConversationResponse)
    def update_assistant_conversation(conversation_id: str, request: Request, payload: AssistantConversationUpdateRequest):
        return adapter_for().update(conversation_id, request, payload)

    @router.post('/api/assistant/conversations/{conversation_id}/restore-unpersisted-turn', response_model=AssistantConversationDraftRestoreResponse)
    def restore_unpersisted_assistant_turn_draft(conversation_id: str, request: Request, payload: AssistantConversationDraftRestoreRequest):
        return adapter_for().restore_draft(conversation_id, request, payload)

    @router.get('/api/assistant/conversations/{conversation_id}/inputs')
    def list_assistant_inputs(conversation_id: str, request: Request):
        return adapter_for().list_inputs(conversation_id, request)

    @router.post('/api/assistant/conversations/{conversation_id}/inputs')
    def enqueue_assistant_input(conversation_id: str, request: Request, payload: AssistantConversationInputRequest):
        return adapter_for().enqueue_input(conversation_id, request, payload)

    @router.post('/api/assistant/conversations/{conversation_id}/inputs/{input_id}/promote')
    def promote_assistant_input(conversation_id: str, input_id: str, request: Request):
        return adapter_for().promote_input(conversation_id, input_id, request)

    @router.post('/api/assistant/conversations/{conversation_id}/inputs/{input_id}/withdraw')
    def withdraw_assistant_input(conversation_id: str, input_id: str, request: Request):
        return adapter_for().withdraw_input(conversation_id, input_id, request)

    return router
