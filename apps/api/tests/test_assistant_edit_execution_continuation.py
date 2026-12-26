"""One input's committed edit may continue; no model, worker or media process."""
import json
import os
import subprocess
from pathlib import Path
from dataclasses import replace
from uuid import uuid4

import pytest
from starlette.requests import Request

import app.main as main
from app.conversation_repository import ConversationRepository
from app.assistant.result_projection import project_business_result, read_sdk_result
from app.assistant.failures import AssistantUnavailable, FAILURE_OVERLOADED, FAILURE_QUOTA_EXHAUSTED, FAILURE_RATE_LIMITED
from test_typed_assistant_edits_api import metadata_http_state as metadata_http_state  # noqa: F401


def source_turn(state, conversations):
    member = state.members.resolve_member(state.token)
    chat = conversations.create("ws", member.member_id, "home", "home", "编辑并制作")
    chat = conversations.save_draft(chat["id"], "ws", member.member_id, "修改字幕并更新成片", 0)
    turn, _ = conversations.create_turn_idempotent(chat["id"], "ws", member.member_id,
        chat["draft_text"], str(uuid4()), chat["draft_version"], {"kind": "task", "task_id": state.task.id,
        "stage": "montage", "target_snapshot": {"timeline_version_id": state.base.id, "timeline_sequence": state.base.sequence}})
    conversations.record_input_understanding(chat["id"], "ws", member.member_id, turn["id"], None,
        kind="effective_modification", summary=chat["draft_text"], target_refs=[])
    return turn


@pytest.mark.parametrize("case", ["own", "other_turn", "unknown", "foreign_version", "other_input"])
def test_execution_accepts_only_this_inputs_committed_successor(metadata_http_state, tmp_path, monkeypatch, case):
    state = metadata_http_state
    conversations = ConversationRepository(state.repo.database_path)
    monkeypatch.setattr(main, "conversation_repo", conversations)
    turn = source_turn(state, conversations)
    # The isolated local roster belongs to this workspace; use the real identity reader.
    monkeypatch.setattr(main, "LEGACY_WORKSPACE_ID", "ws")
    writer = source_turn(state, conversations) if case == "other_turn" else turn
    response = state.client.post(state.url + "/edits/exact", json={"operation_type": "UpdateSubtitleCue",
        "cue_id": "cue", "text": "已保存的新字幕", "request_id": str(uuid4()), "assistant_turn_id": writer["id"],
        "expected_timeline_version_id": state.base.id, "expected_timeline_sequence": state.base.sequence})
    assert response.status_code == 200, response.text
    edited = state.repo.task_records.get_creation_task("ws", state.task.id)
    if case == "unknown":
        from app.creation.editing.exact_preview_use_case import ExactPreviewUseCase
        original = ExactPreviewUseCase.read_request_receipt
        monkeypatch.setattr(ExactPreviewUseCase, "read_request_receipt",
            lambda self, *args, **kwargs: {**original(self, *args, **kwargs), "status": "unknown"})
    elif case == "foreign_version":
        version = state.repo.timeline_records.get_timeline_version("ws", edited.current_timeline_version_id)
        state.repo.timeline_records.create_timeline_version(replace(version, id="foreign-version", parent_version_id=version.id, sequence=version.sequence+1))
    if case == "other_input":
        conversations.append_event(turn["id"], {"type": "assistant_input", "status": "consumed", "input_id": str(uuid4()),
            "target_turn_id": turn["id"], "message": "追加输入", "mode": "steer", "request_context": {
            "kind": "task", "task_id": state.task.id, "stage": "montage", "target_snapshot": {
            "timeline_version_id": state.base.id, "timeline_sequence": state.base.sequence}}})
    request = Request({"type": "http", "headers": [(b"x-local-member-token", state.token.encode())]})
    if case == "own":
        source, replay = main._assistant_execution_source(state.task.id, request, turn["id"], "resume")
        assert replay is None and source["expected_timeline_version_id"] == edited.current_timeline_version_id
        assert source["expected_timeline_sequence"] == state.base.sequence + 1
    else:
        with pytest.raises(main.HTTPException) as error:
            main._assistant_execution_source(state.task.id, request, turn["id"], "resume")
        assert error.value.status_code == 409


def completion(*events, answer="已处理", status="settled"):
    return {"status": status, "answer": answer, "input_id": "turn", "tool_results": list(events)}


def event(name, details, *, failed=False):
    return {"type": "tool_execution_end", "toolName": name, "isError": failed,
            "result": {"details": {**details, "invocation_input_id": "turn"}}}


@pytest.mark.parametrize("later", ["tool_failed", "provider_failed", "render_finished"])
def test_later_failure_or_render_does_not_erase_committed_edit(later):
    edit = event("apply_typed_edit", {"kind": "edit_applied", "request_id": "original", "result": {"operation": {"result_version_id": "edited-v3"}}})
    if later == "render_finished":
        rendered = event("resume_creation_execution", {"kind": "execution_action", "action": "resume",
            "status": {"task_id": "task", "job": {"id": "render", "status": "succeeded"}, "video_ready": True,
                       "current_timeline_version_id": "rendered-v4"}})
        reply, result = project_business_result(completion(edit, rendered))
        assert result["kind"] == "execution_action" and result["status"]["video_ready"]
        assert result["applied_edit"]["result"]["operation"]["result_version_id"] == "edited-v3"
    else:
        failed = event("resume_creation_execution", {"kind": "execution_action_failed"}, failed=True)
        reply, result = project_business_result(completion(edit, failed) if later == "tool_failed" else completion(edit, answer="", status="failed"))
        assert result["kind"] == "edit_applied" and result["request_id"] == "original"
        assert "修改已保存" in reply


def test_529_error_retains_safe_service_classification():
    value = {"type": "creation_session_result", "protocol": 1, "owner": "pi-coding-agent-sdk",
             "status": "settled", "answer": "", "tool_results": [],
             "failure": '529: {"type":"overloaded_error","message":"当前服务集群负载较高 (2064)"}'}
    with pytest.raises(AssistantUnavailable) as error:
        read_sdk_result(json.dumps(value))
    assert error.value.cause == FAILURE_OVERLOADED and error.value.service_contacted
    assert "529" in str(error.value) and "没有留下" not in str(error.value)


@pytest.mark.parametrize('failure,cause', [
    ('429: {"type":"rate_limit_error","message":"已达到 Token Plan 用量上限 (2056)"}', FAILURE_QUOTA_EXHAUSTED),
    ('429: {"type":"rate_limit_error","message":"Too many requests"}', FAILURE_RATE_LIMITED),
    ('400: {"error":{"type":"insufficient_quota","message":"private provider details"}}', FAILURE_QUOTA_EXHAUSTED),
])
def test_provider_quota_and_rate_limits_have_distinct_safe_recovery(failure, cause):
    value = {'type': 'creation_session_result', 'protocol': 1, 'owner': 'pi-coding-agent-sdk',
        'status': 'settled', 'answer': '', 'tool_results': [], 'failure': failure}
    with pytest.raises(AssistantUnavailable) as error:
        read_sdk_result(json.dumps(value))
    assert error.value.cause == cause and error.value.service_contacted
    assert '原任务' in str(error.value) and 'private provider details' not in str(error.value)

    # User/assistant prose or a tool result cannot impersonate a provider refusal.
    value.pop('failure')
    value['answer'] = failure
    from app.assistant.failures import _classify_output
    assert _classify_output(json.dumps(value)) not in {FAILURE_QUOTA_EXHAUSTED, FAILURE_RATE_LIMITED}


TOOL_RUNNER = r"""
import {pathToFileURL} from 'node:url';
const {createDiaryExtension}=await import(process.argv[1]);
let raw='';for await(const part of process.stdin)raw+=part;
const input=JSON.parse(raw),calls=[],tools=new Map();
let task={id:'task',current_timeline_version_id:'base',timeline_sequence:2},receipt;
Object.assign(process.env,{
 AI_VIDEO_DIARY_AGENT_API_BASE:'https://fixture.invalid',AI_VIDEO_DIARY_AGENT_TASK_ID:'task',
 AI_VIDEO_DIARY_AGENT_STAGE:'montage',AI_VIDEO_DIARY_AGENT_TURN_ID:'turn',AI_VIDEO_DIARY_AGENT_USER_INSTRUCTION:'改字幕并更新成片',
 AI_VIDEO_DIARY_AGENT_TASK_READ_READY:'1',AI_VIDEO_DIARY_AGENT_TASK_VERSION:JSON.stringify({timeline_version_id:'base',timeline_sequence:2}),
 AI_VIDEO_DIARY_AGENT_EDIT_CAPABILITIES:JSON.stringify(input.capabilities)
});
globalThis.fetch=async(url,init)=>{
 const path=new URL(url).pathname,body=init?.body?JSON.parse(init.body):null;
 calls.push({path,body,method:init?.method||'GET'});
 let value={task};
 if(path.endsWith('/edits/exact')){
  const operation={id:'operation',task_id:'task',base_version_id:'base',result_version_id:'edited',status:'applied'};
  receipt={status:input.case==='unverified'?'unknown':'recorded',phase:'apply',request_id:body.request_id,result_status_code:200,submitted_input:body,result:{operation}};
  task={...task,current_timeline_version_id:input.case==='foreign'?'foreign':'edited',timeline_sequence:input.case==='foreign'?4:3};
  value={operation};
  if(input.case==='lost')throw new TypeError('original reply lost');
 }
 if(path.includes('/assistant/edit-requests/'))value=receipt;
 if(path.endsWith('/execution/resume'))value={task_id:'task',job:{id:'render',task_id:'task',status:'queued'}};
 return {ok:true,status:200,json:async()=>value};
};
const binding=createDiaryExtension(process.env);
await binding.extension({registerTool:tool=>tools.set(tool.name,tool),getAllTools:()=>[...tools.values()]});
const edit=await tools.get('apply_typed_edit').execute('direct',{operation_type:'UpdateSubtitleCue',cue_id:'cue',text:'新字幕'});
const execution=await tools.get('resume_creation_execution').execute('render',{});
console.log(JSON.stringify({edit,execution,calls}));
"""


@pytest.mark.parametrize("case", ["own", "unverified", "foreign", "lost"])
def test_tool_only_continues_after_verified_direct_edit(tmp_path, case):
    from app.schemas import CreationTaskExactEditRequest
    capabilities = {"schema": CreationTaskExactEditRequest.model_json_schema(), "supported_operations": ["UpdateSubtitleCue"],
        "direct_apply": {"endpoint": "/api/creation-tasks/task/edits/exact", "operations": [{
            "operation_type": "UpdateSubtitleCue", "available": True, "parameter_fields": ["cue_id", "text"],
            "required_fields": ["cue_id", "text"]}]}}
    module = Path(__file__).parents[1] / "agent_tools/diary_tools.ts"
    result = subprocess.run(["node", "--experimental-strip-types", "--input-type=module", "-e", TOOL_RUNNER, module.as_uri()],
        input=json.dumps({"case": case, "capabilities": capabilities}), text=True, capture_output=True, check=True,
        env={"PATH": os.environ["PATH"]}, cwd=tmp_path, timeout=15)
    value = json.loads(result.stdout)
    render_posts = [call for call in value["calls"] if call["method"] == "POST" and call["path"].endswith('/execution/resume')]
    assert len(render_posts) == (1 if case == "own" else 0)
    if case == "own":
        assert value["edit"]["details"]["kind"] == "edit_applied"
        assert value["execution"]["details"]["kind"] == "execution_action"
    else:
        assert value["execution"]["isError"] is True


@pytest.mark.parametrize("kind", ["execution_action", "execution_result", "refused", "read_refused"])
def test_host_keeps_v3_edit_receipt_when_render_has_already_reached_v4(metadata_http_state, tmp_path, monkeypatch, kind):
    from types import SimpleNamespace
    state = metadata_http_state
    conversations = ConversationRepository(state.repo.database_path)
    monkeypatch.setattr(main, "conversation_repo", conversations)
    monkeypatch.setattr(main, "_goal_service", lambda: SimpleNamespace(register_turn=lambda *_: None))
    monkeypatch.setattr(main, "_wake_assistant_continuations", lambda: None)
    turn = source_turn(state, conversations)
    request_id = str(uuid4())
    response = state.client.post(state.url + "/edits/exact", json={"operation_type": "UpdateSubtitleCue", "cue_id": "cue",
        "text": "已保存的新字幕", "request_id": request_id, "assistant_turn_id": turn["id"],
        "expected_timeline_version_id": state.base.id, "expected_timeline_sequence": state.base.sequence})
    assert response.status_code == 200, response.text
    edit_id = response.json()["operation"]["result_version_id"]
    edit_version = state.repo.timeline_records.get_timeline_version("ws", edit_id)
    state.repo.timeline_records.create_timeline_version(replace(edit_version, id="rendered-v4", parent_version_id=edit_id, sequence=edit_version.sequence+1))
    status = {"task_id": state.task.id, "job": {"id": "render", "status": "succeeded"}, "video_ready": True}
    def bound(*_args):
        if kind in {"refused", "read_refused"}:
            raise main.HTTPException(status_code=409, detail="制作来源不一致")
        assert state.repo.task_records.get_creation_task("ws", state.task.id).current_timeline_version_id == "rendered-v4"
        return status
    monkeypatch.setattr(main, "_bind_assistant_execution_result", bound)
    monkeypatch.setattr(main, "_read_bound_execution_result", bound)
    payload = main.CreationTaskAssistantTurnRequest(conversation_id=turn["conversation_id"], message="修改字幕并更新成片",
        client_request_id=uuid4(), expected_draft_version=1, context_stage="montage")
    details = {"kind": "execution_result" if kind in {"execution_result", "read_refused"} else "execution_action", "action": None if kind in {"execution_result", "read_refused"} else "resume",
        "status": status, "applied_edit": {"kind": "edit_applied", "task_id": state.task.id, "request_id": request_id,
        "phase": "apply", "query_url": state.url+"/assistant/edit-requests/"+request_id+"?phase=apply"}}
    request = Request({"type": "http", "headers": [(b"x-local-member-token", state.token.encode())]})
    result = main._task_turn_http_adapter().finish(state.task.id, request, payload, turn["id"], "真实回执", details, "montage")
    assert result.timeline_action == "apply" and str(result.edit_request.request_id) == request_id
    assert result.edit_request.result["operation"]["result_version_id"] == edit_id
    assert conversations.get_turn(turn["id"])["status"] == "completed"
    if kind in {"refused", "read_refused"}:
        assert result.execution_status is None and result.execution_action is None
        assert "修改已保存" in result.reply and "未通过核验" in result.reply
    else:
        assert result.execution_status["video_ready"]
        assert result.execution_action == ("resume" if kind == "execution_action" else None)


def test_query_after_lost_render_post_keeps_read_semantics_and_edit_receipt():
    edit = event("apply_typed_edit", {"kind": "edit_applied", "request_id": "original"})
    failed = event("resume_creation_execution", {"kind": "execution_action_failed"}, failed=True)
    query = event("read_creation_execution", {"kind": "execution_result", "status": {"job": {"id": "original", "status": "succeeded"}, "video_ready": True}})
    reply, result = project_business_result(completion(edit, failed, query))
    assert result["kind"] == "execution_result" and result["applied_edit"]["request_id"] == "original"
    assert "未新增制作请求" in reply and result["status"]["video_ready"]


@pytest.mark.parametrize("mode", [
    "lost", "unprepared", "lost_then_unprepared", "unprepared_revoked", "unprepared_expired", "unprepared_outside_scope",
    "unprepared_bind_denied", "unprepared_bind_denied_after_identity_wait",
])
def test_saved_edit_does_not_hide_later_execution_failure(metadata_http_state, monkeypatch, mode):
    from types import SimpleNamespace
    state = metadata_http_state
    permission = {"unprepared_revoked": "revoked", "unprepared_expired": "expired",
                  "unprepared_outside_scope": "outside_scope"}.get(mode)
    background_waiting_identity = mode == "unprepared_bind_denied_after_identity_wait"
    bind_denied = mode == "unprepared_bind_denied" or background_waiting_identity
    device_refused = mode == "unprepared" or bind_denied or permission is not None
    if permission:
        from datetime import UTC, datetime, timedelta
        from app.creation.contracts import TaskAuthorization
        from app.creation_execution import CreationExecutionActor

        records = state.repo.task_authorization_records
        actor = CreationExecutionActor("ws", state.member.member_id)
        identity = main._task_authorizations_for_goal(state.repo).identity(actor)
        now = datetime.now(UTC)
        expires_at = now - timedelta(hours=1) if permission == "expired" else now + timedelta(hours=1)
        operations = ("cover",) if permission == "outside_scope" else ("render",)
        grant = TaskAuthorization("prior-grant", "ws", state.task.id, identity,
            records.task_authorization_goal_revision("ws", state.task.id), operations, {},
            now - timedelta(hours=2), now - timedelta(hours=2), expires_at,
            revoked_at=now if permission == "revoked" else None)
        records.save_task_authorization(grant, expected_revision=None)
    conversations = ConversationRepository(state.repo.database_path)
    monkeypatch.setattr(main, "conversation_repo", conversations)
    registrations = []
    initially_registered = []

    def register_turn(turn_id):
        registrations.append(turn_id)
        if bind_denied:
            return conversations.register_task_goal(turn_id)
        return None

    monkeypatch.setattr(main, "_goal_service", lambda: SimpleNamespace(register_turn=register_turn))
    monkeypatch.setattr(main, "_wake_assistant_continuations", lambda: None)
    if bind_denied:
        from app.creation.task_authorization import TaskAuthorizationDenied

        def deny_scope(_request, goal):
            persisted = conversations.get_task_goal(goal["original_turn_id"])
            assert persisted == goal
            initially_registered.append((goal["status"], goal["waiting_reason"]))
            if background_waiting_identity:
                assert conversations.update_goal_checkpoint(goal["original_turn_id"], status="waiting_identity",
                    waiting_reason="interactive_identity_not_available", expected_goal=goal)
                initially_registered.append(conversations.get_task_goal(goal["original_turn_id"]))
            raise TaskAuthorizationDenied("仅测试拒绝，不应显示这段内部信息")

        monkeypatch.setattr(main, "_bind_goal_business_scope", deny_scope)
    turn = source_turn(state, conversations)
    request_id = str(uuid4())
    response = state.client.post(state.url + "/edits/exact", json={
        "operation_type": "UpdateSubtitleCue", "cue_id": "cue", "text": "文档生成",
        "request_id": request_id, "assistant_turn_id": turn["id"],
        "expected_timeline_version_id": state.base.id, "expected_timeline_sequence": state.base.sequence})
    assert response.status_code == 200, response.text
    details = {"kind": "edit_applied", "task_id": state.task.id, "request_id": request_id,
               "phase": "apply", "query_url": state.url + "/assistant/edit-requests/" + request_id + "?phase=apply"}
    from app.device_resource_status import execution_runtime_before_submit
    from app.member_permits import HostBudgetUncalibrated

    def unavailable():
        raise main.HTTPException(503, "DEVICE_HOST_MAX_CPU_PERCENT") from HostBudgetUncalibrated("not ready")

    with pytest.raises(main.HTTPException) as blocked:
        execution_runtime_before_submit(unavailable)
    assert blocked.value.status_code == 503
    failure = blocked.value.detail
    assert failure["submission_effect"] == "not_submitted" and failure["error"] == "host_budget_unavailable"
    assert "DEVICE_" not in str(failure)
    events = [event("apply_typed_edit", details)]
    if not device_refused:
        events.append(event("resume_creation_execution", {"kind": "execution_action_failed", "failure": {
            "reason": "HTTP 503 / raw transport error", "submission_effect": "unknown"}}, failed=True))
    if mode != "lost":
        events.append(event("start_creation_execution", {"kind": "execution_action_failed",
            "failure": {**failure, "task_id": state.task.id}}, failed=True))
    reply, preview = project_business_result(completion(*events, answer="成片已经完成"))
    request = Request({"type": "http", "headers": [(b"x-local-member-token", state.token.encode())]})
    payload = main.CreationTaskAssistantTurnRequest(conversation_id=turn["conversation_id"],
        message="修改字幕并更新成片", client_request_id=uuid4(), expected_draft_version=1, context_stage="montage")
    result = main._task_turn_http_adapter().finish(state.task.id, request, payload, turn["id"], reply, preview, "montage")
    saved = conversations.get_turn(turn["id"])
    assert result.timeline_action == "apply" and result.execution_status is None
    assert result.edit_request.result["operation"]["status"] == "applied"
    if device_refused:
        operation = result.edit_request.result["operation"]
        effect = {"type": "business_result", "event_id": str(uuid4()), "task_id": state.task.id,
                  "phase": "apply", "status": "confirmed", "operation_id": operation["id"],
                  "base_version_id": operation["base_version_id"], "result_version_id": operation["result_version_id"]}
        owner = state.members.resolve_member(state.token).member_id
        assert conversations.project_business_result(turn["id"], "ws", owner, effect,
            response_patch={"timeline_action": "apply"}, message="修改已保存，可以撤销。成片尚未更新。")
        cold = ConversationRepository(state.repo.database_path)
        reopened = cold.get_turn(turn["id"])
        assert reopened["assistant_text"] == saved["assistant_text"]
        assert reopened["result"]["response"]["reply"] == saved["result"]["response"]["reply"]
        assert reopened["result"]["response"]["edit_request"] == saved["result"]["response"]["edit_request"]
        assert effect in reopened["events"]
    if bind_denied:
        assert initially_registered[0] == ("waiting_result", "await_render_device_preparation")
        assert result.edit_request.result["execution_readiness"]["reason_code"] == "task_authorization_unverified"
        cold_goal = cold.get_task_goal(turn["id"])
        assert (cold_goal["status"], cold_goal["waiting_reason"]) == ("waiting_identity", "interactive_identity_not_available")
        if background_waiting_identity:
            assert cold_goal == initially_registered[1]
        assert cold_goal["current_turn_id"] == turn["id"] and cold_goal["round_count"] == 0
        assert not cold_goal["handled_event_ids"] and effect in reopened["events"]
        assert reopened["assistant_text"] == reopened["result"]["response"]["reply"] == result.reply
        assert "修改已保存" in result.reply and "核对作品权限" in result.reply
        assert "基础媒体准备" not in result.reply and "仅测试拒绝" not in result.reply
        return
    if mode == "unprepared":
        readiness = result.edit_request.result["execution_readiness"]
        assert readiness["reason_code"] == "task_authorization_unverified"
        assert "核对作品权限" not in result.reply
    if permission:
        readiness = result.edit_request.result["execution_readiness"]
        assert readiness["reason_code"] == f"task_authorization_{permission}"
        assert main._task_authorizations_for_goal(state.repo).status("ws", state.task.id, operation="render") == permission
        expected = {"revoked": "制作授权已撤销", "expired": "制作授权已过期", "outside_scope": "原授权未覆盖当前制作"}
        assert expected[permission] in result.reply
        assert "基础媒体准备" not in result.reply
        assert registrations == [] and conversations.get_task_goal(turn["id"]) is None
    else:
        assert registrations == [turn["id"]]
    assert ("awaiting_device_for_edit" in saved["result"]) == (device_refused and not permission)
    for message in (reply, result.reply, saved["assistant_text"]):
        assert "修改已保存" in message
        assert "HTTP" not in message and "DEVICE_" not in message
        if device_refused:
            assert "制作尚未开始" in message
        else:
            assert "无法确认" in message and "避免重复提交" in message
        assert "成片已经完成" not in message

    goal = conversations.register_task_goal(turn["id"])
    assert goal is not None
    owner = state.members.resolve_member(state.token).member_id
    scope = (turn["id"], turn["conversation_id"], "ws")
    if permission:
        readiness = main._goal_readiness_use_case()
        monkeypatch.setattr(readiness, "host_preparation_required",
            lambda: pytest.fail("没有当前制作授权时不应检查设备"))
        assert readiness.verify(goal, {"phase": "apply", "status": "confirmed",
            "result_version_id": result.edit_request.result["operation"]["result_version_id"]})["status"] == "waiting_identity"
        assert "awaiting_device_for_edit" not in goal
    elif device_refused:
        assert "基础媒体准备" in saved["assistant_text"]
        assert saved["result"]["awaiting_device_for_edit"] == result.edit_request.result["operation"]["result_version_id"]
    if not device_refused or permission:
        assert not conversations.stop_edit_device_wait(*scope, owner)
        return
    assert goal["waiting_reason"] == "await_render_device_preparation"
    assert not conversations.stop_edit_device_wait(*scope, "other-member")
    assert not conversations.stop_edit_device_wait(turn["id"], "another-chat", "ws", owner)
    # Ready, but not yet claimed. Stopping still wins over a late claim.
    assert conversations.update_goal_checkpoint(turn["id"], status="waiting_result",
        waiting_reason="continue_after_real_adoption", expected_goal=goal)
    assert conversations.stop_edit_device_wait(*scope, owner)
    assert not conversations.update_goal_checkpoint(turn["id"], status="waiting_result",
        waiting_reason="await_render_device_preparation", expected_goal=goal)
    assert not conversations.claim_goal_event({"root": {"id": turn["id"], "goal": goal}, "event": {}},
        {}, max_rounds=1)
    cold = ConversationRepository(state.repo.database_path)
    assert cold.get_task_goal(turn["id"])["waiting_reason"] == "user_stopped"
    assert cold.get_turn(turn["id"])["result"]["response"]["edit_request"] == saved["result"]["response"]["edit_request"]


def test_verified_edit_readback_still_reports_a_save_the_assistant_has_not_announced(metadata_http_state, monkeypatch):
    state = metadata_http_state
    conversations = ConversationRepository(state.repo.database_path)
    monkeypatch.setattr(main, "conversation_repo", conversations)
    turn = source_turn(state, conversations)
    request_id = str(uuid4())
    saved = state.client.post(state.url + "/edits/exact", json={
        "operation_type": "UpdateSubtitleCue", "cue_id": "cue", "text": "刚保存的字幕",
        "request_id": request_id, "assistant_turn_id": turn["id"],
        "expected_timeline_version_id": state.base.id, "expected_timeline_sequence": state.base.sequence})
    assert saved.status_code == 200, saved.text
    receipt = state.client.get(state.url + f"/assistant/edit-requests/{request_id}?phase=apply")
    assert receipt.status_code == 200, receipt.text
    original = receipt.json()
    operation = original["result"]["operation"]
    conversations.finish_turn(turn["id"], "completed", "这次还没报告保存结果。", result={
        "kind": "task_turn", "response": {"edit_request": original},
        "goal_business_actions": [{"kind": "edit_request", "id": request_id}],
    })
    owner = state.members.resolve_member(state.token).member_id
    effect = {"type": "business_result", "event_id": str(uuid4()), "task_id": state.task.id,
              "phase": "apply", "status": "confirmed", "request_id": request_id, "operation_id": operation["id"],
              "base_version_id": operation["base_version_id"], "result_version_id": operation["result_version_id"]}
    notice = "修改已保存，可以撤销。"
    for event_id in (effect["event_id"], str(uuid4())):
        assert conversations.project_business_result(turn["id"], "ws", owner, {**effect, "event_id": event_id},
            response_patch={"timeline_action": "apply"}, message=notice)
    turn = ConversationRepository(state.repo.database_path).get_turn(turn["id"])
    assert turn["assistant_text"].count(notice) == 1
    assert turn["result"]["response"]["edit_request"] == original
    assert turn["result"]["response"]["timeline_action"] == "apply"
    assert [item for item in turn["events"] if item["type"] == "business_result"] == [effect]


@pytest.mark.parametrize("field,value", [("answer", "字幕529"), ("tool_results", [{"type": "tool_execution_end", "result": {"details": {"duration": 529}}}])])
def test_ordinary_content_529_is_not_provider_overload(field, value):
    from app.assistant.failures import _classify_output
    result = {"type": "creation_session_result", "owner": "pi-coding-agent-sdk", "protocol": 1, "answer": "", "tool_results": []}
    result[field] = value
    assert _classify_output(json.dumps(result)) != FAILURE_OVERLOADED


@pytest.mark.parametrize(("binding_status", "current_version", "owned_successor", "expected_status", "expected_fact"), [
    ("completed", "saved", True, "confirmed", "成片尚未更新"),
    ("completed", "render", True, "confirmed", "查看制作进度"),
    ("completed", "other", False, "stale", "先前版本"),
    ("stopped", "saved", True, "stopped", "本轮已停止"),
])
def test_saved_edit_history_describes_only_the_outcome_it_can_verify(
    monkeypatch, binding_status, current_version, owned_successor, expected_status, expected_fact,
):
    from types import SimpleNamespace
    from app.assistant_goal_continuation import GoalCandidate, GoalRequestResult, GoalResultProjection

    projection = GoalResultProjection(None, None)
    monkeypatch.setattr(projection, "edit_result_current", lambda *_: owned_successor)
    operation = SimpleNamespace(base_version_id="base", result_version_id="saved", proposal_id="proposal", id="edit")
    locator = {"request_id": "original", "phase": "apply", "status": "recorded"}
    context = GoalCandidate({"task_id": "task", "event_id": "event"}, {}, {"status": binding_status},
        None, SimpleNamespace(current_timeline_version_id=current_version), False)

    result = projection.request_projection(context, GoalRequestResult(locator, applied=operation), {"edit_request": locator})

    assert expected_fact in result.message
    assert all(term not in result.message for term in ("回执", "改绑", "已出片"))
    assert result.event["status"] == expected_status
    assert result.event["edit_request"] == result.response_patch["edit_request"] == locator
    assert result.event["result_version_id"] == "saved"


def test_execution_only_device_block_retains_definitive_preflight_facts():
    preparation = {"task_id": "task", "error": "host_budget_unavailable", "stage": "execution_preflight",
                   "submission_effect": "not_submitted"}
    action = event("start_creation_execution", {"kind": "execution_action_failed", "failure": preparation}, failed=True)

    with pytest.raises(AssistantUnavailable) as blocked:
        project_business_result(completion(action, answer="成片已经完成"))

    assert blocked.value.business_failure == preparation
    assert "制作请求未提交" in str(blocked.value)
    assert "成片已经完成" not in str(blocked.value)


def _device_refusal_result(task_id, scenario):
    failure = {"task_id": task_id, "error": "host_budget_unavailable", "stage": "execution_preflight",
               "submission_effect": "not_submitted"}
    refused = event("start_creation_execution", {"kind": "execution_action_failed", "failure": failure}, failed=True)
    refused["toolCallId"] = "render"
    result = {**completion(refused, answer=""),
              "type": "creation_session_result", "protocol": 1, "owner": "pi-coding-agent-sdk"}
    trace = [{"type": "tool_start", "tool_call_id": "render", "tool_name": "start_creation_execution"},
             {"type": "tool_end", "tool_call_id": "render", "tool_name": "start_creation_execution"}]
    if scenario == "incomplete_call":
        trace.append({"type": "tool_start", "tool_call_id": "write", "tool_name": "observe_task_output"})
    if scenario == "unknown":
        unknown = event("observe_task_output", {"failure": {"submission_effect": "unknown"}}, failed=True)
        unknown["toolCallId"] = "write"
        result["tool_results"].append(unknown)
        trace.extend({"type": kind, "tool_call_id": "write", "tool_name": "observe_task_output"}
                     for kind in ("tool_start", "tool_end"))
    if scenario == "model_disconnected":
        result["failure"] = "provider response stopped before completion"
    result["trace_events"] = [*trace, {"type": "agent_settled"}]
    with pytest.raises(AssistantUnavailable) as caught:
        read_sdk_result(json.dumps(result))
    return caught.value


@pytest.mark.parametrize("scenario", ["incomplete_call", "unknown", "model_disconnected"])
def test_device_refusal_does_not_certify_a_round_with_other_unsettled_work(scenario):
    refusal = _device_refusal_result("task", scenario)
    assert refusal.business_failure["submission_effect"] == "not_submitted"
    assert not refusal.settled_device_refusal


@pytest.mark.parametrize("boundary", [
    "confirmed_refusal", "accepted", "revoked", "new_input", "stopped", "later_version", "different_request",
])
def test_settlement_only_waits_for_the_current_saved_edit_with_no_admitted_render(
    metadata_http_state, monkeypatch, boundary,
):
    from types import SimpleNamespace
    from app.assistant.execution_binding import execution_locator_id
    from app.creation.contracts import JobRun, TaskEvent

    state = metadata_http_state
    authorization_still_valid = True
    conversations = ConversationRepository(state.repo.database_path,
        task_goal_input_authorized=lambda _goal, *, connection: authorization_still_valid)
    monkeypatch.setattr(main, "conversation_repo", conversations)
    monkeypatch.setattr(main, "_goal_service", lambda: SimpleNamespace(register_turn=lambda *_: None))
    monkeypatch.setattr(main, "_wake_assistant_continuations", lambda: None)
    turn = source_turn(state, conversations)
    request_id = str(uuid4())
    response = state.client.post(state.url + "/edits/exact", json={
        "operation_type": "UpdateSubtitleCue", "cue_id": "cue", "text": "已保存的字幕",
        "request_id": request_id, "assistant_turn_id": turn["id"],
        "expected_timeline_version_id": state.base.id, "expected_timeline_sequence": state.base.sequence})
    assert response.status_code == 200, response.text
    details = {"kind": "edit_applied", "task_id": state.task.id, "request_id": request_id, "phase": "apply",
               "query_url": state.url + f"/assistant/edit-requests/{request_id}?phase=apply"}
    request = Request({"type": "http", "headers": [(b"x-local-member-token", state.token.encode())]})
    payload = main.CreationTaskAssistantTurnRequest(conversation_id=turn["conversation_id"],
        message="修改字幕并更新成片", client_request_id=uuid4(), expected_draft_version=1, context_stage="montage")
    root_response = main._task_turn_http_adapter().finish(state.task.id, request, payload, turn["id"],
        "修改已保存，本次制作尚未开始。", {**details, "awaiting_device_for_edit": True}, "montage")
    edit = root_response.edit_request.result["operation"]
    timeline = state.repo.timeline_records.get_timeline_version("ws", edit["result_version_id"])
    root_goal = conversations.register_task_goal(turn["id"])
    assert root_goal["awaiting_device_for_edit"] == timeline.id
    confirmed = {"type": "business_result", "event_id": str(uuid4()), "task_id": state.task.id,
                 "phase": "apply", "status": "confirmed", "operation_id": edit["id"],
                 "proposal_id": edit["proposal_id"], "base_version_id": edit["base_version_id"],
                 "result_version_id": timeline.id}
    if boundary == "different_request":
        confirmed["request_id"] = str(uuid4())
    member = state.members.resolve_member(state.token).member_id
    scope = (turn["id"], turn["conversation_id"], "ws")
    assert conversations.project_business_result(turn["id"], "ws", member, confirmed, response_patch={}, message="")
    candidate = conversations.goal_event_candidates()[0]
    version = {"timeline_version_id": timeline.id, "timeline_sequence": timeline.sequence}
    claim = conversations.claim_goal_event(candidate, version, max_rounds=3)
    assert claim is not None
    refusal = _device_refusal_result(state.task.id, boundary)
    assert refusal.settled_device_refusal
    child_result = {"kind": "failure", "business_failure": refusal.business_failure, "settled_device_refusal": True}
    if boundary == "accepted":
        job = state.repo.job_records.create_job_run(JobRun("already-accepted-job", "ws", state.task.id,
            "creation_execution", "accepted-request", "a" * 64))
        state.repo.execution_records.append_task_event(TaskEvent(execution_locator_id(claim["turn_id"]),
            "ws", state.task.id, job.id, "assistant_execution_located", {}))
    if boundary == "revoked":
        authorization_still_valid = False
    if boundary == "later_version":
        state.repo.timeline_records.create_timeline_version(replace(timeline, id="newer-version",
            parent_version_id=timeline.id, sequence=timeline.sequence + 1))
    conversations.finish_turn(claim["turn_id"], "stopped" if boundary == "stopped" else "failed",
        result=child_result)
    if boundary == "new_input":
        chat = conversations.get(turn["conversation_id"], "ws", member)
        draft = conversations.save_draft(chat["id"], "ws", member, "只查看字幕", chat["draft_version"])
        conversations.create_turn_idempotent(chat["id"], "ws", member, draft["draft_text"],
            str(uuid4()), draft["draft_version"], {"kind": "task", "task_id": state.task.id,
                                                  "stage": "montage", "target_snapshot": version})
    settled = conversations.settle_goal_round(claim)
    original = conversations.get_turn(turn["id"])
    assert original["result"]["response"]["edit_request"]["request_id"] == request_id
    assert [e for e in original["events"] if e["type"] == "business_result"] == [confirmed]
    assert conversations.get_turn(claim["turn_id"])["result"] == child_result
    if boundary != "confirmed_refusal":
        assert settled is None or settled["waiting_reason"] != "await_explicit_render_after_device_refusal"
        return

    cold = ConversationRepository(conversations.database_path)
    assert settled == cold.get_task_goal(turn["id"])
    assert settled["waiting_reason"] == "await_explicit_render_after_device_refusal"
    assert settled["current_turn_id"] == turn["id"]
    assert settled["round_count"] == 1 and settled["handled_event_ids"] == [confirmed["event_id"]]
    assert cold.goal_event_candidates() == [] and cold.claim_goal_event(candidate, version, max_rounds=3) is None
    assert not cold.stop_edit_device_wait(*scope, "different-member")
    assert cold.stop_edit_device_wait(*scope, member)
    assert cold.get_task_goal(turn["id"])["waiting_reason"] == "user_stopped"
    assert cold.settle_goal_round(claim) is None
