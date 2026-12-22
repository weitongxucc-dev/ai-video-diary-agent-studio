from __future__ import annotations

# Stable public host boundary. Concrete runtime modules own their private state;
# this module assembles dependencies and preserves existing caller entry points.
import os
import shutil as shutil
import subprocess
from pathlib import Path
from typing import Callable
from app.config import Settings
from app.assistant.script_generation_policy import is_script_generation
import app.assistant.catalogue as _owner_app_assistant_catalogue
from app.assistant.catalogue import SCRIPT_GENERATION_TOOLS, ASSISTANT_BUSINESS_TOOLS, SYSTEM_PROMPT, PLAN_PROMPT, SCRIPT_PROMPT, TOPIC_PROMPT, _PI_TOOL_LABELS as _PI_TOOL_LABELS
import app.assistant.failures as _owner_app_assistant_failures
from app.assistant.failures import AssistantUnavailable as AssistantUnavailable, _fail as _fail, _classify_output, FAILURE_KEY_REJECTED as FAILURE_KEY_REJECTED, FAILURE_ADDRESS_UNREACHABLE as FAILURE_ADDRESS_UNREACHABLE, FAILURE_TIMEOUT as FAILURE_TIMEOUT, FAILURE_RUNTIME_MISSING as FAILURE_RUNTIME_MISSING, FAILURE_TOOL_FAILED as FAILURE_TOOL_FAILED, FAILURE_UNKNOWN as FAILURE_UNKNOWN
from app.assistant.projection import _safe_tool_result_summary as _safe_tool_result_summary, _business_event_lines, _PiStreamProjector
from app.assistant.result_projection import read_sdk_result
from app.assistant.service_observations import _record_service
from app.assistant.turn_control import AssistantStopped as AssistantStopped, TurnControl, _terminate_process_group
from app.assistant.sessions import SessionLocks
from app.assistant.runtime_configuration import _agent_root, _configured_model
from app.assistant.runtime_checks import _pi_executable, runtime_checks
from app.assistant.preflight import read_task_before_pi, read_memory_before_pi
from app.assistant.process_runner import run_pi_streaming
from app.assistant.turn import run_turn

MEMORY_TOOLS = _owner_app_assistant_catalogue.MEMORY_TOOLS
SCRIPT_TOOL_READS = _owner_app_assistant_catalogue.SCRIPT_TOOL_READS
TASK_READ_PREVIEW_TOOLS = _owner_app_assistant_catalogue.TASK_READ_PREVIEW_TOOLS
MATERIAL_PROMPT = _owner_app_assistant_catalogue.MATERIAL_PROMPT
_tool_error_seen = _owner_app_assistant_failures._tool_error_seen
_FAILURES = _owner_app_assistant_failures._FAILURES

_turn_control = TurnControl(terminate=lambda process, **kwargs: _terminate_process_group(process, **kwargs))
_session_control = SessionLocks()
# Existing diagnostic readers can inspect markers; all writes stay with owner.
_turn_stop_events = _turn_control.stop_events

def turn_stopped(turn_id: str) -> bool:
    return _turn_control.is_stopped(turn_id)


def request_stop_turn(turn_id: str) -> bool:
    return _turn_control.request_stop(turn_id)

def register_turn_control(turn_id: str):
    return _turn_control.register(turn_id)

def forget_turn_control(turn_id: str) -> None:
    _turn_control.forget(turn_id)

def stop_all_assistant_turns(*, deadline_monotonic: float | None = None) -> list[str]:
    return _turn_control.stop_all(deadline_monotonic=deadline_monotonic)

def _extension_path() -> Path:
    return Path(os.getenv("AI_VIDEO_DIARY_PI_EXTENSION") or Path(__file__).parents[1] / "agent_tools" / "diary_tools.ts")

def pi_runtime_checks() -> list[dict]:
    return runtime_checks(_extension_path(), _pi_executable)

def _run_pi_streaming(cmd: list[str], *, message: str, env: dict[str, str], cwd: Path,
    timeout_seconds: int, on_event, turn_id: str | None = None, keep_turn_control: bool = False, input_handler=None, business_handler=None, native_handler=None, source_binding=None, attempt_sink=None, reserve_model=None,
) -> subprocess.CompletedProcess[str]:
    return run_pi_streaming(cmd, message=message, env=env, cwd=cwd, timeout_seconds=timeout_seconds,
        on_event=on_event, turn_id=turn_id, keep_turn_control=keep_turn_control, control=_turn_control,
        terminate=_terminate_process_group, projector_factory=_PiStreamProjector, business_event_lines=_business_event_lines, input_handler=input_handler, business_handler=business_handler,native_handler=native_handler,source_binding=source_binding,attempt_sink=attempt_sink,reserve_model=reserve_model)

def _read_task_before_pi(extension: Path, env: dict[str, str], cwd: Path, *, business_handler=None, source_binding=None) -> dict:
    return read_task_before_pi(extension, env, cwd, run_process=_run_pi_streaming,
        business_handler=business_handler,source_binding=source_binding)

def _read_memory_before_pi(extension: Path, env: dict[str, str], cwd: Path, *, business_handler=None, source_binding=None) -> dict:
    return read_memory_before_pi(extension, env, cwd, run_process=_run_pi_streaming,
        business_handler=business_handler,source_binding=source_binding)

def _material_tool_selection(selection: dict[str, str] | None) -> dict[str, str] | None:
    if selection is None:
        return None
    return {
        "scope": selection["scope"],
        "assetId": selection["asset_id"],
        **({"segmentId": selection["segment_id"]} if selection["scope"] == "segment" else {}),
        **({"expectedUpdatedAt": selection["expected_updated_at"]} if "expected_updated_at" in selection else {}),
        **({"expectedSegmentUpdatedAt": selection["expected_segment_updated_at"]} if "expected_segment_updated_at" in selection else {}),
    }


def run_task_turn(
    settings: Settings,
    *,
    workspace_id: str,
    task_id: str,
    conversation_id: str | None = None,
    message: str,
    stage: str,
    selected_refs: list[str],
    playhead_ms: int | None,
    authorization: str | None = None,
    cookie: str | None = None,
    local_member_token: str | None = None,
    caller_user_id: str | None = None,
    on_event: Callable[[dict[str, object]], None] | None = None,
    turn_id: str | None = None,
    profile_reference: dict[str, object] | None = None,
    knowledge_reference: dict[str, object] | None = None,
    task_version: dict[str, object] | None = None,
    material_selection: dict[str, str] | None = None,
    continuation_context: dict[str, object] | None = None,
    selected_references: list[dict] | None = None,
    inline_knowledge: dict[str, str] | None = None,
    input_handler=None,
    business_handler=None, native_handler=None, source_binding=None,
) -> tuple[str, dict | None]:
    script_turn = stage == "script"
    topic_turn = stage == "topic"
    tools = ",".join(ASSISTANT_BUSINESS_TOOLS[
        "task_edit" if continuation_context else "topic" if topic_turn else "script" if script_turn else "task_edit"
    ])
    generation = is_script_generation(source_binding or {})
    prompt = SYSTEM_PROMPT if continuation_context else TOPIC_PROMPT if topic_turn else SCRIPT_PROMPT if script_turn else SYSTEM_PROMPT
    if generation:
        binding = source_binding or {}
        expected = {'workspace_id': workspace_id, 'task_id': task_id, 'member_id': caller_user_id,
                    'conversation_id': conversation_id, 'turn_id': turn_id}
        if (binding.get('intent_kind') != 'script_generation' or not binding.get('generation_request_id')
                or business_handler is None or not script_turn or continuation_context is not None
                or any(value is None or binding.get(key) != value for key,value in expected.items())
                or binding.get('input_id') is not None or binding.get('input_turn_id') is not None):
            raise ValueError('生成动作缺少真实原请求、会话或宿主业务绑定')
        tools = ','.join(SCRIPT_GENERATION_TOOLS)
        native_handler = None
        input_handler = None
        prompt += ('\n本轮来自真实的生成文案按钮动作，不是新的用户发言，也不是整任务制作委托。'
                   'message是原请求的创作要求数据；只保存本请求的完整待审稿。'
                   '按原窗口版本与稳定段落ID规划；未知仅查原请求，不换键或重新开始。'
                   '不采用稿件、不启动制作、不写偏好；服务端独立核查并收口draft-ready，不以模型话术判完成。')
    return _run_turn(
        settings, workspace_id=workspace_id, task_id=task_id, message=message,
        stage=stage, selected_refs=selected_refs, playhead_ms=playhead_ms,
        authorization=authorization, cookie=cookie,
        local_member_token=local_member_token, caller_user_id=caller_user_id,
        on_event=on_event,
        prompt=prompt,
        tool_names=tools if generation else tools + (",read_selected_profile" if profile_reference else "") + (",read_selected_knowledge" if knowledge_reference else ""),
        preview_kind="edit_preview" if continuation_context else "topic_generation" if topic_turn else "script_draft" if script_turn else "edit_preview",
        session_key=(f"conversation:{conversation_id}"
                     if conversation_id else f"task:{task_id}:{'topic' if topic_turn else 'script' if script_turn else 'edit'}"),
        turn_id=turn_id, profile_reference=profile_reference, knowledge_reference=knowledge_reference, task_version=task_version,
        material_selection=_material_tool_selection(material_selection),
        continuation_context=continuation_context, selected_references=selected_references, inline_knowledge=inline_knowledge, input_handler=input_handler, business_handler=business_handler,native_handler=native_handler,source_binding=source_binding,
    )


def run_plan_turn(
    settings: Settings,
    *,
    workspace_id: str,
    conversation_id: str,
    message: str,
    authorization: str | None = None,
    cookie: str | None = None,
    local_member_token: str | None = None,
    caller_user_id: str | None = None,
    on_event: Callable[[dict[str, object]], None] | None = None,
    turn_id: str | None = None,
    profile_reference: dict[str, object] | None = None,
    knowledge_reference: dict[str, object] | None = None,
    creation_request: dict[str, object] | None = None,
    keep_turn_control: bool = False,
    selected_references: list[dict] | None = None,
    input_handler=None,
    material_selection: dict | None = None,
    home_evidence_continuation: bool = False,
) -> tuple[str, dict | None]:
    materials = [item["selection"] for item in (selected_references or []) if item["kind"] == "material"]
    selection = materials[0] if len(materials) == 1 else material_selection if not materials else None
    tools = ASSISTANT_BUSINESS_TOOLS["home"]
    if selection is not None:
        tools += ("read_selected_material", "suggest_selected_material_tags", "update_selected_material_tags")
    if creation_request is not None:
        tools = tuple(name for name in tools if name != "preview_creation_plan")
    return _run_turn(
        settings, workspace_id=workspace_id, task_id="", message=message,
        stage="", selected_refs=[], playhead_ms=None,
        authorization=authorization, cookie=cookie,
        local_member_token=local_member_token, caller_user_id=caller_user_id,
        on_event=on_event,
        prompt=PLAN_PROMPT, tool_names=",".join(tools) + (",read_selected_profile" if profile_reference else "") + (",read_selected_knowledge" if knowledge_reference else ""),
        preview_kind="plan_preview", session_key=f"conversation:{conversation_id}", turn_id=turn_id, profile_reference=profile_reference, knowledge_reference=knowledge_reference,
        creation_request=creation_request, material_selection=_material_tool_selection(selection),
        keep_turn_control=keep_turn_control, selected_references=selected_references, input_handler=input_handler,
        continuation_policy=({"kind": "home_evidence_source_task", "maxTurns": 1}
                             if home_evidence_continuation and not materials and selection is None else None),
    )


def run_material_turn(
    settings: Settings,
    *,
    workspace_id: str,
    conversation_id: str,
    message: str,
    selection: dict[str, str] | None = None,
    authorization: str | None = None,
    cookie: str | None = None,
    local_member_token: str | None = None,
    caller_user_id: str | None = None,
    on_event: Callable[[dict[str, object]], None] | None = None,
    turn_id: str | None = None,
    selected_references: list[dict] | None = None,
    input_handler=None,
) -> tuple[str, dict | None]:
    return run_plan_turn(
        settings, workspace_id=workspace_id, conversation_id=conversation_id, message=message,
        authorization=authorization, cookie=cookie, local_member_token=local_member_token,
        caller_user_id=caller_user_id, on_event=on_event, turn_id=turn_id,
        selected_references=selected_references, input_handler=input_handler, material_selection=selection,
    )


def _run_turn(
    settings: Settings,
    *,
    workspace_id: str,
    task_id: str,
    message: str,
    stage: str,
    selected_refs: list[str],
    playhead_ms: int | None,
    authorization: str | None,
    cookie: str | None,
    local_member_token: str | None,
    caller_user_id: str | None,
    prompt: str,
    tool_names: str,
    preview_kind: str,
    session_key: str | None = None,
    on_event: Callable[[dict[str, object]], None] | None = None,
    material_selection: dict[str, str] | None = None,
    profile_reference: dict[str, object] | None = None,
    knowledge_reference: dict[str, object] | None = None,
    task_version: dict[str, object] | None = None,
    creation_request: dict[str, object] | None = None,
    keep_turn_control: bool = False,
    turn_id: str | None = None,
    continuation_context: dict[str, object] | None = None,
    continuation_policy: dict[str, object] | None = None,
    selected_references: list[dict] | None = None,
    inline_knowledge: dict[str, str] | None = None,
    input_handler=None,
    business_handler=None, native_handler=None, source_binding=None,
) -> tuple[str, dict | None]:
    from functools import partial
    from app.conversation_repository import ConversationRepository
    from app.assistant.model_budget import ModelAdmission, requires_goal
    process = _run_pi_streaming
    if turn_id and caller_user_id and session_key and session_key.startswith("conversation:"):
        owner = ConversationRepository(settings.database_path, initialize=False)
        scope = (workspace_id, caller_user_id, session_key.removeprefix("conversation:"), turn_id)
        process = partial(process, attempt_sink=partial(owner.record_model_attempt, *scope))
        if not settings.llm_allows_anonymous_local:
            process = partial(process, reserve_model=partial(owner.reserve_model_attempt, *scope,
                                                             ModelAdmission.from_settings(settings), detailed=True))
    elif requires_goal(settings):
        # Unbound diagnostics cannot consume an unidentified paid goal.
        raise _fail(_owner_app_assistant_failures.FAILURE_BUDGET_BLOCKED)
    return run_turn(settings, check_runtime=pi_runtime_checks, find_pi=_pi_executable,
        extension=_extension_path(), configure_model=_configured_model, agent_root=_agent_root,
        read_task=_read_task_before_pi, read_memory=_read_memory_before_pi, run_process=process,
        record_service=_record_service, parse_result=read_sdk_result, classify_output=_classify_output,
        sessions=_session_control, control=_turn_control,
        workspace_id=workspace_id, task_id=task_id, message=message, stage=stage, selected_refs=selected_refs,
        playhead_ms=playhead_ms, authorization=authorization, cookie=cookie, local_member_token=local_member_token,
        caller_user_id=caller_user_id, prompt=prompt, tool_names=tool_names, preview_kind=preview_kind,
        session_key=session_key, on_event=on_event, material_selection=material_selection,
        profile_reference=profile_reference, knowledge_reference=knowledge_reference, task_version=task_version,
        creation_request=creation_request, keep_turn_control=keep_turn_control, turn_id=turn_id,
        continuation_context=continuation_context, continuation_policy=continuation_policy,
        selected_references=selected_references, inline_knowledge=inline_knowledge, input_handler=input_handler,business_handler=business_handler,native_handler=native_handler,source_binding=source_binding)
