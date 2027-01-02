"""Task-assistant HTTP/SDK adapters for the complete named turn workflow.

Request, transport credentials, schema rendering and SDK callbacks stay here.
Only explicit owner/access ports are assembled by the application host.
"""
from __future__ import annotations

from contextlib import nullcontext
from json import JSONDecodeError
import logging
import re
from uuid import UUID

from pydantic import ValidationError

from app.assistant.failures import AssistantUnavailable
from app.llm_connections import LlmConnectionSelectionError, snapshot_workspace_default

from fastapi import APIRouter, HTTPException, Request
from fastapi.encoders import jsonable_encoder

from app.assistant import turn_admission_use_case as admission
from app.assistant import task_turn_use_case as task
from app.assistant.turn_control import AssistantProcessReleaseError
from app.assistant.material_reads import MATERIAL_READ_OPERATIONS
from app.assistant.task_business_adapter import TaskBusinessAdapter
from app.creation.native_task_operations import NativeOperationHandler
from app.assistant.input_delivery import AssistantInputDelivery
from app.assistant.inputs import AssistantInputConflict, answer_progress, is_progress_question, message_options, validate_content_parts
from app.assistant.model_context import inline_context
from app.assistant.projection import _safe_compaction_event
from app.assistant.result_projection import (
    resolve_quality_continuation, resolve_segment_revision, resolve_timeline_restore,
)
from app.assistant.script_window_receipts import resolve_script_window_request
from app.schemas import (
    AssistantConversationStopRequest, CreationTaskAssistantTurnRequest,
    CreationTaskAssistantTurnResponse, TaskMediaJobResponse,
    CreationTaskScriptResponse, CreationTaskTopicsResponse,
    CreationTaskEditPreviewResponse, AssistantScriptWindowRequestResponse, TaskLlmConnectionSelection,
)

logger = logging.getLogger(__name__)
_ORIGINAL_MODEL_UNAVAILABLE = "无法核实原对话使用的服务，请打开作品核对后再继续。"


def task_access_unavailable_detail():
    return {
        "error": "llm_device_access_unavailable", "submission_effect": "not_submitted",
        "message": "暂时无法核实访问权限，要求未发送。请稍后再试。",
    }


def _runtime_version(version, context):
    if context.get("execution_mode") == "preview_only":
        return {**version, "execution_mode": "preview_only"}
    return version


def _verified_input(verified, context):
    verified["frozen_context"].update(inline_context(context), execution_mode=context.get("execution_mode", "normal"))
    return verified


# Host operation names after transport.ts dispatch, not Pi tool names.
# New operations require review even when their names begin with "read_".
_PREVIEW_OPERATIONS = MATERIAL_READ_OPERATIONS | {
    "read_task_workspace", "read_creator_memory", "read_agent_run_trace", "read_task_command",
    "read_assistant_script_context", "read_selected_knowledge", "read_script_sections",
    "read_script_window_request", "search_creation_candidates", "read_creation_candidate",
    "read_narration_segments", "read_narration_segment_context", "read_narration_segment_sources",
    "read_narration_revision", "read_narration_voice_request", "build_compact_speech_document",
    "read_audio_resource_history", "read_audio_resource_request", "read_segment_visual_decision",
    "read_video_templates", "read_visual_template", "read_media_script_capabilities",
    "read_media_script_tool_capabilities", "read_task_media_job", "read_task_media_jobs",
    "read_task_edit_capabilities", "read_task_edit_request", "read_edit_control_context",
    "read_timeline_history", "read_timeline_restore_request", "preview_task_edit", "preview_edit_selection",
    "read_execution_capabilities", "read_creation_execution", "read_creation_execution_preview",
    "read_device_preparation", "read_task_quality_check", "read_task_quality_continuation",
    "read_task_observations", "read_task_observation_request",
    # The repository restricts this receipt to query, clarification or candidate.
    "record_input_understanding",
}


def task_operation_allowed(repository, binding, operation):
    # Re-read the active receipt, never trust mode or authority supplied by a tool.
    try:
        origin = repository.task_turn_source(binding["turn_id"], binding["workspace_id"],
                                             binding["member_id"], binding["task_id"])
    except (KeyError, ValueError):
        return False
    if (origin["conversation_id"] != binding["conversation_id"]
            or origin.get("input_id") != binding.get("input_id")):
        return False
    if origin["context"].get("execution_mode", "normal") == "normal":
        return True
    return operation in _PREVIEW_OPERATIONS


def _guard_operations(repository, handler):
    def checked(operation, arguments, **options):
        if not task_operation_allowed(repository, options["source_binding"], operation):
            return {"ok": False, "failure": {"status_code": 403, "submission_effect": "not_submitted",
                    "reason": "当前输入未授权这项操作，请检查预览模式和当前选择。"}}
        return handler(operation, arguments, **options)
    if hasattr(handler, "cancel"):
        checked.cancel = handler.cancel
    return checked


class TaskTurnHTTPAdapter:
    def __init__(self, *, conversations_for, window_case_for, workspace_for, read_task, read_task_record, read_caller, content_visible, read_member, conversation_owner, member_scope, clean_text, safe_text, validate_reference, profile_snapshot, knowledge_snapshot, access_task, read_subtitles, resolve_scope, read_timeline, timeline_for_task, clip_material, material_snapshot, settings_for, connection_access, continuation_access, selected_settings_for, read_goal_plan, goal_shutting_down, runtime_for, local_token, request_actor, require_actor, native_handler, run_task, exact_case_for, stopped, register_control, forget_control, stop_control, stream_for, applied_edit, storyboard, script_tool, related_media, edit_request, media_binding, completed_media, read_media, read_script, bound_execution, bind_observation, bind_execution, read_proposal, read_intent, render_edit_preview, read_event, list_events, goal_for, bind_goal_scope, wake, read_quality, read_window, read_segment, read_restore, generation_for, agent_run_finalize=None, read_task_progress=None):
        self._conversations_for = conversations_for
        self._window_case_for = window_case_for
        self._workspace_for = workspace_for
        self._read_task = read_task
        self._read_task_record = read_task_record
        self._read_caller = read_caller
        self._content_visible = content_visible
        self._read_member = read_member
        self._conversation_owner = conversation_owner
        self._member_scope = member_scope
        self._clean_text = clean_text
        self._safe_text = safe_text
        self._validate_reference = validate_reference
        self._profile_snapshot = profile_snapshot
        self._knowledge_snapshot = knowledge_snapshot
        self._access_task = access_task
        self._read_subtitles = read_subtitles
        self._resolve_scope = resolve_scope
        self._read_timeline = read_timeline
        self._timeline_for_task = timeline_for_task
        self._clip_material = clip_material
        self._material_snapshot = material_snapshot
        self._settings_for = settings_for
        self._connection_access = connection_access
        self._continuation_access = continuation_access
        self._selected_settings_for = selected_settings_for
        self._read_goal_plan = read_goal_plan
        self._goal_shutting_down = goal_shutting_down
        self._runtime_for = runtime_for
        self._local_token = local_token
        self._request_actor = request_actor
        self._require_actor = require_actor
        self._native_handler = native_handler
        self._exact_case_for = exact_case_for
        self._stopped = stopped
        self._run_task = run_task
        self._register_control = register_control
        self._forget_control = forget_control
        self._stop_control = stop_control
        self._stream_for = stream_for
        self._applied_edit = applied_edit
        self._storyboard = storyboard
        self._script_tool = script_tool
        self._related_media = related_media
        self._edit_request = edit_request
        self._media_binding = media_binding
        self._completed_media = completed_media
        self._read_media = read_media
        self._read_script = read_script
        self._bound_execution = bound_execution
        self._bind_observation = bind_observation
        self._bind_execution = bind_execution
        self._read_proposal = read_proposal
        self._read_intent = read_intent
        self._render_edit_preview = render_edit_preview
        self._read_event = read_event
        self._list_events = list_events
        self._goal_for = goal_for
        self._bind_goal_scope = bind_goal_scope
        self._wake = wake
        self._read_quality = read_quality
        self._read_window = read_window
        self._read_segment = read_segment
        self._read_restore = read_restore
        self._generation_for = generation_for
        self._agent_run_finalize = agent_run_finalize
        self._read_task_progress = read_task_progress

    def case(self):
        return task.TaskAssistantTurnUseCase(conversations_for=self._conversations_for,
                                             window_case_for=self._window_case_for, read_event=self._read_event,
                                             read_intent=self._read_intent, list_events=self._list_events,
                                             read_current_tracks=self._read_subtitles,
                                             read_edit_asset=lambda workspace, asset_id:
                                                 self._exact_case_for().repository.get_asset(workspace, asset_id),
                                             read_clip_source=lambda task, identity, clip:
                                                 self._exact_case_for().metadata.resolve_edit_clip_source(task, identity, clip, {}))

    def _admission(self):
        return admission.TurnAdmissionUseCase(conversations_for=self._conversations_for)

    @staticmethod
    def command(task_id, payload):
        values = payload.model_dump(mode="python")
        if payload.llm_connection is not None:
            # An omitted override must keep the original request identity across upgrades.
            values["llm_connection"] = payload.llm_connection.model_dump(exclude_none=True)
        if values["selected_profile_reference"] is not None:
            values["selected_profile_reference"] = task.ProfileReference(**values["selected_profile_reference"])
        if values["selected_knowledge_reference"] is not None:
            values["selected_knowledge_reference"] = task.KnowledgeReference(**values["selected_knowledge_reference"])
        return task.TaskTurnCommand(task_id=task_id, **values)

    def run_goal(self, claim, fresh):
        return self._drive(self.case().run_goal(claim, fresh), None, claimed_turn_id=claim["turn_id"])

    def finish_goal(self, business, claim, reply, preview):
        return self._drive(self.case().finish_goal(business, claim, reply, preview), None,
                           claimed_turn_id=claim["turn_id"])

    def execute(self, task_id, request, payload, on_event=None):
        if is_progress_question(payload.message) and not getattr(request.state, 'direct_turn_admission', None):
            return self._answer_progress(task_id, request, payload, on_event)
        return self._drive(self.case().turn(self.command(task_id, payload)), request, on_event=on_event)

    def dispatch_follow_up(self, task_id, request, payload, binding):
        request.state.conversation_input = binding
        try:
            return self.execute(task_id, request, payload)
        finally:
            del request.state.conversation_input

    def _answer_progress(self, task_id, request, payload, on_event):
        workspace_id, member_id, conversation = self._conversation_owner(request, str(payload.conversation_id))
        if conversation['scope_kind'] != 'task' or conversation['scope_id'] != task_id:
            raise HTTPException(404, '暂时无法打开这个作品。')
        work = self._read_task(workspace_id, task_id)
        if not self._content_visible(request, workspace_id, work.visibility, work.owner_user_id):
            raise HTTPException(404, '暂时无法打开这个作品。')
        message = payload.message.strip()
        if self._clean_text(message, workspace_id) != message:
            raise HTTPException(422, '请勿在对话中粘贴密钥或口令。')
        reference_version = payload.expected_reference_version
        if reference_version is None and conversation['selected_reference'] is None:
            reference_version = conversation['reference_version']
        try:
            turn_id, reply = answer_progress(self._conversations_for(), self._read_task_progress, request,
                conversation=conversation, task_id=task_id, request_id=str(payload.client_request_id),
                message=message, stage=payload.context_stage, draft_version=payload.expected_draft_version,
                reference_version=reference_version, reference=conversation['selected_reference'],
                options=message_options(payload.execution_mode, payload.model_dump()["content_parts"]))
        except AssistantInputConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(404, '暂时无法打开这段对话。草稿已保留。') from exc
        draft_version = payload.expected_draft_version + 1
        if on_event is not None:
            on_event({'type': 'turn_started', 'turn_id': turn_id, 'turn_state': 'completed',
                      'draft_version': draft_version})
        return CreationTaskAssistantTurnResponse(reply=reply, provider='local', model='作品进度',
            turn_id=turn_id, draft_version=draft_version)

    def finish(self, task_id, request, payload, turn_id, reply, preview, trusted_stage):
        return self._drive(self.case().finish(task_id, payload, turn_id, reply, preview, trusted_stage), request)

    def previous_request_context(self, request, conversation_id, client_request_id):
        workspace_id, member_id, _conversation = self._conversation_owner(request, conversation_id)
        return self._conversations_for().request_context(
            client_request_id, conversation_id, workspace_id, member_id)

    def begin(self, request, conversation_id, scope_kind, scope_id, message, client_request_id,
              expected_draft_version, request_context, on_event, *, expected_reference_version=None,
              authorize_replay=None):
        binding = getattr(request.state, 'conversation_input', None)
        if binding is not None:
            request_context = {**request_context, 'conversation_input': binding}
        return self._drive(self._admission().begin(conversation_id, scope_kind, scope_id, message,
            client_request_id, expected_draft_version, request_context,
            expected_reference_version=expected_reference_version, authorize_replay=authorize_replay,
            direct_admission=getattr(request.state, "direct_turn_admission", None)),
            request, on_event=on_event)

    def input_context(self, request, context, reference, *, conversation_id=None, target_turn_id=None):
        frozen = self._drive(self._admission().freeze_input(context, reference), request)
        if frozen.get('kind') == 'task' and target_turn_id is not None:
            workspace_id, _member_id = self._member_scope(request)
            selection, implicit = self._original_input_model(request, workspace_id, conversation_id, target_turn_id)
            self._request_model_settings(request, workspace_id, selection, implicit)
            if selection is not None:
                frozen['llm_connection'] = selection
        # The original receipt, not the renderer-visible queued input, owns the default snapshot.
        frozen.pop('implicit_llm_connection', None)
        return frozen

    def frozen_references(self, request, conversation_id, turn_id):
        workspace_id, member_id = self._member_scope(request)
        context = self._conversations_for().consumed_turn_request_context(
            turn_id, conversation_id, workspace_id, member_id)
        return (context.get("target_snapshot") or {}).get("selected_references", [])

    def input_delivery(self, request, conversation_id, turn_id):
        workspace_id, member_id, _conversation = self._conversation_owner(request, conversation_id)

        def verify(item):
            verified = self._drive(self._admission().verify_input(item,
                conversation_id=conversation_id, owner=(workspace_id, member_id), turn_id=turn_id), request)
            if item['request_context'].get('kind') == 'task':
                try:
                    selection, implicit = self._original_input_model(request, workspace_id, conversation_id, item['target_turn_id'])
                    self._request_model_settings(request, workspace_id, selection, implicit)
                except HTTPException as exc:
                    message = exc.detail.get('message') if isinstance(exc.detail, dict) else exc.detail
                    raise ValueError(message) from exc
                return _verified_input(verified, item["request_context"])
            return verified

        return AssistantInputDelivery(self._conversations_for(), conversation_id=conversation_id,
            workspace_id=workspace_id, member_id=member_id, turn_id=turn_id, verify=verify)

    def replay(self, turn_id, response_model, *, provider, model, draft_version):
        return self._drive(self._admission().replay(turn_id, provider=provider, model=model,
            draft_version=draft_version), None, response_model=response_model)

    def stop(self, conversation_id: str, request: Request, payload: AssistantConversationStopRequest):
        return self._drive(self._admission().stop(conversation_id, str(payload.turn_id)), request)

    def task_turn(self, task_id: str, request: Request,
                  payload: CreationTaskAssistantTurnRequest) -> CreationTaskAssistantTurnResponse:
        if payload.content_parts is not None:
            workspace_id, member_id, chat = self._conversation_owner(request, str(payload.conversation_id))
            prior = self._conversations_for().request_context(
                str(payload.client_request_id), str(payload.conversation_id), workspace_id, member_id)
            reference = (prior or chat).get("selected_reference") if payload.expected_reference_version is not None else None
            try:
                validate_content_parts(payload.model_dump()["content_parts"], reference,
                                       lambda text: self._clean_text(text, workspace_id))
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
        if "text/event-stream" in request.headers.get("accept", "").lower():
            workspace_id = self._workspace_for(request)
            return self._stream_for().response(
                lambda on_event: self.execute(task_id, request, payload, on_event), workspace_id=workspace_id)
        return self.execute(task_id, request, payload, None)

    def _drive(self, operation, request, *, on_event=None, response_model=CreationTaskAssistantTurnResponse,
               claimed_turn_id=None):
        replayed = False
        try:
            stage = next(operation)
            while True:
                try:
                    if isinstance(stage, task.ReplayTurn):
                        replayed = True
                    result = self._answer(stage, request, on_event, response_model)
                except HTTPException as exc:
                    stage = operation.throw(admission.TurnRejected(exc.status_code, exc.detail))
                except AssistantProcessReleaseError as exc:
                    raise HTTPException(
                        status_code=409,
                        detail="停止已登记，但原生执行的退出与资源释放尚未核实；请回读原请求。",
                    ) from exc
                except Exception as exc:
                    stage = operation.throw(exc)
                else:
                    stage = operation.send(result)
        except StopIteration as done:
            value = done.value
            # Background continuations commit their own turn without returning an HTTP response.
            turn_id = claimed_turn_id if claimed_turn_id is not None else getattr(value, "turn_id", None)
            if not replayed and self._agent_run_finalize is not None and isinstance(turn_id, (UUID, str)):
                turn_id = str(turn_id)
                logger.info("assistant_agent_run_finalize_call turn_id=%s", turn_id)
                try:
                    finalized = self._agent_run_finalize(turn_id)
                except Exception:
                    logger.exception("assistant_agent_run_finalize_failed turn_id=%s", turn_id)
                    raise
                logger.info(
                    "assistant_agent_run_finalize_result turn_id=%s run_id=%s state=%s",
                    turn_id,
                    getattr(finalized, "id", None),
                    getattr(finalized, "state", None),
                )
            return value
        except admission.TurnRejected as exc:
            raise HTTPException(exc.status_code, exc.detail) from exc

    def _read_inline_knowledge(self, request, settings, references):
        # A short note explicitly attached to this send can be read with the
        # rest of the task context. Longer or structured sources stay tool-read.
        if len(references) != 1:
            return None
        reference = references[0]
        if reference["kind"] != "knowledge" or reference.get("locator"):
            return None
        if not settings.llm_allows_anonymous_local or settings.effective_llm_api_key:
            return None
        try:
            facts = self._knowledge_snapshot(
                request, reference["knowledge_item_id"], reference["version"], include_content=True,
            )
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            return None
        if not facts["body"] or len(facts["body"]) > 1200 or facts["sections"] or facts["parameters"]:
            return None
        return {key: facts[key] for key in ("version", "title", "body")}

    def _original_task_model(self, repository, conversation, turn_id, *, task_id=None):
        def read_receipt(receipt_turn_id):
            try:
                context = repository.consumed_turn_request_context(
                    receipt_turn_id, conversation["id"], conversation["workspace_id"],
                    conversation["member_id"], original=True,
                )
            except JSONDecodeError as exc:
                raise AssistantUnavailable(_ORIGINAL_MODEL_UNAVAILABLE) from exc
            if not isinstance(context, dict) or context.get("kind") != "task":
                raise AssistantUnavailable(_ORIGINAL_MODEL_UNAVAILABLE)
            return context

        original = read_receipt(turn_id)
        receipt_task_id = original.get("task_id")
        if (not isinstance(receipt_task_id, str) or not receipt_task_id.strip()
                or (task_id is not None and receipt_task_id != task_id)
                or (conversation["scope_kind"] == "task" and receipt_task_id != conversation["scope_id"])):
            raise AssistantUnavailable(_ORIGINAL_MODEL_UNAVAILABLE)
        # A business-event receipt points directly to the root that owns model selection.
        if original.get("source_kind") == "business_event":
            root_id = original.get("original_turn_id")
            if not isinstance(root_id, str) or not root_id or root_id == turn_id:
                raise AssistantUnavailable(_ORIGINAL_MODEL_UNAVAILABLE)
            original = read_receipt(root_id)
        if (original.get("task_id") != receipt_task_id or original.get("source_kind") == "business_event"
                or "original_turn_id" in original):
            raise AssistantUnavailable(_ORIGINAL_MODEL_UNAVAILABLE)

        if "llm_connection" in original:
            if "implicit_llm_connection" in original:
                raise AssistantUnavailable(_ORIGINAL_MODEL_UNAVAILABLE)
            selection = original["llm_connection"]
            try:
                TaskLlmConnectionSelection.model_validate(selection)
            except ValidationError as exc:
                raise AssistantUnavailable(_ORIGINAL_MODEL_UNAVAILABLE) from exc
            return selection, None
        if "implicit_llm_connection" in original:
            implicit = original["implicit_llm_connection"]
            # Workspace defaults can have model names outside the explicit picker schema.
            if (not isinstance(implicit, dict) or implicit.keys() != {"connection_id", "provider", "model", "revision"}
                    or implicit["connection_id"] != "default"
                    or any(not isinstance(implicit[key], str) or not implicit[key].strip()
                           for key in ("provider", "model", "revision"))
                    or not re.fullmatch(r"[a-f0-9]{64}", implicit["revision"])):
                raise AssistantUnavailable(_ORIGINAL_MODEL_UNAVAILABLE)
            return None, implicit
        return None, None

    def _goal_settings(self, goal, *, require_original=True):
        repository = self._conversations_for()
        workspace_id = goal["workspace_id"]
        conversation = repository.get(goal["conversation_id"], workspace_id, goal["member_id"])
        if conversation is None:
            raise AssistantUnavailable(_ORIGINAL_MODEL_UNAVAILABLE)
        task_id = goal.get("task_id")
        source_task_id = (goal.get("request_context") or {}).get("task_id")
        if task_id is not None and source_task_id is not None and task_id != source_task_id:
            raise AssistantUnavailable(_ORIGINAL_MODEL_UNAVAILABLE)
        selection, implicit = self._original_task_model(
            repository, conversation, goal["original_turn_id"],
            task_id=source_task_id if task_id is None else task_id,
        )
        if selection is not None and not self._continuation_access(goal):
            raise AssistantUnavailable("当前成员已无法使用原来的文字服务，请在作品中重新选择。")
        if require_original and selection is None and implicit is None:
            raise AssistantUnavailable(_ORIGINAL_MODEL_UNAVAILABLE)
        try:
            return self._turn_settings(workspace_id, selection if selection is not None else implicit)
        except LlmConnectionSelectionError as exc:
            raise AssistantUnavailable(exc.message) from exc

    def _turn_settings(self, workspace_id, selection):
        if selection is None:
            return self._settings_for(workspace_id)
        return self._selected_settings_for(workspace_id, selection)

    def _original_input_model(self, request, workspace_id, conversation_id, target_turn_id):
        current_workspace, _member_id, conversation = self._conversation_owner(request, conversation_id)
        if workspace_id != current_workspace:
            raise HTTPException(404, "暂时无法打开这段对话。")
        try:
            selection, implicit = self._original_task_model(self._conversations_for(), conversation, target_turn_id)
            if selection is None and implicit is None:
                raise AssistantUnavailable(_ORIGINAL_MODEL_UNAVAILABLE)
        except AssistantUnavailable as exc:
            raise HTTPException(409, {
                "error": "llm_connection_unavailable", "submission_effect": "not_submitted",
                "message": "无法核实原对话使用的服务。草稿已保留，请重新选择后发送。",
            }) from exc
        return selection, implicit

    def _request_model_settings(self, request, workspace_id, selection, implicit=None, *, snapshot=False):
        if selection is not None:
            try:
                self._connection_access(request, workspace_id)
            except HTTPException as exc:
                if exc.status_code == 503:
                    raise HTTPException(503, task_access_unavailable_detail()) from exc
                if exc.status_code == 403:
                    raise HTTPException(403, {
                        "error": "llm_connection_unavailable", "submission_effect": "not_submitted",
                        "message": exc.detail,
                    }) from exc
                raise
        try:
            if snapshot and selection is None and implicit is None:
                return snapshot_workspace_default(workspace_id, self._settings_for)
            settings = self._turn_settings(workspace_id, selection if selection is not None else implicit)
            return (settings, implicit) if snapshot else settings
        except LlmConnectionSelectionError as exc:
            raise HTTPException(exc.status_code, {
                "error": "llm_connection_unavailable", "message": exc.message,
                "submission_effect": "not_submitted",
            }) from exc

    def _run(self, stage, request, on_event):
        sanitizer = self._stream_for().sanitizer(stage.workspace_id) if on_event is None else None
        def record_event(event):
            self.case().record_window_event(event, workspace_id=stage.workspace_id,
                member_id=stage.member_id, task_id=stage.task_id, turn_id=stage.turn_id)
            if on_event is not None:
                on_event(event)
            else:
                # SSE persists in its publisher; ordinary JSON requests need
                # the same safe history without depending on that publisher.
                safe = (_safe_compaction_event(event) if event.get('type') == 'context_compaction'
                        else sanitizer.activity_event(event))
                if safe is not None:
                    self._conversations_for().append_event(stage.turn_id, safe)

        repository = self._conversations_for()
        context = repository.consumed_turn_request_context(
            stage.turn_id, stage.conversation_id, stage.workspace_id, stage.member_id)
        delivery = self.input_delivery(request, stage.conversation_id, stage.turn_id)

        def checkpoint(phase, input_id=None, mode=None):
            if phase == "authorize_write":
                return isinstance(mode, str) and task_operation_allowed(
                    repository, {**native_binding, "input_id": input_id}, mode)
            return delivery(phase, input_id, mode)

        native_actor = self._request_actor(request, stage.workspace_id)
        native_binding = {'workspace_id':stage.workspace_id, 'member_id':stage.member_id,
            'task_id':stage.task_id, 'conversation_id':stage.conversation_id,
            'turn_id':stage.turn_id, 'input_id':None, 'task_version':stage.task_version}
        native_handler = (_guard_operations(repository, self._native_handler(native_actor, native_binding))
                          if native_actor is not None else None)
        listening = (request.app.state.workspace_save_notifications.listen(
            stage.workspace_id, stage.member_id, stage.task_id, stage.turn_id, on_event)
            if on_event is not None else nullcontext())
        settings = stage.settings
        references = (context.get("target_snapshot") or {}).get("selected_references", [])
        inline_knowledge = self._read_inline_knowledge(request, settings, references)
        with listening:
            return self._run_task(settings,
                workspace_id=stage.workspace_id,
                local_member_token=self._local_token(request) or None,
                caller_user_id=stage.caller_user_id if not stage.local_diagnostic else None,
                task_id=stage.task_id, conversation_id=stage.conversation_id,
                message=stage.message, stage=stage.stage, selected_refs=stage.selected_refs,
                playhead_ms=stage.playhead_ms,
                authorization=request.headers.get('authorization'), cookie=request.headers.get('cookie'),
                on_event=record_event, turn_id=stage.turn_id,
                native_handler=native_handler, source_binding={**native_binding, **inline_context(context)},
                selected_references=references, inline_knowledge=inline_knowledge,
                input_handler=checkpoint,
                profile_reference=stage.profile_reference, knowledge_reference=stage.knowledge_reference,
                task_version=_runtime_version(stage.task_version, context), material_selection=stage.material_selection)

    def _answer(self, stage, request, on_event, response_model):
        if isinstance(stage, admission.ReadWorkspace):
            return self._workspace_for(request)
        if isinstance(stage, admission.ReadConversationOwner):
            return self._conversation_owner(request, stage.conversation_id)
        if isinstance(stage, admission.CleanText):
            return self._clean_text(stage.value, stage.workspace_id)
        if isinstance(stage, admission.ValidateReference):
            return self._validate_reference(request, stage.reference)
        if isinstance(stage, admission.ProfileSnapshot):
            return self._profile_snapshot(request, stage.kind, stage.profile_id, stage.version)
        if isinstance(stage, admission.KnowledgeSnapshot):
            return self._knowledge_snapshot(request, stage.knowledge_item_id, stage.version, stage.locator)
        if isinstance(stage, admission.AccessTask):
            return (self._access_task(stage.task_id, request, write=True) if stage.write
                    else self._access_task(stage.task_id, request))
        if isinstance(stage, admission.ReadSubtitleTracks):
            return self._read_subtitles(stage.workspace_id, stage.task_id)
        if isinstance(stage, admission.ResolveTurnScope):
            return self._resolve_scope(stage.workspace_id, stage.task, stage.selection)
        if isinstance(stage, admission.ReadTimelineForTask):
            return self._timeline_for_task(stage.workspace_id, stage.task_id, stage.version_id)
        if isinstance(stage, admission.ReadTaskClipMaterial):
            return self._clip_material(request, stage.task, stage.selected_refs)
        if isinstance(stage, admission.ReadMaterialSnapshot):
            return self._material_snapshot(request, stage.selection)
        if isinstance(stage, admission.RegisterControl):
            return self._register_control(stage.turn_id)
        if isinstance(stage, admission.EmitTurnEvent):
            if on_event is not None:
                return on_event(stage.event)
            return None
        if isinstance(stage, admission.RenderReplay):
            return response_model.model_validate(stage.value)
        if isinstance(stage, admission.RenderRunningTurn):
            return response_model(reply=stage.reply, provider=stage.provider, model=stage.model,
                turn_id=stage.turn_id, turn_status='running', draft_version=stage.draft_version)
        if isinstance(stage, admission.RequestGenerationStop):
            return self._generation_for(stage.workspace_id).request_stop(
                stage.workspace_id, stage.task_id, stage.request_id, stage.member_id)
        if isinstance(stage, admission.StopControl):
            return self._stop_control(stage.turn_id)
        if isinstance(stage, admission.InvalidateGoal):
            return self._goal_for().invalidate(stage.turn_id, stage.reason)
        if isinstance(stage, task.ReadTask):
            return self._read_task(stage.workspace_id, stage.task_id)
        if isinstance(stage, task.ReadTaskRecord):
            return self._read_task_record(stage.workspace_id, stage.task_id)
        if isinstance(stage, task.ReadTimeline):
            return self._read_timeline(stage.workspace_id, stage.version_id)
        if isinstance(stage, task.ReadCaller):
            return self._read_caller(request, stage.workspace_id)
        if isinstance(stage, task.TaskVisible):
            return self._content_visible(request, stage.workspace_id, stage.visibility, stage.owner_user_id)
        if isinstance(stage, task.ReadMember):
            return self._read_member(request, stage.workspace_id)
        if isinstance(stage, task.ReadGoalPlan):
            return self._read_goal_plan(stage.workspace_id, stage.task)
        if isinstance(stage, task.GoalShuttingDown):
            return self._goal_shutting_down()
        if isinstance(stage, task.GoalStream):
            return self._stream_for().sanitizer(stage.workspace_id), lambda value: self._safe_text(value, stage.workspace_id)
        if isinstance(stage, task.RunGoalTask):
            goal, business = stage.goal, stage.business
            host = TaskBusinessAdapter(business)
            native = NativeOperationHandler(business.native_case, stage.native_actor, None, self._runtime_for,
                delegate=host.native_call)
            settings = self._goal_settings(goal)
            delivery = business.input_delivery(stage.binding)
            consume = delivery.consume

            def consume_bound_input(item, **options):
                # Recheck before the business transaction seals a later input.
                try:
                    self._goal_settings(goal)
                except AssistantUnavailable as exc:
                    raise ValueError(str(exc)) from exc
                return _verified_input(consume(item, **options), item["request_context"])

            delivery.consume = consume_bound_input
            context = stage.request_context
            repository = self._conversations_for()
            return self._run_task(settings, workspace_id=goal['workspace_id'],
                caller_user_id=goal['member_id'], task_id=goal['task_id'], conversation_id=goal['conversation_id'],
                message=stage.message, stage=stage.stage, selected_refs=stage.selected_refs,
                playhead_ms=stage.playhead_ms, on_event=stage.on_event, turn_id=stage.turn_id,
                business_handler=_guard_operations(repository, host), native_handler=_guard_operations(repository, native),
                source_binding={**stage.binding, **inline_context(context)},
                input_handler=delivery, profile_reference=stage.facts.get('profile_reference'),
                knowledge_reference=stage.facts.get('knowledge_reference'),
                task_version=_runtime_version(stage.task_version, context),
                material_selection=None, selected_references=stage.task_version.get('selected_references', []),
                continuation_context=jsonable_encoder(stage.continuation_context))
        if isinstance(stage, task.ReadSettings):
            implicit = None
            if stage.conversation_id is not None and (follow_up := getattr(request.state, 'conversation_input', None)):
                original, implicit = self._original_input_model(
                    request, stage.workspace_id, stage.conversation_id, follow_up['target_turn_id'])
                if original != stage.selection:
                    raise HTTPException(409, {
                        "error": "llm_connection_unavailable", "submission_effect": "not_submitted",
                        "message": "原对话使用的服务已变化。草稿已保留，请重新核对后发送。",
                    })
            return self._request_model_settings(request, stage.workspace_id, stage.selection, implicit,
                                                snapshot=stage.conversation_id is not None)
        if isinstance(stage, task.SafeText):
            return self._safe_text(stage.value, stage.workspace_id)
        if isinstance(stage, task.RequireActor):
            return self._require_actor(request, stage.workspace_id)
        if isinstance(stage, task.BeginTurn):
            return self.begin(request, stage.conversation_id, stage.scope_kind, stage.scope_id,
                stage.message, stage.client_request_id, stage.expected_draft_version,
                stage.request_context, on_event, expected_reference_version=stage.expected_reference_version,
                authorize_replay=stage.authorize_replay)
        if isinstance(stage, task.ReplayTurn):
            response = self.replay(stage.turn_id, CreationTaskAssistantTurnResponse,
                provider=stage.provider, model=stage.model, draft_version=stage.draft_version)
            if on_event is not None:
                on_event({"type": "turn_started", "turn_id": stage.turn_id, "turn_state": response.turn_status,
                          "draft_version": stage.draft_version})
            return response
        if isinstance(stage, task.RunTask):
            return self._run(stage, request, on_event)
        if isinstance(stage, task.BuildTaskResponse):
            return CreationTaskAssistantTurnResponse(**stage.fields)
        if isinstance(stage, task.SerializeView):
            return stage.value.model_dump(mode=stage.mode)
        if isinstance(stage, task.ForgetControl):
            return self._forget_control(stage.turn_id)
        if isinstance(stage, task.ReadAppliedEdit):
            return self._applied_edit(stage.task_id, request, stage.turn_id, stage.details)
        if isinstance(stage, task.ResolveQuality):
            return resolve_quality_continuation(stage.preview, task_id=stage.task_id,
                invocation_input_id=stage.invocation_input_id,
                read_original=lambda job_id, failed_request_id: self._read_quality(
                    request, stage.task_id, job_id, failed_request_id))
        if isinstance(stage, task.ResolveWindow):
            return resolve_script_window_request(stage.preview, task_id=stage.task_id,
                read_original=lambda request_id, operation, script_id: self._read_window(
                    request, stage.task_id, request_id, operation, script_id))
        if isinstance(stage, task.ValidateWindow):
            return AssistantScriptWindowRequestResponse.model_validate(stage.value)
        if isinstance(stage, task.ResolveSegmentRevision):
            return resolve_segment_revision(stage.preview, task_id=stage.task_id, input_id=stage.input_id,
                read_original=lambda request_id: self._read_segment(
                    stage.workspace_id, stage.task_id, request_id, stage.actor))
        if isinstance(stage, task.ResolveTimelineRestore):
            return resolve_timeline_restore(stage.preview, task_id=stage.task_id,
                read_original=lambda request_id: self._read_restore(
                    stage.workspace_id, stage.task_id, request_id, stage.actor))
        if isinstance(stage, task.ResolveStoryboard):
            return self._storyboard(stage.task_id, request, stage.turn_id, stage.details)
        if isinstance(stage, task.ResolveScriptTool):
            return self._script_tool(stage.task_id, request, stage.turn_id, stage.details)
        if isinstance(stage, task.RelatedMedia):
            return self._related_media(stage.task_id, request, stage.turn_id, stage.conversation_id, stage.details)
        if isinstance(stage, task.ResolveEditRequest):
            return self._edit_request(stage.task_id, request, stage.turn_id, stage.details)
        if isinstance(stage, task.SelectMediaFinish):
            return self._media_binding().select_finish(stage.turn_id, stage.value)
        if isinstance(stage, task.CompletedMedia):
            return self._completed_media(stage.task, request, stage.turn_id, stage.slot,
                contract=stage.contract, input_refs=stage.input_refs)
        if isinstance(stage, task.ReadMedia):
            return self._read_media(stage.task_id, stage.job_id, request)
        if isinstance(stage, task.ValidateMedia):
            return TaskMediaJobResponse.model_validate(stage.value)
        if isinstance(stage, task.ReadScript):
            return self._read_script(stage.workspace_id, stage.script_id)
        if isinstance(stage, task.ValidateScript):
            return CreationTaskScriptResponse.model_validate(stage.value)
        if isinstance(stage, task.ValidateTopics):
            return CreationTaskTopicsResponse.model_validate(stage.value)
        if isinstance(stage, task.ReadBoundExecution):
            return self._bound_execution(stage.task_id, request, stage.job_id)
        if isinstance(stage, task.BindObservation):
            return self._bind_observation(stage.task_id, request, stage.turn_id, stage.details, stage.result)
        if isinstance(stage, task.BindExecution):
            return self._bind_execution(stage.task_id, request, stage.turn_id, stage.status)
        if isinstance(stage, task.ValidateEditPreview):
            return CreationTaskEditPreviewResponse.model_validate(stage.value)
        if isinstance(stage, task.ReadEditProposal):
            return self._read_proposal(stage.workspace_id, stage.proposal_id)
        if isinstance(stage, task.ReadEditIntent):
            return self._read_intent(stage.workspace_id, stage.intent_id)
        if isinstance(stage, task.RenderEditPreview):
            return self._render_edit_preview(stage.intent, stage.proposal)
        if isinstance(stage, task.RegisterGoal):
            return self._goal_for().register_turn(stage.turn_id)
        if isinstance(stage, task.BindGoalScope):
            return self._bind_goal_scope(request, stage.goal)
        if isinstance(stage, task.WakeContinuations):
            return self._wake()
        raise TypeError(f'Unsupported task-turn checkpoint: {type(stage).__name__}')


def build_task_turn_router(adapter_for):
    router = APIRouter()

    @router.post('/api/creation-tasks/{task_id}/assistant/turn', response_model=CreationTaskAssistantTurnResponse)
    def creation_task_assistant_turn(task_id: str, request: Request, payload: CreationTaskAssistantTurnRequest):
        return adapter_for().task_turn(task_id, request, payload)

    @router.post('/api/assistant/conversations/{conversation_id}/stop')
    def stop_assistant_conversation_turn(conversation_id: str, request: Request, payload: AssistantConversationStopRequest):
        return adapter_for().stop(conversation_id, request, payload)

    return router
