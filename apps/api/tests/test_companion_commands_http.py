"""Product FastAPI routes with signed accounts, isolated SQLite and a controlled model."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import jwt
import pytest

import app.main as main
from app.assistant.failures import AssistantUnavailable
from app.assistant.inputs import AssistantInputTurnEnded
from app.conversation_repository import ConversationRepository
from app.creation import execution_control
from app.creation.contracts import CreationTask, JobRun, TimelineVersion
from app.creation.task_authorization import TaskAuthorizationUseCase
from app.creation_execution import CreationExecution, CreationExecutionActor
from app.production import ProductionRepository
from test_companion_identity_http import DEVICE, OTHER, USER, WORKSPACE, linked as linked
from test_creation_execution import _qualify_start_voice, _seed
from test_reply_script_transfer import make_plan


CONTEXT = "/api/companion/command-context"
COMMANDS = "/api/companion/commands"
HISTORY = "/api/companion/conversation"
INSTRUCTION = "请查看当前创作进度"
REPLY = "可以在作品中查看当前进度。"


@pytest.fixture
def commands(linked, tmp_path, monkeypatch):
    path = tmp_path / "studio.sqlite3"
    linked.production = ProductionRepository(path, tmp_path / "library")
    linked.conversations = ConversationRepository(path)
    linked.model_calls = []

    def model(_settings, **arguments):
        linked.model_calls.append(arguments)
        return REPLY, None

    monkeypatch.setattr(main, "production_repo", linked.production)
    monkeypatch.setattr(main, "conversation_repo", linked.conversations)
    monkeypatch.setattr(main, "_workspace_settings_for", lambda _workspace_id: linked.settings)
    monkeypatch.setattr(main, "_ordinary_native_handler", lambda actor, binding: None)
    monkeypatch.setattr(main, "run_plan_turn", model)
    monkeypatch.setattr(main, "run_task_turn", model)
    return linked


def context(state, task_id=None):
    response = state.client.post(CONTEXT, json={"task_id": task_id})
    assert response.status_code == 200, response.text
    return response.json()


def submission(data, message=INSTRUCTION):
    return {**data, "client_request_id": str(uuid4()), "message": message}


def read_url(payload):
    return f"{COMMANDS}/{payload['conversation_id']}/{payload['client_request_id']}"


def register_task(state, owner=USER, *, task_id="task"):
    plan = replace(make_plan(task_id + "-plan"), workspace_id=WORKSPACE, creation_task_id=None)
    task = CreationTask(id=task_id, workspace_id=WORKSPACE, plan_id=plan.id, name="测试作品", scenario="test")
    state.production.plan_confirmation.confirm_creation_plan(plan, task, verified_owner_user_id=owner)
    return task


SETTLED_TEXT = ["agent_start", "turn_start", "turn_end", "agent_end", "agent_settled"]


def runtime_receipt(events=SETTLED_TEXT):
    return {"kind": "runtime_receipt", "trace_events": [
        {"step": i, "type": kind} for i, kind in enumerate(events, 1)
    ]}


def understanding_runtime(*, tool_status="succeeded", write_status=None, model_boundaries=True):
    # Shape recorded by agent_runtime/result.mjs for the real classification tool.
    model = ([{"type": "model_start", "status": "running"}, {"type": "model_end", "status": "completed"}]
             if model_boundaries else [])
    tool = {"tool_name": "record_input_understanding", "tool_call_id": "classify-original"}
    events = [
        {"type": "agent_start", "status": "running"},
        {"type": "turn_start"}, *model,
        {"type": "tool_start", **tool}, {"type": "tool_end", "status": tool_status, **tool},
        {"type": "turn_end"}, {"type": "turn_start"}, *model,
    ]
    if write_status:
        write = {"tool_name": "start_creation_execution", "tool_call_id": "later-write"}
        events += [{"type": "tool_start", **write}, {"type": "tool_end", "status": write_status, **write}]
    events += [{"type": name} for name in ("turn_end", "agent_end", "agent_settled")]
    return {"kind": "runtime_receipt", "trace_events": [
        {"step": i, **event} for i, event in enumerate(events, 1)
    ]}


def multi_read_runtime(case="complete"):
    def tool(name, call_id, status="succeeded"):
        identity = {"tool_name": name, "tool_call_id": call_id}
        return {"type": "tool_start", **identity}, {"type": "tool_end", "status": status, **identity}

    task, task_done = tool("read_current_task", "task")
    objects, objects_done = tool("read_task_object", "objects")
    extra_tools = {
        "classified": tool("record_input_understanding", "classification"),
        "unlisted_read": tool("read_unverified", "unverified"),
        "unknown_write": tool("start_creation_execution", "write", "unknown"),
        "unsafe_nested": ({"type": "nested_tool", "tool_name": "start_creation_execution",
                           "tool_call_id": "nested-write", "status": "succeeded"},),
    }
    events = [
        {"type": "agent_start", "status": "running"}, {"type": "turn_start"},
        {"type": "model_start", "status": "running"}, {"type": "model_end", "status": "completed"},
        task, objects, objects_done, task_done,
        {"type": "turn_end"}, {"type": "turn_start"},
        *tool("read_execution_capabilities", "capabilities"),
        *extra_tools.get(case, ()), {"type": "turn_end"},
    ]
    if case == "wrong_tool_receipt":
        objects_done["tool_call_id"] = "stale"
    if case != "missing_answer_round":
        events += [{"type": "turn_start"}, {"type": "turn_end"}]
    events += [{"type": "agent_end"}, {"type": "agent_settled"}]
    return {"kind": "runtime_receipt", "trace_events": [
        {"step": i, **event} for i, event in enumerate(events, 1)
    ]}


def classify_original(commands, monkeypatch, payload, turn_id, kind, *, check_other_member=False):
    actors = {CreationExecutionActor.account(WORKSPACE, DEVICE, member) for member in (USER, OTHER)}
    url = f"/api/creation-tasks/{payload['task_id']}/assistant/input-understanding"
    input_data = {"assistant_turn_id": turn_id, "input_id": turn_id,
                  "kind": kind, "summary": "只核对当前作品", "target_refs": []}
    with monkeypatch.context() as test:
        test.setattr(main, "_verify_creation_identity",
                     lambda current: "ready" if current in actors else "unauthorized")
        if check_other_member:
            token = jwt.encode(
                {"sub": OTHER, "iss": commands.settings.supabase_jwt_issuer_resolved,
                 "aud": commands.settings.supabase_jwt_audience, "exp": datetime.now(UTC) + timedelta(hours=1)},
                commands.private, algorithm="RS256", headers={"kid": "k1"},
            )
            before = commands.conversations.get_turn(turn_id)["events"]
            with monkeypatch.context() as other_member:
                other_member.setattr(commands, "permit", [{
                    "device_id": DEVICE, "workspace_id": WORKSPACE, "member_id": OTHER, "role": "member",
                }])
                denied = commands.client.post(url, headers={"Authorization": f"Bearer {token}"},
                                              json={**input_data, "member_id": USER})
            assert denied.status_code == 409, denied.text
            assert denied.json()["detail"] == "类型化编辑不属于当前有效助手轮次"
            assert commands.conversations.get_turn(turn_id)["events"] == before
        response = commands.client.post(url, json=input_data)
    assert response.status_code == 200, response.text
    receipt = response.json()
    assert receipt["input_id"] is None and receipt["business_effect"] is None


def text_only_turns(commands, turn_id):
    day = commands.conversations.get_turn(turn_id)["created_at"][:10]
    response = commands.client.get("/api/assistant/usage", params={
        "start": day, "end": day, "group_by": "task", "failure_reason": "reply_only",
    })
    assert response.status_code == 200, response.text
    return response.json()["details"]


@pytest.mark.parametrize("events, marked", [
    (SETTLED_TEXT, True),
    (["agent_start", "turn_start", "tool_start", "turn_end", "agent_end", "agent_settled"], False),
    (["agent_start", "turn_start", "turn_end", "agent_end"], False),
    (["agent_start", "turn_end", "agent_settled"], False),
])
def test_task_reply_only_requires_complete_runtime_and_survives_readback(commands, monkeypatch, events, marked):
    task = register_task(commands)
    payload = submission(context(commands, task.id), "开始剪辑视频")
    answer = "正在为您导出当前时间线成片。"

    def model(_settings, **arguments):
        commands.model_calls.append(arguments)
        return answer, runtime_receipt(events)

    monkeypatch.setattr(main, "run_task_turn", model)
    response = commands.client.post(COMMANDS, json=payload)
    assert response.status_code == 200, response.text
    result = response.json()
    saved = commands.conversations.get_turn(result["turn_id"])
    history = commands.client.get(HISTORY, params={"task_id": task.id}).json()["turns"]
    assert commands.client.get(read_url(payload)).json() == result
    assert len(history) == 1 and history[0]["turn_id"] == result["turn_id"]
    assert result["reply"] == history[0]["reply"] == answer
    desktop = commands.client.get(f"/api/assistant/conversations/{payload['conversation_id']}").json()
    assert desktop["turns"][0]["id"] == result["turn_id"]
    commands.conversations.record_model_attempt(WORKSPACE, USER, payload["conversation_id"], result["turn_id"], {
        "id": f'{result["turn_id"]}:1', "status": "succeeded", "model": "example-model",
        "provider_usage": {"totalTokens": 97},
    })
    details = text_only_turns(commands, result["turn_id"])
    assert [row["turn_id"] for row in details] == ([result["turn_id"]] if marked else [])
    if marked:
        assert details[0]["diagnostic_reasons"] == ["reply_only"]
        assert details[0]["task"] == task.id and details[0]["turn_status"] == "completed"
        assert details[0]["status"] == "succeeded" and details[0]["provider_usage"] == {"totalTokens": 97}
        assert answer not in str(details)
    for record in (saved["result"], result, history[0], desktop["turns"][0]["result"]):
        if marked:
            assert record["reply_only"] is True
        else:
            assert "reply_only" not in record
    assert len(commands.model_calls) == 1


@pytest.mark.parametrize("classification, tool_status, write_status, marked", [
    ("query", "succeeded", None, True),
    ("clarification", "succeeded", None, True),
    (None, "succeeded", None, False),
    ("candidate", "succeeded", None, False),
    ("query", "failed", None, False),
    ("query", "succeeded", "unknown", False),
])
def test_companion_classified_text_reply_requires_same_input_and_no_write(
        commands, monkeypatch, classification, tool_status, write_status, marked):
    task = register_task(commands)
    payload = submission(context(commands, task.id), "当前作品多长？")
    answer = "我已开始剪辑。" if classification == "query" else "你问的是成片还是原始素材？"

    def model(_settings, **arguments):
        if classification:
            classify_original(commands, monkeypatch, payload, arguments["turn_id"], classification,
                              check_other_member=classification == "query" and marked)
        return answer, understanding_runtime(tool_status=tool_status, write_status=write_status,
                                             model_boundaries=classification != "clarification")

    monkeypatch.setattr(main, "run_task_turn", model)
    response = commands.client.post(COMMANDS, json=payload)
    assert response.status_code == 200, response.text
    posted = response.json()
    history, = commands.client.get(HISTORY, params={"task_id": task.id}).json()["turns"]
    assert commands.client.get(read_url(payload)).json() == posted
    assert history["turn_id"] == posted["turn_id"]
    for record in (posted, history):
        assert record["reply"] == answer
        if marked:
            assert record["reply_only"] is True
        else:
            assert "reply_only" not in record


@pytest.mark.parametrize("case, marked", [
    ("complete", True), ("classified", True),
    ("unknown_write", False), ("unlisted_read", False), ("unsafe_nested", False),
    ("wrong_tool_receipt", False), ("missing_answer_round", False),
])
def test_multi_read_reply_only_requires_all_tool_rounds_to_settle(commands, monkeypatch, case, marked):
    task = register_task(commands)
    payload = submission(context(commands, task.id), "这件作品现在有什么内容？")
    answer = "我已开始剪辑。"

    def model(_settings, **arguments):
        if case == "classified":
            classify_original(commands, monkeypatch, payload, arguments["turn_id"], "query")
        return answer, multi_read_runtime(case)

    monkeypatch.setattr(main, "run_task_turn", model)
    response = commands.client.post(COMMANDS, json=payload)
    assert response.status_code == 200, response.text
    posted = response.json()
    history, = commands.client.get(HISTORY, params={"task_id": task.id}).json()["turns"]
    assert commands.client.get(read_url(payload)).json() == posted
    assert history["turn_id"] == posted["turn_id"]
    for record in (posted, history):
        assert record["reply"] == answer
        if marked:
            assert record["reply_only"] is True
        else:
            assert "reply_only" not in record


@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize("locator_only", [False, True])
@pytest.mark.parametrize("classification", [None, "query", "read-only"])
def test_execution_recorded_around_completion_supersedes_text_only(
        commands, monkeypatch, late, locator_only, classification):
    task = register_task(commands)
    # This race ends at the saved receipt. Never start background goal work for the test job.
    monkeypatch.setattr(main, "_goal_continuation_service", None)
    monkeypatch.setattr(main, "_wake_assistant_continuations", lambda: None)
    monkeypatch.setattr(main, "_bind_goal_business_scope", lambda request, goal: None)
    payload = submission(context(commands, task.id), "开始剪辑视频")
    receipt = {"task_id": task.id, "job": {"id": "execution:race", "task_id": task.id, "status": "queued"}}
    repo = commands.conversations
    finish = repo.finish_turn

    def confirmed(turn_id):
        if locator_only:
            job = commands.production.job_records.create_job_run(
                JobRun("execution:race", WORKSPACE, task.id, "creation_task_execution", "race", "input")
            )
            commands.production.creation_execution_jobs.bind_creation_execution_source(job, {
                "action": "start", "workspace_id": WORKSPACE, "member_id": USER, "task_id": task.id,
                "conversation_id": payload["conversation_id"], "assistant_turn_id": turn_id,
            })
        else:
            assert repo.record_task_execution(turn_id, WORKSPACE, USER, task.id, receipt)

    def finish_after_check(turn_id, status, assistant_text=None, result=None, **kw):
        assert result.get("reply_only") is True
        if not late:
            confirmed(turn_id)
        return finish(turn_id, status, assistant_text, result, **kw)

    def model(_settings, **arguments):
        if classification == "read-only":
            return REPLY, multi_read_runtime()
        if classification:
            classify_original(commands, monkeypatch, payload, arguments["turn_id"], classification)
            return REPLY, understanding_runtime()
        return REPLY, runtime_receipt()

    monkeypatch.setattr(main, "run_task_turn", model)
    monkeypatch.setattr(repo, "finish_turn", finish_after_check)
    sent = commands.client.post(COMMANDS, json=payload).json()
    if late:
        assert sent["reply_only"] is True
        confirmed(sent["turn_id"])
    else:
        assert "reply_only" not in sent
    saved = ConversationRepository(repo.database_path).get_turn(sent["turn_id"])["result"]
    if not locator_only:
        assert saved["response"]["execution_status"] == receipt
    assert "reply_only" not in saved
    assert text_only_turns(commands, sent["turn_id"]) == []
    original = commands.client.get(read_url(payload)).json()
    history, = commands.client.get(HISTORY, params={"task_id": task.id}).json()["turns"]
    for record in (original, history):
        assert "reply_only" not in record


def test_home_command_consumes_empty_draft_once_and_recovers_after_reopen(commands, monkeypatch):
    home = context(commands)
    assert home == {
        "task_id": None, "conversation_id": home["conversation_id"], "expected_draft_version": 0,
        "expected_reference_version": 0, "expected_timeline_version_id": None, "expected_timeline_sequence": None,
    }
    assert context(commands) == home
    payload = submission(home, "  " + INSTRUCTION + "  ")
    response = commands.client.post(COMMANDS, json=payload)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result == {"task_id": None, "conversation_id": home["conversation_id"],
                      "client_request_id": payload["client_request_id"], "turn_id": result["turn_id"],
                      "status": "completed", "reply": REPLY}
    original = commands.conversations.get_request_receipt(
        payload["client_request_id"], home["conversation_id"], WORKSPACE, USER,
    )
    assert original["request_context"]["companion_device_id"] == DEVICE
    assert original["user_message"] == INSTRUCTION
    assert len(commands.model_calls) == 1
    assert commands.model_calls[0]["selected_references"] == []
    assert commands.conversations.get(home["conversation_id"], WORKSPACE, USER)["draft_version"] == 1

    reopened = ConversationRepository(commands.conversations.database_path)
    monkeypatch.setattr(main, "conversation_repo", reopened)
    reopened.save_draft(home["conversation_id"], WORKSPACE, USER, "稍后继续这份电脑草稿", 1)
    assert commands.client.get(read_url(payload)).json() == result
    assert commands.client.post(COMMANDS, json=payload).json() == result
    assert commands.client.post(COMMANDS, json={**payload, "message": "这是另一条指令"}).status_code == 409
    assert commands.client.get(read_url(submission(home))).status_code == 404
    assert context_is_blocked(commands, None)
    assert reopened.get(home["conversation_id"], WORKSPACE, USER)["draft_text"] == "稍后继续这份电脑草稿"
    assert len(commands.model_calls) == 1


def new_home_request(result):
    return {"task_id": None, "new_home_from": {
        "conversation_id": result["conversation_id"], "last_turn_id": result["turn_id"],
    }}


def test_explicit_fresh_home_switches_once_without_sending_or_losing_old_receipts(commands):
    original = submission(context(commands))
    receipt = commands.client.post(COMMANDS, json=original).json()
    request = new_home_request(receipt)
    old = context(commands)
    with ThreadPoolExecutor(max_workers=2) as workers:
        responses = list(workers.map(lambda _: commands.client.post(CONTEXT, json=request), range(2)))
    assert sorted(response.status_code for response in responses) == [200, 409]
    fresh = next(response.json() for response in responses if response.status_code == 200)
    assert fresh == context(commands)
    assert fresh["conversation_id"] != old["conversation_id"]
    assert fresh["expected_draft_version"] == fresh["expected_reference_version"] == 0
    assert commands.client.get(HISTORY).json() == {
        "conversation_id": fresh["conversation_id"], "task_id": None, "turns": [],
    }
    repo = ConversationRepository(commands.conversations.database_path)
    assert len(repo.list_for_scope(WORKSPACE, USER, "home", "home")) == 2
    assert repo.get_current(WORKSPACE, USER, "home", "home")["id"] == fresh["conversation_id"]
    assert commands.client.post(COMMANDS, json=submission(old)).status_code == 409
    assert commands.client.get(read_url(original)).json() == receipt
    assert len(commands.model_calls) == 1
    assert commands.client.post(COMMANDS, json=submission(fresh)).status_code == 200
    assert len(commands.model_calls) == 2
    assert len(repo.list_turns(old["conversation_id"])) == len(repo.list_turns(fresh["conversation_id"])) == 1


def test_fresh_home_requires_the_same_idle_history_and_member(commands, monkeypatch):
    repo = commands.conversations
    first = commands.client.post(COMMANDS, json=submission(context(commands))).json()
    home = first["conversation_id"]
    other = repo.create(WORKSPACE, OTHER, "home", "home")
    repo.save_reference(home, WORKSPACE, USER, {"kind": "person", "profile_id": "profile",
                                               "version": "1", "label": "电脑固定引用"}, 0)
    assert commands.client.post(CONTEXT, json=new_home_request(first)).status_code == 409
    repo.save_reference(home, WORKSPACE, USER, None, 1)
    repo.save_draft(home, WORKSPACE, USER, "保留这句", 1)
    assert commands.client.post(CONTEXT, json=new_home_request(first)).status_code == 409
    assert repo.get_current(WORKSPACE, USER, "home", "home")["draft_text"] == "保留这句"
    repo.save_draft(home, WORKSPACE, USER, "", 2)

    entered, release = Event(), Event()
    running = {}

    def blocking_model(_settings, **arguments):
        commands.model_calls.append(arguments)
        running["turn_id"] = arguments["turn_id"]
        entered.set()
        assert release.wait(5)
        return REPLY, None

    monkeypatch.setattr(main, "run_plan_turn", blocking_model)
    pending = submission(context(commands))
    with ThreadPoolExecutor(max_workers=1) as pool:
        sent = pool.submit(lambda: commands.client.post(COMMANDS, json=pending))
        assert entered.wait(5)
        turn_id = running["turn_id"]
        current = repo.get(home, WORKSPACE, USER)
        draft = repo.save_draft(home, WORKSPACE, USER, "保留这句", current["draft_version"])
        item, created = repo.enqueue_input(
            home, WORKSPACE, USER, target_turn_id=turn_id, client_request_id=str(uuid4()),
            message="保留这句", mode="follow_up", expected_draft_version=draft["draft_version"],
            expected_reference_version=current["reference_version"], request_context={},
        )
        assert created and item["status"] == "accepted"
        assert repo.get_current(WORKSPACE, USER, "home", "home")["draft_text"] == ""
        release.set()
        response = sent.result(timeout=10)
    assert response.status_code == 200, response.text
    latest = response.json()
    assert latest["conversation_id"] == home and latest["turn_id"] == turn_id
    request = new_home_request(latest)

    current = repo.get(home, WORKSPACE, USER)
    late = repo.save_draft(home, WORKSPACE, USER, "迟到补充", current["draft_version"])
    with pytest.raises(AssistantInputTurnEnded):
        repo.enqueue_input(
            home, WORKSPACE, USER, target_turn_id=turn_id, client_request_id=str(uuid4()),
            message="迟到补充", mode="follow_up", expected_draft_version=late["draft_version"],
            expected_reference_version=late["reference_version"], request_context={},
        )
    assert repo.get_current(WORKSPACE, USER, "home", "home")["draft_text"] == "迟到补充"
    repo.save_draft(home, WORKSPACE, USER, "", late["draft_version"])

    assert commands.client.post(CONTEXT, json=request).status_code == 409
    assert repo.list_inputs(home, WORKSPACE, USER)[0]["status"] == "accepted"
    repo.transition_input(home, WORKSPACE, USER, item["input_id"], "withdrawn")
    assert repo.list_inputs(home, WORKSPACE, USER)[0]["status"] == "withdrawn"

    assert commands.client.post(CONTEXT, json=new_home_request(first)).status_code == 409
    assert commands.client.post(CONTEXT, json=new_home_request({**latest, "conversation_id": other["id"]})).status_code == 409
    assert commands.client.post(CONTEXT, json={**request, "task_id": register_task(commands).id}).status_code == 409
    assert repo.get_current(WORKSPACE, OTHER, "home", "home") == other
    assert len(repo.list_for_scope(WORKSPACE, USER, "home", "home")) == 1
    assert len(commands.model_calls) == 2


def context_is_blocked(state, task_id):
    rejected = state.client.post(CONTEXT, json={"task_id": task_id})
    return rejected.status_code == 409 and "先在电脑处理" in rejected.json()["detail"]["message"]


def test_editor_guard_is_checked_again_on_submit_but_never_hides_an_original_receipt(commands, tmp_path, monkeypatch):
    import json
    guard = tmp_path / "pending.json"
    monkeypatch.setattr(main.app.state, "desktop_pending_editors", guard)
    task = register_task(commands)
    assert commands.client.post(CONTEXT, json={"task_id": task.id}).status_code == 409
    guard.write_text("[]")
    payload = submission(context(commands, task.id))
    for contents in ("not-json", "null", json.dumps([[WORKSPACE, task.id, USER]])):
        guard.write_text(contents)
        for path, data in ((CONTEXT, {"task_id": task.id}), (COMMANDS, payload)):
            response = commands.client.post(path, json=data)
            assert response.status_code == 409
            assert response.json()["detail"]["error"] == "companion_command_conflict"
    assert not commands.model_calls
    assert commands.client.post(CONTEXT, json={"task_id": None}).status_code == 200
    guard.write_text(json.dumps([[WORKSPACE, task.id, OTHER], [WORKSPACE, "else", USER], ["other", task.id, USER]]))
    accepted = commands.client.post(COMMANDS, json=payload)
    assert accepted.status_code == 200
    guard.write_text(json.dumps([[WORKSPACE, task.id, USER]]))
    assert commands.client.post(COMMANDS, json=payload).json() == accepted.json()
    assert commands.client.get(read_url(payload)).json() == accepted.json()
    assert len(commands.model_calls) == 1


def test_task_command_keeps_original_target_and_cannot_cross_into_home_or_another_task(commands):
    task = register_task(commands)
    other = register_task(commands, task_id="another")
    version = TimelineVersion("v1", WORKSPACE, task.id, None, 1, {}, None)
    commands.production.timeline_records.create_timeline_version(version)
    selected = context(commands, task.id)
    assert (selected["expected_timeline_version_id"], selected["expected_timeline_sequence"]) == ("v1", 1)
    assert context(commands, other.id)["expected_timeline_sequence"] == 0
    payload = submission(selected)
    for wrong_target in (None, other.id):
        wrong = commands.client.post(COMMANDS, json={**payload, "task_id": wrong_target})
        assert wrong.status_code == 409
    assert commands.model_calls == []
    result = commands.client.post(COMMANDS, json=payload)
    assert result.status_code == 200, result.text
    assert result.json()["task_id"] == task.id and result.json()["status"] == "completed"
    assert commands.model_calls[0]["task_version"]["timeline_version_id"] == "v1"
    assert commands.model_calls[0]["selected_references"] == []

    commands.production.timeline_records.create_timeline_version(replace(version, id="v2", parent_version_id="v1", sequence=2))
    assert commands.client.get(read_url(payload)).json() == result.json()
    assert commands.client.post(COMMANDS, json=payload).json() == result.json()
    assert commands.client.post(COMMANDS, json={**payload, "expected_timeline_version_id": "v2",
                                                  "expected_timeline_sequence": 2}).status_code == 409
    assert len(commands.model_calls) == 1


@pytest.mark.parametrize("race", ["draft", "reference", "active_conversation", "timeline", "editor"])
def test_changes_between_preflight_and_consumption_are_left_intact(commands, monkeypatch, race, tmp_path):
    import json
    task = register_task(commands) if race in ("timeline", "editor") else None
    guard = tmp_path / "pending.json"
    guard.write_text("[]")
    monkeypatch.setattr(main.app.state, "desktop_pending_editors", guard)
    selected = context(commands, task.id if task else None)
    payload = submission(selected)
    repo = commands.conversations
    conversation_id = selected["conversation_id"]
    create_turn = repo.create_turn_idempotent

    def change_then_consume(*args, **kwargs):
        if race == "draft":
            # Even the same text in a newly saved desktop draft remains desktop-owned.
            repo.save_draft(conversation_id, WORKSPACE, USER, INSTRUCTION, 0)
        elif race == "editor":
            guard.write_text(json.dumps([[WORKSPACE, task.id, USER]]))
        elif race == "reference":
            repo.save_reference(conversation_id, WORKSPACE, USER, None, 0)
        elif race == "active_conversation":
            repo.create(WORKSPACE, USER, "home", "home")
        else:
            commands.production.timeline_records.create_timeline_version(
                TimelineVersion("new", WORKSPACE, task.id, None, 1, {}, None),
            )
        return create_turn(*args, **kwargs)

    monkeypatch.setattr(repo, "create_turn_idempotent", change_then_consume)
    response = commands.client.post(COMMANDS, json=payload)
    assert response.status_code == 409 and "先在电脑处理" in response.json()["detail"]["message"]
    assert repo.get(conversation_id, WORKSPACE, USER)["draft_text"] == (INSTRUCTION if race == "draft" else "")
    assert commands.client.get(read_url(payload)).status_code == 404
    assert repo.list_turns(conversation_id) == [] and commands.model_calls == []


def test_ordinary_desktop_send_keeps_its_saved_draft_contract_and_does_not_create_a_mobile_receipt(commands):
    selected = context(commands)
    conversation_id = selected["conversation_id"]
    repo = commands.conversations
    pinned = {"kind": "person", "profile_id": "profile", "version": "1", "label": "电脑固定引用"}
    repo.save_reference(conversation_id, WORKSPACE, USER, pinned, 0)
    assert context_is_blocked(commands, None)
    assert commands.client.post(COMMANDS, json=submission(selected)).status_code == 409
    assert repo.get(conversation_id, WORKSPACE, USER)["selected_reference"] is not None
    repo.save_reference(conversation_id, WORKSPACE, USER, None, 1)
    body = {"conversation_id": conversation_id, "client_request_id": str(uuid4()),
            "expected_draft_version": 0, "expected_reference_version": 2, "message": INSTRUCTION}
    assert commands.client.post("/api/assistant/plan/turn", json=body).status_code == 409
    repo.save_draft(conversation_id, WORKSPACE, USER, INSTRUCTION, 0)
    result = commands.client.post("/api/assistant/plan/turn", json={**body, "expected_draft_version": 1})
    assert result.status_code == 200, result.text
    assert commands.client.get(read_url(body)).status_code == 404
    assert commands.client.post(COMMANDS, json={**selected, **body, "expected_draft_version": 1}).status_code == 404
    assert len(commands.model_calls) == 1


def test_desktop_recovered_draft_is_not_a_phone_command_receipt(commands):
    selected = context(commands)
    payload = submission(selected)
    conversation_id = selected["conversation_id"]
    desktop = commands.client.post(f"/api/assistant/conversations/{conversation_id}/restore-unpersisted-turn", json={
        "client_request_id": payload["client_request_id"], "user_message": payload["message"],
        "expected_draft_version": selected["expected_draft_version"],
    })
    assert desktop.status_code == 200 and desktop.json()["status"] == "restored", desktop.text
    assert commands.client.get(read_url(payload)).status_code == 404
    assert commands.client.post(COMMANDS, json=payload).status_code == 404
    conversation = commands.conversations.get(conversation_id, WORKSPACE, USER)
    assert conversation["draft_text"] == payload["message"] and conversation["draft_version"] == 1
    assert commands.conversations.list_turns(conversation_id) == [] and commands.model_calls == []


def test_receipt_cannot_replay_on_a_different_formally_verified_device(commands, monkeypatch):
    payload = submission(context(commands))
    assert commands.client.post(COMMANDS, json=payload).status_code == 200
    different_device = str(uuid4())
    monkeypatch.setenv("DEVICE_ID", different_device)
    commands.permit = [{"device_id": different_device, "workspace_id": WORKSPACE, "member_id": USER, "role": "member"}]
    assert commands.client.get("/api/companion/session").json()["device_id"] == different_device
    assert commands.client.get(read_url(payload)).status_code == 404
    assert commands.client.post(COMMANDS, json=payload).status_code == 404
    assert len(commands.model_calls) == 1


def test_parallel_send_and_same_uuid_reads_during_original_turn(commands, monkeypatch):
    payload = submission(context(commands))
    model_entered, model_release = Event(), Event()

    def model(_settings, **arguments):
        commands.model_calls.append(arguments)
        model_entered.set()
        assert model_release.wait(5)
        return REPLY, None

    monkeypatch.setattr(main, "run_plan_turn", model)
    with ThreadPoolExecutor(max_workers=1) as worker:
        first = worker.submit(commands.client.post, COMMANDS, json=payload)
        try:
            assert model_entered.wait(5)
            current = commands.client.get(read_url(payload)).json()
            assert current["status"] == "running" and current["reply"] is None
            assert commands.client.post(COMMANDS, json=payload).json() == current
            assert commands.client.post(COMMANDS, json=submission(payload)).status_code == 409
            assert context_is_blocked(commands, None)
            assert commands.client.post(CONTEXT, json=new_home_request(current)).status_code == 409
        finally:
            model_release.set()
        result = first.result(timeout=5).json()
    assert result["status"] == "completed" and result["turn_id"] == current["turn_id"]
    assert len(commands.model_calls) == 1


def test_each_call_requires_current_member_and_device_and_does_not_leak_validation_input(commands):
    task = register_task(commands, OTHER)
    assert commands.client.post(CONTEXT, json={"task_id": task.id}).status_code == 404
    commands.production.task_records.set_creation_task_visibility(WORKSPACE, task.id, "shared")
    assert commands.client.post(CONTEXT, json={"task_id": task.id}).status_code == 403
    alien = commands.conversations.create(WORKSPACE, OTHER, "home", "home")
    mine = submission(context(commands))
    foreign = {**mine, "conversation_id": alien["id"]}
    assert commands.client.post(COMMANDS, json=foreign).status_code == 404
    assert commands.client.get(read_url(foreign)).status_code == 404
    invalid = commands.client.post(COMMANDS, json={**mine, "provider": "secret-value", "message": " x "})
    assert invalid.status_code == 422 and "secret-value" not in invalid.text and '"input"' not in invalid.text
    assert commands.model_calls == []
    assert commands.client.post(COMMANDS, json=mine).status_code == 200
    commands.permit = False
    assert commands.client.get(read_url(mine)).status_code == 403
    assert commands.client.post(COMMANDS, json=mine).status_code == 403
    assert commands.client.post(CONTEXT, json={"task_id": None}).status_code == 403
    commands.permit = True
    workspace = commands.client.headers.pop("X-Workspace-Id")
    assert commands.client.post(CONTEXT, json={"task_id": None}).status_code == 400
    commands.client.headers["X-Workspace-Id"] = workspace
    del commands.client.headers["Authorization"]
    assert commands.client.get(read_url(mine)).status_code == 401
    assert len(commands.model_calls) == 1


@pytest.mark.parametrize(("model_result", "status"), [("unsafe_reply", "completed"), ("failure", "failed")])
def test_phone_projection_only_returns_safe_user_reply(commands, monkeypatch, model_result, status):
    private = "API key: not-for-phone; /Volumes/private/my-file.mov"

    def model(_settings, **kwargs):
        if model_result == "failure":
            raise AssistantUnavailable(private)
        return private, None

    monkeypatch.setattr(main, "run_plan_turn", model)
    payload = submission(context(commands))
    reply = commands.client.post(COMMANDS, json=payload)
    assert reply.status_code == 200, reply.text
    assert reply.json()["status"] == status and reply.json()["reply"] is None
    assert "not-for-phone" not in reply.text and "my-file.mov" not in reply.text
    assert commands.client.get(read_url(payload)).json() == reply.json()


def test_desktop_and_phone_read_the_same_multi_turn_history_without_admitting_another_turn(commands):
    assert commands.client.get(HISTORY).json() == {"conversation_id": None, "task_id": None, "turns": []}
    assert commands.conversations.list_for_scope(WORKSPACE, USER, "home", "home") == []
    home = context(commands)
    conversation = home["conversation_id"]
    desktop_text = "先聊这个项目的目标"
    commands.conversations.save_draft(conversation, WORKSPACE, USER, desktop_text, 0)
    draft_view = commands.client.get(HISTORY).json()
    assert draft_view["conversation_id"] == conversation and draft_view["turns"] == []
    assert desktop_text not in str(draft_view)
    old_request = str(uuid4())
    desktop = commands.client.post("/api/assistant/plan/turn", json={
        "conversation_id": conversation, "client_request_id": old_request, "message": desktop_text,
        "expected_draft_version": 1, "expected_reference_version": 0,
    })
    assert desktop.status_code == 200, desktop.text
    follow = submission(context(commands), "照这个目标，先给我一个方案")
    assert follow["conversation_id"] == conversation
    mobile = commands.client.post(COMMANDS, json=follow)
    assert mobile.status_code == 200, mobile.text

    desktop_history = commands.client.get(f"/api/assistant/conversations/{conversation}").json()
    phone_history = commands.client.get(HISTORY).json()
    assert phone_history["conversation_id"] == conversation
    assert [turn["turn_id"] for turn in phone_history["turns"]] == [turn["id"] for turn in desktop_history["turns"]]
    assert [turn["message"] for turn in phone_history["turns"]] == [desktop_text, follow["message"]]
    assert [turn["client_request_id"] for turn in phone_history["turns"]] == [old_request, follow["client_request_id"]]
    assert all(turn["reply"] == REPLY and turn["task_id"] is None for turn in phone_history["turns"])
    assert all(call["conversation_id"] == conversation for call in commands.model_calls)
    assert len(commands.model_calls) == 2


def test_phone_history_omits_private_user_and_model_text_and_rechecks_device(commands, monkeypatch):
    text = "请使用这个路径/home/test/private/source.mp4"
    selected = context(commands)
    monkeypatch.setattr(main, "run_plan_turn", lambda *_args, **_kwargs: ("已找到 C:\\Private\\clip.mp4", None))
    sent = commands.client.post(COMMANDS, json=submission(selected, text))
    assert sent.status_code == 200, sent.text
    projected = commands.client.get(HISTORY).json()["turns"][0]
    assert projected["message"] is None and projected["reply"] is None
    assert "/home/test" not in str(projected) and "clip.mp4" not in str(projected)
    commands.permit = False
    assert commands.client.get(HISTORY).status_code == 403


@pytest.mark.parametrize("text,visible", [
    ("检查目录：/Volumes/qa-projection-only/clip.mp4", False),
    ("导出位置:/Volumes/qa-projection-only/clip.mp4", False),
    ("Path:/private/qa-projection-only/clip.mp4", False),
    ("请读取这个路径/home/test/private/source.mp4", False),
    ("文件在/共享素材/片头.mp4", False),
    ("文件在/共享 素材/片头 01.mp4", False),
    ("素材在/项目一/原始视频/镜头.mov", False),
    ("输出目录在/共享素材/已剪片段", False),
    # Unspaced Chinese triples are indistinguishable from a local directory.
    ("请核对片头/正片/片尾的衔接", False),
    ("请核对片头 / 正片 / 片尾的衔接", True),
    ("请检查开头/结尾，也核对 before/after 和 12/10", True),
    ("说明在 https://example.org/help/intro", True),
    ("公开说明 https://example.org/help/intro?lang=zh#preview", True),
    ("https://example.org/help?file=/Users/qa/clip.mp4", False),
    ("https://example.org/help?lang=zh#file=/共享素材/已剪片段", False),
    ("公开示例 https://example.org/影片/共享素材/片头.mp4", True),
    ("本机地址 https://localhost:8080/素材/片头.mp4", False),
    ("参考 https://example.org/help，文件在/共享素材/片头.mp4", False),
])
def test_phone_text_projection_checks_message_and_all_reply_routes(commands, monkeypatch, text, visible):
    monkeypatch.setattr(main, "run_plan_turn", lambda *_args, **_kwargs: (text, None))
    payload = submission(context(commands), text)
    sent = commands.client.post(COMMANDS, json=payload)
    assert sent.status_code == 200, sent.text
    expected = text if visible else None
    assert sent.json()["reply"] == expected
    assert commands.client.get(read_url(payload)).json()["reply"] == expected
    history = commands.client.get(HISTORY).json()["turns"]
    assert (history[0]["message"], history[0]["reply"]) == (expected, expected)


def test_home_history_projects_only_currently_visible_adopted_task(commands):
    payload = submission(context(commands))
    sent = commands.client.post(COMMANDS, json=payload).json()
    original_turn = sent["turn_id"]
    own = register_task(commands)
    external = register_task(commands, OTHER, task_id="external")
    repo = commands.conversations
    source = {
        "turn_id": original_turn, "conversation_id": payload["conversation_id"], "member_id": USER,
        "input_id": None, "message_digest": sha256(payload["message"].encode()).hexdigest(),
    }
    children = repo.register_creation_task_goals(
        original_turn, WORKSPACE, USER, {"request_id": "request", "window_id": "window", "source": source},
        [{"kind": "task", "task_id": task.id, "stage": task.stage,
          "target_snapshot": {"timeline_version_id": None, "timeline_sequence": 0}} for task in (own, external)],
    )
    assert len(children) == 2
    reason = "await_render_device_preparation"
    assert repo.update_goal_checkpoint(children[1], status="waiting_result", waiting_reason=reason)
    assert all("waiting_reason" not in row for row in commands.client.get(HISTORY).json()["turns"])
    assert repo.update_goal_checkpoint(children[0], status="waiting_result", waiting_reason=reason)
    before = commands.client.get(HISTORY).json()["turns"]
    assert [row.get("waiting_reason") for row in before] == [reason, None, None]
    assert [row["task_id"] for row in before] == [own.id, own.id, None]
    assert all(row["client_request_id"] is None for row in before[1:])
    assert [row.get("source_turn_id") for row in before] == [None, original_turn, None]
    candidate = next(item for item in repo.goal_event_candidates() if item["root"]["id"] == children[0])
    claim = repo.claim_goal_event(candidate, {"timeline_version_id": None, "timeline_sequence": 0}, max_rounds=6)
    repo.finish_turn(claim["turn_id"], "failed", result={"kind": "failure", "message": "未进入制作"})
    linked = commands.client.get(HISTORY).json()["turns"][-1]
    assert linked["turn_id"] == claim["turn_id"]
    assert linked["task_id"] == own.id and linked["source_turn_id"] == original_turn
    assert linked["client_request_id"] is None and linked["message"] is None
    commands.production.task_records.set_creation_task_visibility(WORKSPACE, external.id, "shared")
    after = commands.client.get(HISTORY).json()["turns"]
    assert [row["task_id"] for row in after] == [None, own.id, external.id, None]
    assert all("source_turn_id" not in row for row in after)
    assert all("waiting_reason" not in row for row in after)
    assert len(commands.model_calls) == 1


@pytest.mark.parametrize("lost_receipt", [False, True])
def test_phone_instruction_uses_the_existing_host_job_admission_and_desktop_readback(
    commands, monkeypatch, tmp_path, lost_receipt,
):
    root = tmp_path / "execution"
    root.mkdir()
    production, task_id, script_id, _ = _seed(root, workspace_id=WORKSPACE)
    digest = _qualify_start_voice(production, task_id, USER, workspace_id=WORKSPACE)
    conversations = ConversationRepository(production.database_path)
    monkeypatch.setattr(main, "production_repo", production)
    monkeypatch.setattr(main, "conversation_repo", conversations)
    monkeypatch.setattr(main, "settings", replace(commands.settings, database_path=str(production.database_path)))
    monkeypatch.setattr(main, "_goal_continuation_service", None)
    monkeypatch.setattr(main, "_wake_assistant_continuations", lambda: None)

    actor = CreationExecutionActor.account(WORKSPACE, DEVICE, USER)
    def verify(current):
        return "ready" if current == actor else "unauthorized"

    monkeypatch.setattr(main, "_verify_creation_identity", verify)
    dispatched = []
    permits = TaskAuthorizationUseCase(production, lambda identity: verify(CreationExecutionActor.from_event(WORKSPACE, identity)))
    owner = SimpleNamespace(task_authorizations=permits)
    runtime = SimpleNamespace(
        registrations={"creation_job": SimpleNamespace(owner=owner)},
        scheduler=object(), task_authorizations=permits, wake=lambda: None,
    )
    monkeypatch.setattr(main, "_creation_runtime", lambda: runtime)
    monkeypatch.setattr(main, "device_runtime", runtime)
    monkeypatch.setattr(execution_control, "submit_creation_stage",
                        lambda _execution, _scheduler, job, current_actor: dispatched.append((job.id, current_actor)))
    monkeypatch.setattr(main, "creation_execution", CreationExecution(
        production, run_montage_plan=lambda *_: pytest.fail("media must not execute"),
        run_render=lambda *_: pytest.fail("render must not execute"), render_is_valid=lambda *_: False,
    ))
    monkeypatch.setattr(main.CreationExecutionControl, "render_valid", lambda *_a, **_k: False)
    base = f"/api/creation-tasks/{task_id}"
    accepted = []

    def controlled_pi(_settings, **arguments):
        assert arguments["message"] == "开始剪辑视频" and arguments["task_id"] == task_id
        commands.model_calls.append(arguments)
        classify_original(commands, monkeypatch, {"task_id": task_id}, arguments["turn_id"],
                          "effective_modification")
        result = commands.client.post(base + "/execution/start", params={"assistant_turn_id": arguments["turn_id"]},
                                      json={"script_id": script_id, "input_digest": digest, "requirements_confirmed": True})
        assert result.status_code == 202, result.text
        assert result.json()["job"]["status"] == "queued"
        accepted.append(result.json())
        if lost_receipt:
            # The domain accepted work even if Pi only returned text and a partial business record.
            return "正在制作。", runtime_receipt()
        return "已提交原作业。", {"kind": "execution_action", "action": "start", "status": result.json()}

    if lost_receipt:
        # Only the Job and its locator survive if dispatch never reports back to the conversation.
        monkeypatch.setattr(conversations, "record_task_execution", lambda *_a, **_k: False)
    monkeypatch.setattr(main, "run_task_turn", controlled_pi)
    payload = submission(context(commands, task_id), "开始剪辑视频")
    sent = commands.client.post(COMMANDS, json=payload)
    assert sent.status_code == 200, sent.text
    result = sent.json()
    assert result["status"] == "completed"
    job_id = accepted[0]["job"]["id"]
    assert dispatched == [(job_id, actor)]
    assert commands.client.get(read_url(payload)).json() == result
    assert commands.client.post(COMMANDS, json=payload).json() == result

    desktop = commands.client.get(f"/api/assistant/conversations/{payload['conversation_id']}").json()
    own_turn, = desktop["turns"]
    assert own_turn["id"] == result["turn_id"] and own_turn["user_message"] == "开始剪辑视频"
    assert "reply_only" not in own_turn["result"] and "reply_only" not in result
    if lost_receipt:
        assert not own_turn["result"]["goal_business_actions"]
    else:
        assert own_turn["result"]["response"]["execution_status"]["job"]["id"] == job_id
    phone = commands.client.get(HISTORY, params={"task_id": task_id}).json()
    assert phone["conversation_id"] == desktop["id"] and phone["turns"][0]["task_id"] == task_id
    progress = commands.client.get(base + "/job-runs")
    assert progress.status_code == 200 and progress.json()["current"]["id"] == job_id
    assert len(commands.model_calls) == 1
    assert [job.id for job in production.job_records.list_job_runs(WORKSPACE, task_id)] == [job_id]


@pytest.fixture
def video_batch(commands, tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from test_mobile_transfers import declaration

    root = tmp_path / "library"
    root.mkdir(exist_ok=True)
    commands.production.material_source_files.bind_material_ingestion(WORKSPACE, expected_directory=str(root))
    owners = replace(main._current_database_owners(), production=commands.production, conversations=commands.conversations)
    app = FastAPI()
    app.state.desktop_pending_editors = None
    app.middleware("http")(main.auth_boundary_middleware)
    app.router.routes.extend(route for route in main._prepare_runtime_routes(owners, main.auth_context)
                             if route.path.startswith(("/api/mobile-transfers", "/api/companion")))
    monkeypatch.setenv("DEVICE_HOST_MIN_FREE_DISK_BYTES", "1")
    commands.client = client = TestClient(app, headers=dict(commands.client.headers))
    commands.uploads = []
    for data in (b"first", b"second"):
        path = "/api/mobile-transfers/" + str(uuid4())
        assert client.put(path, json=declaration(data)).status_code == 200
        assert client.put(path + "/content", content=data,
                          headers={"Content-Type": "application/octet-stream"}).status_code == 200
        result = client.post(path + "/complete")
        assert result.status_code == 200, result.text
        commands.uploads.append(result.json())
    return commands


def test_phone_batch_frozen_in_selection_order_only_for_consumed_input(video_batch):
    state = video_batch
    ids = [item["request_id"] for item in reversed(state.uploads)]
    payload = {**submission(context(state), "按选择顺序拼接并保留原声"), "transfer_request_ids": ids}
    response = state.client.post(COMMANDS, json=payload)
    assert response.status_code == 200, response.text
    refs = state.model_calls[0]["selected_references"]
    assert [ref["selection"]["asset_id"] for ref in refs] == [item["asset_id"] for item in reversed(state.uploads)]
    assert all(ref["selection"]["expected_updated_at"] for ref in refs)
    saved = state.conversations.request_context(payload["client_request_id"], payload["conversation_id"], WORKSPACE, USER)
    assert saved["selected_reference"] is None
    assert saved["transfer_request_ids"] == ids
    assert saved["target_snapshot"]["selected_references"] == refs
    assert state.conversations.get_current(WORKSPACE, USER, "home", "home")["selected_reference"] is None
    from pathlib import Path
    Path(state.production.get_asset(WORKSPACE, state.uploads[0]["asset_id"]).path).unlink()
    assert state.client.get(read_url(payload)).json() == response.json()
    assert state.client.post(COMMANDS, json=payload).json() == response.json()
    for changed in (ids[::-1], ids[:1], None):
        other = dict(payload)
        if changed:
            other["transfer_request_ids"] = changed
        else:
            del other["transfer_request_ids"]
        assert state.client.post(COMMANDS, json=other).status_code == 409
    assert len(state.model_calls) == 1


def test_phone_batch_refuses_unverified_transfers_before_consumption(video_batch, monkeypatch):
    state = video_batch
    ids = [item["request_id"] for item in state.uploads]
    original = context(state)
    for target, chosen in [(original, ids[:1] * 2), (original, [str(uuid4())]),
                           (context(state, register_task(state).id), ids)]:
        refused = state.client.post(COMMANDS, json={**submission(target), "transfer_request_ids": chosen})
        assert refused.status_code == 409 and refused.json()["detail"]["error"] == "companion_command_conflict"
    create = state.conversations.create_turn_idempotent

    def replace_before_consumption(*args, **kwargs):
        from pathlib import Path
        path = Path(state.production.get_asset(WORKSPACE, state.uploads[0]["asset_id"]).path)
        path.write_bytes(b"other")
        return create(*args, **kwargs)

    monkeypatch.setattr(state.conversations, "create_turn_idempotent", replace_before_consumption)
    payload = {**submission(original), "transfer_request_ids": ids}
    assert state.client.post(COMMANDS, json=payload).status_code == 409
    assert state.client.get(read_url(payload)).status_code == 404
    assert state.client.post(COMMANDS, json=payload).status_code == 409
    assert not state.model_calls


@pytest.mark.parametrize("last_status, billing", [(402, True), (503, False), (200, False)])
def test_phone_billing_refusal_uses_only_final_attempt_without_diagnostics(commands, monkeypatch, last_status, billing):
    def model(_settings, **kwargs):
        failure = AssistantUnavailable("服务当时没有留下原因", cause="model_billing_required" if billing else "unknown")
        failure.runtime_receipt = {"model_attempts": [
            {"id": "a1b2c3d4-1111-2222-3333-aabbccddeeff:1", "status": "failed", "http_status": 402},
            {"id": "a1b2c3d4-1111-2222-3333-aabbccddeeff:2", "status": "failed" if last_status != 200 else "succeeded", "http_status": last_status},
        ]}
        raise failure

    monkeypatch.setattr(main, "run_plan_turn", model)
    payload = submission(context(commands))
    result = commands.client.post(COMMANDS, json=payload)
    assert result.status_code == 200 and result.json()["status"] == "failed"
    assert commands.client.get(read_url(payload)).json() == result.json()
    for record in (result.json(), commands.client.get(HISTORY).json()["turns"][-1]):
        assert record["reply"] is None
        assert record.get("failure_reason") == ("model_billing_required" if billing else None)
        assert "402" not in str(record.get("failure_reason")) and "model_attempts" not in record
    history = commands.client.get("/api/assistant/conversations/" + payload["conversation_id"]).json()
    assert ("余额" in history["turns"][-1]["result"]["message"]) == billing
    assert commands.conversations.get_turn(result.json()["turn_id"])["result"]["message"] == "服务当时没有留下原因"
