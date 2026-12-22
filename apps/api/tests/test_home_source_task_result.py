"""Home SSE, original request replay and source adoption with a controlled SDK reply."""
from dataclasses import replace
from datetime import datetime, timezone
import json
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

import app.main as main
from app.assistant.projection import _PiStreamProjector
from app.assistant.result_projection import project_business_result, read_sdk_result
from app.conversation_repository import ConversationRepository
from app.materials.contracts import MaterialAsset
from test_creation_request_api import client_state as client_state


@pytest.mark.parametrize("outcome", ["not_submitted", "retry_created", "response_lost", "direct_delivery", "unverified"])
def test_home_reports_the_source_owners_outcome_across_stream_reopen_and_replay(client_state, tmp_path, monkeypatch, outcome):
    direct = outcome in {"direct_delivery", "unverified"}
    state = client_state
    repo = state.repository
    settings = replace(main.settings, database_path=str(repo.database_path))
    monkeypatch.setattr(main, "settings", settings)
    monkeypatch.setattr(main, "current_workspace_id", lambda _: "local")
    monkeypatch.setattr(main, "_workspace_settings_for", lambda _: settings)
    monkeypatch.setattr(main, "_goal_continuation_service", None)
    monkeypatch.setattr(main, "_wake_assistant_continuations", lambda: None)
    client = TestClient(main.app, headers=state.alice)
    member = state.member.member_id
    message = "把这段活动原片剪成竖屏回顾，留点现场原声，剪好直接导出。"
    chat = state.conversations.create("local", member, "home", "home")
    draft = state.conversations.save_draft(chat["id"], "local", member, message, 0)
    original = {"conversation_id": chat["id"], "client_request_id": str(uuid4()),
                "message": message, "expected_draft_version": draft["draft_version"]}
    request_id = str(uuid4())
    reason = "自动缩短只能用于静音镜头，最早结束点须在原建议内并至少保留一帧。"
    model_reply = "" if direct else "已提交任务，等待人工确认导出。"
    calls = []
    submitted = []
    if outcome != "not_submitted":
        library = tmp_path / "library"
        library.mkdir(exist_ok=True)
        path = library / "source.mp4"
        path.write_bytes(b"source metadata fixture")
        stat = path.stat()
        asset = repo._save_asset(MaterialAsset("clip", "local", path.name, str(path), stat.st_size,
            datetime.fromtimestamp(stat.st_mtime, timezone.utc), duration_seconds=4,
            owner_user_id=member, analysis_status="ready"))
        reference = repo.workspace_media_reference_for_asset("local", asset.id)
        with repo._connect() as conn:
            repo._claim_workspace_media_reference(conn, workspace_id="local", reference=reference)

    def run_model(_settings, *, turn_id, on_event, **_):
        calls.append(turn_id)
        projector = _PiStreamProjector()
        tool_results = []

        def emit(event):
            if event["type"] == "tool_execution_end":
                tool_results.append(event)
            public = projector.project(json.dumps(event))
            if public is not None:
                on_event(public)

        def tool(name, details, *, failed):
            call = str(uuid4())
            emit({"type": "tool_execution_start", "toolCallId": call, "toolName": name})
            emit({"type": "tool_execution_end", "toolCallId": call, "toolName": name, "isError": failed,
                  "result": {"details": {"invocation_input_id": turn_id, **details}}})

        if not direct:
            tool("create_evidence_source_task", {"failure": {"request_id": request_id, "error": "source_duration_mismatch",
                 "stage": "source_creation", "submission_effect": "not_submitted", "reason": reason}}, failed=True)
        if outcome != "not_submitted":
            saved = client.post("/api/source-tasks", params={"assistant_turn_id": turn_id}, json={
                "request_id": request_id, "name": "活动回顾", "asset_id": asset.id, "aspect_ratio": "9:16",
                "expected_asset_updated_at": asset.updated_at.isoformat(), "source_start_seconds": 0,
                "source_end_seconds": 4, "preserve_audio": True,
                **({"delivery_intent": "render_adopted"} if direct else {})})
            submitted.append(saved)
            if direct:
                receipt = saved.json()
                if outcome == "unverified":
                    receipt["request_id"] = str(uuid4())
                tool("create_source_task", {"kind":"source_task_created", "receipt":receipt}, failed=False)
                tool_results[-1]["result"]["terminate"] = True
            elif outcome == "retry_created":
                tool("create_source_task", {"kind": "source_task_created", "receipt": saved.json()}, failed=False)
            else:
                tool("create_source_task", {"failure": {"request_id": request_id, "submission_effect": "unknown",
                     "reason": "创建请求的响应已中断。"}}, failed=True)
        if not direct:
            emit({"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": model_reply}})
            emit({"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": model_reply}]}})
        return read_sdk_result(json.dumps({"type": "creation_session_result", "owner": "pi-coding-agent-sdk",
            "protocol": 1, "status": "settled", "input_id": turn_id, "answer": model_reply, "tool_results": tool_results,
            "usage_status": "known", "provider_usage": {"input": 25, "output": 10}}), "plan_preview")

    monkeypatch.setattr(main, "run_plan_turn", run_model)
    stream = client.post("/api/assistant/plan/turn", json=original, headers={"Accept": "text/event-stream"})
    for response in submitted:
        assert response.status_code == 201, response.text
    assert stream.status_code == 200
    events = [json.loads(line[6:]) for line in stream.text.splitlines() if line.startswith("data: ")]
    if not direct:
        assert model_reply not in stream.text
        assert any(event.get("failure", {}).get("reason") == reason for event in events)

    monkeypatch.setattr(main, "conversation_repo", ConversationRepository(repo.database_path))
    history = client.get(f"/api/assistant/conversations/{chat['id']}").json()
    turn = next(item for item in history["turns"] if item["id"] == calls[0])
    replay = client.post("/api/assistant/plan/turn", json=original)
    assert calls == [turn["id"]]
    if not direct:
        assert model_reply not in json.dumps(turn, ensure_ascii=False)
    assert turn["result"]["provider_usage"] == {"input": 25, "output": 10}
    with repo._connect() as conn:
        assert conn.execute("SELECT count(*) FROM job_runs").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM creation_tasks").fetchone()[0] == (outcome != "not_submitted")
    if outcome == "unverified":
        assert events[-1]["type"] == "error" and events[-1]["status"] == replay.status_code == 503
        assert turn["status"] == "failed" and "待核实" in turn["assistant_text"]
    elif outcome == "not_submitted":
        assert events[-1]["type"] == "error" and events[-1]["status"] == replay.status_code == 409
        assert events[-1]["message"] == replay.json()["detail"] == turn["assistant_text"]
        assert "未提交" in turn["assistant_text"] and reason in turn["assistant_text"]
        assert turn["status"] == "failed" and turn["result"]["submission_effect"] == "not_submitted"
        assert turn["result"]["request_id"] == request_id
    else:
        assert events[-1]["type"] == "result" and replay.status_code == 200
        assert events[-1]["result"]["reply"] == replay.json()["reply"] == turn["assistant_text"]
        assert turn["status"] == "completed" and "已保存" in turn["assistant_text"]
        assert client.get(f"/api/source-tasks/{request_id}").json()["status"] == "created"


def test_unresolved_write_and_steered_input_keep_separate_outcomes():
    projector = _PiStreamProjector()
    original, following, request_id = (str(uuid4()) for _ in range(3))
    calls = []
    for effect in ("unknown", "not_submitted"):
        event = {"type": "tool_execution_end", "toolName": "create_source_task", "isError": True,
                 "result": {"details": {"invocation_input_id": original, "failure": {
                     "submission_effect": effect, "request_id": request_id}}}}
        calls.append(event)
        assert projector.project(json.dumps(event))["ok"] is False
    calls.append({"type": "tool_execution_end", "toolName": "read_source_task", "isError": False,
                  "result": {"details": {"invocation_input_id": original, "request_id": request_id, "status": "not_found"}}})
    settled = {"status": "settled", "answer": "已提交。", "tool_results": calls}
    reply, attempt = project_business_result({**settled, "input_id": original}, "plan_preview")
    assert "待核实" in reply and attempt["failure"]["submission_effect"] == "unknown"
    assert attempt["failure"]["request_id"] == request_id

    projector.consume_input(following)
    projector.project(json.dumps(calls[0]))  # A late failure belongs to the original input.
    text = "当前问题只需介绍素材。"
    assert projector.project(json.dumps({"type": "message_update", "assistantMessageEvent": {
        "type": "text_delta", "delta": text}}))["delta"] == text
    assert project_business_result({**settled, "answer": text, "input_id": following}, "plan_preview") == (text, None)
