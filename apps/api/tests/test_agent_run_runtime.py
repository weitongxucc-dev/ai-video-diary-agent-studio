from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.agent_runs.runtime import AgentRunRuntimeBridge, run_with_agent_run
from app.assistant.trace import runtime_receipt_fields
from app.assistant.task_turn_routes import TaskTurnHTTPAdapter
from app.automation_runtime import AutomationRuntime
from app.conversation_repository import ConversationRepository
from app.creation.contracts import JobRun
from app.production import ProductionRepository


def _repository(tmp_path: Path) -> ProductionRepository:
    return ProductionRepository(
        database_path=tmp_path / "agent-run-runtime.sqlite3",
        video_library_path=tmp_path / "library",
    )


def test_runtime_bridge_replays_tool_facts_and_usage_without_duplicates(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    bridge = AgentRunRuntimeBridge(
        repository.agent_run_records,
        workspace_id="workspace-a",
        turn_id="turn-1",
        message="读取并整理素材",
        kind="conversation",
    )
    bridge.ensure_started()

    start = {"type": "tool_start", "tool_id": 1, "label": "读取素材"}
    end = {
        "type": "tool_end",
        "tool_id": 1,
        "label": "读取素材",
        "ok": True,
        "summary": "已读取 2 个片段",
    }
    bridge.observe(start)
    bridge.observe(start)
    bridge.observe({**start, "type": "tool_progress", "progress": 0.5})
    bridge.observe(end)
    bridge.observe(end)
    bridge.record_runtime_result(
        (
            "已完成",
            {
                "provider": "local",
                "model": "4B",
                "usage_status": "known",
                "provider_usage": {"input": 12, "output": 8},
            },
        )
    )
    finished = bridge.finish("succeeded")

    reopened = _repository(tmp_path).agent_run_records
    run = reopened.get_agent_run("workspace-a", finished.id)
    attempts = reopened.list_run_attempts("workspace-a", run.id)
    steps = reopened.list_agent_steps("workspace-a", attempts[0].id)
    receipt, = [reopened.get_tool_receipt("workspace-a", step.tool_receipt_id)
                for step in steps if step.tool_receipt_id]
    events = reopened.list_events("workspace-a", run.id)

    assert run.state == "succeeded"
    assert len(attempts) == 1
    assert attempts[0].usage == {
        "provider": "local",
        "model": "4B",
        "usage_status": "known",
        "provider_usage": {"input": 12, "output": 8},
    }
    assert len(steps) == 1
    assert steps[0].status == "succeeded"
    assert steps[0].tool_receipt_id == receipt.id
    assert receipt.status == "succeeded"
    assert receipt.output_summary == {"summary": "已读取 2 个片段"}
    assert [event.event_type for event in events] == [
        "run.created",
        "planning.started",
        "planning.completed",
        "run.started",
        "tool.requested",
        "tool.started",
        "tool.progress",
        "tool.completed",
        "output.observed",
        "run.succeeded",
    ]

    replay = AgentRunRuntimeBridge(
        reopened,
        workspace_id="workspace-a",
        turn_id="turn-1",
        message="读取并整理素材",
        kind="conversation",
    )
    _, replay_attempt = replay.ensure_started()
    assert replay_attempt.id == attempts[0].id
    assert len(reopened.list_run_attempts("workspace-a", run.id)) == 1


def test_run_with_agent_run_links_runtime_receipt_and_replays_same_run(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    observed: list[dict[str, object]] = []

    def runner(*, workspace_id, turn_id, message, on_event):
        assert (workspace_id, turn_id, message) == ("workspace-a", "turn-2", "生成视频")
        on_event({"type": "turn_start"})
        on_event({"type": "text_end"})
        return "reply", {"kind": "runtime_receipt", "usage_status": "unknown"}

    result = run_with_agent_run(
        runner,
        store=repository.agent_run_records,
        kind="creation",
        runner_args=(),
        runner_kwargs={
            "workspace_id": "workspace-a",
            "turn_id": "turn-2",
            "message": "生成视频",
            "on_event": observed.append,
        },
    )

    assert result[0] == "reply"
    assert result[1]["kind"] == "runtime_receipt"
    assert result[1]["usage_status"] == "unknown"
    run_id = result[1]["agent_run_id"]
    assert runtime_receipt_fields(result[1])["agent_run_id"] == run_id
    assert [event["type"] for event in observed] == ["agent_run_attached", "turn_start", "text_end"]
    assert observed[0] == {"type": "agent_run_attached", "turn_id": "turn-2", "agent_run_id": run_id}
    runs = repository.agent_run_records.list_agent_runs("workspace-a")
    assert len(runs) == 1
    assert run_id == runs[0].id
    assert runs[0].kind == "creation"
    assert runs[0].state == "running"
    assert [event.event_type for event in repository.agent_run_records.list_events("workspace-a", runs[0].id)] == [
        "run.created",
        "planning.started",
        "planning.completed",
        "run.started",
        "output.observed",
        "output.observed",
    ]

    replay = run_with_agent_run(
        runner,
        store=repository.agent_run_records,
        kind="creation",
        runner_args=(),
        runner_kwargs={
            "workspace_id": "workspace-a",
            "turn_id": "turn-2",
            "message": "生成视频",
            "on_event": lambda _event: None,
        },
    )
    assert replay[1]["agent_run_id"] == run_id
    assert len(repository.agent_run_records.list_agent_runs("workspace-a")) == 1


@pytest.mark.parametrize("reason,visible", [
    ("limit_exceeded", "剩余额度不足"), ("rate_unavailable", "模型的价格"), (None, "费用设置和用量"),
])
def test_budget_refusal_preserves_host_decision_without_creating_model_usage(tmp_path, reason, visible):
    from app.agent_runs.projection import AgentRunProjection
    from app.assistant.failures import AssistantUnavailable, FAILURE_BUDGET_BLOCKED, _fail

    store = _repository(tmp_path).agent_run_records

    def blocked(**kwargs):
        raise _fail(FAILURE_BUDGET_BLOCKED, budget_block_reason=reason)

    with pytest.raises(AssistantUnavailable):
        run_with_agent_run(blocked, store=store, kind="creation", runner_args=(), runner_kwargs={
            "workspace_id": "workspace-a", "turn_id": "budget", "message": "继续", "caller_user_id": "member-a"})
    run, = store.list_agent_runs("workspace-a")
    assert run.state == "failed" and run.failure.get("budget_block_reason") == reason
    trajectory = AgentRunProjection(store).trajectory("workspace-a", run.id, viewer_user_id="member-a")
    assert trajectory.diagnostics.model_request_count == 0
    feedback, = trajectory.diagnostics.failure_reasons
    assert visible in feedback and "model_budget_blocked" not in feedback


@pytest.mark.parametrize("second_pass_fails", [False, True])
def test_planning_passes_keep_every_model_receipt_on_the_same_attempt(
    tmp_path: Path, second_pass_fails: bool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.agent_runs.projection import AgentRunProjection
    from app.assistant.failures import AssistantUnavailable, FAILURE_BILLING_REQUIRED, _fail

    store = _repository(tmp_path).agent_run_records
    emitted_usage = []
    monkeypatch.setattr("app.agent_runs.runtime.record_telemetry_usage",
                        lambda _telemetry, *, usage, **_kwargs: emitted_usage.append(usage))
    common = {"workspace_id": "workspace-a", "turn_id": "turn-usage-chain", "message": "准备作品",
              "caller_user_id": "member-a"}
    usage = {"input": 4, "output": 2, "cacheRead": 6, "totalTokens": 12}
    initial = [{"id": f"a298e097-1d38-462d-9b24-27d532446ff0:{index}", "provider": "deepseek",
                "model": "deepseek-flash", "status": "succeeded", "usage_status": "known",
                "provider_usage": usage, "started_at_ms": 1000 * index, "latency_ms": 20} for index in range(1, 4)]
    rejected = {"id": "bb5f4ac7-c4fd-4d81-9294-8d9ea33a7252:1", "provider": "deepseek",
                "model": "deepseek-flash", "status": "failed", "usage_status": "unknown", "http_status": 402, "started_at_ms": 5000}

    def run_pass(receipt, *, fail=False):
        def runner(*, on_event, **_kwargs):
            on_event({"type": "turn_start"})
            if fail:
                exc = _fail(FAILURE_BILLING_REQUIRED)
                exc.runtime_receipt = receipt
                raise exc
            return "已有结果", receipt

        return run_with_agent_run(runner, store=store, kind="creation", runner_args=(), runner_kwargs=common)

    run_id = run_pass({"model_attempts": initial, "usage_status": "known",
                       "provider_usage": {field: amount * 3 for field, amount in usage.items()}})[1]["agent_run_id"]
    projection = AgentRunProjection(store)
    first = projection.trajectory("workspace-a", run_id, viewer_user_id="member-a")
    assert first.diagnostics.model_request_count == 3
    assert sum(event.event_type == "model.requested" for event in store.list_events("workspace-a", run_id)) == 3

    receipt = {"model_attempts": [rejected], "usage_status": "unknown", "provider_usage": None}
    if second_pass_fails:
        with pytest.raises(AssistantUnavailable):
            run_pass(receipt, fail=True)
    else:
        run_pass(receipt)
        run_pass(receipt)
        run_pass({**receipt, "model_attempts": [{**rejected, "latency_ms": 25}]})

    reopened = _repository(tmp_path).agent_run_records
    attempt, = reopened.list_run_attempts("workspace-a", run_id)
    assert [row["id"] for row in attempt.usage["model_attempts"]] == [*(row["id"] for row in initial), rejected["id"]]
    assert attempt.usage["model_attempts"][0]["provider_usage"]["cacheRead"] == 6
    assert attempt.usage["provider_usage"] is None
    assert [len(usage["model_attempts"]) for usage in emitted_usage] == [3, 1]
    final = AgentRunProjection(reopened).trajectory("workspace-a", run_id, viewer_user_id="member-a")
    assert final.diagnostics.model_request_count == 4
    assert final.diagnostics.model_retry_count == 0
    assert final.diagnostics.usage_status_counts == {"known": 3, "estimated": 0, "unknown": 1}


def test_agent_run_keeps_terminal_counts_until_conflicting_receipt_and_redacts_evidence(tmp_path, monkeypatch):
    from app.agent_runs.projection import AgentRunProjection

    store = _repository(tmp_path).agent_run_records
    emitted_usage = []
    monkeypatch.setattr('app.agent_runs.runtime.record_telemetry_usage',
                        lambda _telemetry, *, usage, **_kwargs: emitted_usage.append(usage))
    bridge = AgentRunRuntimeBridge(store, workspace_id='workspace-a', turn_id='turn-receipt-conflict',
        message='核对原用量', kind='conversation', caller_user_id='member-a')
    run, attempt = bridge.ensure_started()
    provider_usage = dict(input=4, output=2, totalTokens=6)
    complete = dict(id='a298e097-1d38-462d-9b24-27d532446ff0:1', provider='deepseek', model='deepseek-flash',
                    status='succeeded', usage_status='known', usage_source='provider',
                    provider_usage=provider_usage, http_status=200)

    def save(receipt, usage=None):
        bridge.record_runtime_result(('', dict(model_attempts=[receipt], provider_usage=usage,
            usage_status='known' if usage else 'unknown')))
        return store.get_run_attempt('workspace-a', attempt.id).usage

    save(complete, provider_usage)
    saved = save(dict(complete, status='unknown', usage_status='unknown', provider_usage={'input':4}))
    assert saved['provider_usage'] == provider_usage and saved['usage_status'] == 'known'
    assert saved['model_attempts'][0]['status'] == 'succeeded'
    assert '_provider_counts' not in AgentRunProjection(store).trajectory(
        'workspace-a', run.id, viewer_user_id='member-a').model_dump_json()

    bridge.finish('succeeded')
    conflicting = dict(input=4, output=3, totalTokens=7)
    save(dict(complete, provider_usage=conflicting), conflicting)
    saved = save(complete, provider_usage)
    assert saved['provider_usage'] is None and saved['usage_status'] == 'unknown'
    assert saved['model_attempts'][0]['provider_usage'] is None
    assert len(emitted_usage) == 1

    reopened = _repository(tmp_path).agent_run_records
    assert reopened.get_run_attempt('workspace-a', attempt.id).status == 'succeeded'
    projection = AgentRunProjection(reopened).trajectory('workspace-a', run.id, viewer_user_id='member-a')
    assert projection.diagnostics.model_request_count == 1
    assert projection.diagnostics.usage_status_counts == {'known':0, 'estimated':0, 'unknown':1}
    assert '_usage_conflict' not in projection.model_dump_json()


def test_wait_for_resource_binds_the_exact_device_request(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    bridge = AgentRunRuntimeBridge(
        repository.agent_run_records,
        workspace_id="workspace-a",
        turn_id="turn-resource-link",
        message="生成视频",
        kind="creation",
        caller_user_id="member-a",
    )
    run = bridge.wait_for_resource(
        reason="job_pending",
        job_id="job-1",
        device_request_id="request-1",
    )

    saved = repository.agent_run_records.get_agent_run("workspace-a", run.id)
    waiting = next(
        event
        for event in repository.agent_run_records.list_events("workspace-a", run.id)
        if event.event_type == "run.waiting"
    )
    assert saved.current_job_id == "job-1"
    assert saved.current_device_request_id == "request-1"
    assert waiting.refs["device_request_id"] == "request-1"
    assert waiting.payload["device_request_id"] == "request-1"


def test_automation_occurrence_uses_the_same_agent_run_facts(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    runtime = object.__new__(AutomationRuntime)
    runtime.production = repository

    run = {
        "id": "automation_run_1",
        "automation_id": "automation_1",
        "automation_run_id": "automation_run_1",
        "workspace_id": "workspace-a",
        "member_id": "member-1",
        "task_id": None,
        "job_id": None,
        "state": "waiting_review",
        "stage": "plan",
        "reason_code": "plan_confirmation_required",
        "reason": "等待审核",
        "definition": {"name": "每日选题", "goal": "每天生成一条选题"},
    }
    runtime._sync_agent_run(run)

    store = repository.agent_run_records
    runs = store.list_agent_runs("workspace-a")
    assert len(runs) == 1
    assert runs[0].kind == "automation"
    assert runs[0].source == "scheduled_task"
    assert runs[0].automation_id == "automation_1"
    assert runs[0].automation_run_id == "automation_run_1"
    assert runs[0].state == "needs_confirmation"

    runtime._sync_agent_run({**run, "state": "completed", "reason": "已完成"})
    finished = store.get_agent_run("workspace-a", runs[0].id)
    assert finished.state == "succeeded"
    assert [event.event_type for event in store.list_events("workspace-a", finished.id)][-1] == "run.succeeded"


def test_automation_occurrence_binds_the_real_job_run_to_agent_run(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    job = JobRun(
        id="automation-job-1",
        workspace_id="workspace-a",
        task_id="task-1",
        kind="creation_task_execution",
        idempotency_key="automation-job-1",
        input_digest="digest-1",
        status="succeeded",
        progress=100,
    )
    runtime = object.__new__(AutomationRuntime)
    runtime.production = SimpleNamespace(
        agent_run_records=repository.agent_run_records,
        job_records=SimpleNamespace(list_job_runs=lambda _workspace, _task: [job]),
        task_records=SimpleNamespace(
            get_creation_task=lambda _workspace, _task: SimpleNamespace(current_timeline_version_id="timeline-1")
        ),
    )

    run = {
        "id": "automation_run_with_job",
        "automation_id": "automation_2",
        "automation_run_id": "automation_run_with_job",
        "workspace_id": "workspace-a",
        "member_id": "member-1",
        "task_id": "task-1",
        "job_id": job.id,
        "state": "completed",
        "stage": "make",
        "reason_code": None,
        "reason": "已完成",
        "definition": {"name": "每日成片", "goal": "每天生成一条成片"},
    }

    runtime._sync_agent_run(run)

    saved = repository.agent_run_records.list_agent_runs("workspace-a")[0]
    events = repository.agent_run_records.list_events("workspace-a", saved.id)
    assert saved.current_job_id == job.id
    assert saved.current_timeline_version_id == "timeline-1"
    assert saved.state == "succeeded"
    assert any(event.event_type == "job.completed" and event.refs["job_id"] == job.id for event in events)


def test_unknown_recovery_creates_a_new_attempt_on_the_same_run(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    first = AgentRunRuntimeBridge(
        repository.agent_run_records,
        workspace_id="workspace-a",
        turn_id="turn-recovery",
        message="生成视频",
        kind="creation",
    )
    run, attempt = first.ensure_started()
    repository.agent_run_records.transition_run_attempt(run.workspace_id, attempt.id, "unknown")

    recovered = AgentRunRuntimeBridge(
        repository.agent_run_records,
        workspace_id="workspace-a",
        turn_id="turn-recovery",
        message="生成视频",
        kind="creation",
    )
    run, attempt = recovered.ensure_started()
    attempts = repository.agent_run_records.list_run_attempts("workspace-a", run.id)
    events = repository.agent_run_records.list_events("workspace-a", run.id)

    assert run.state == "running"
    assert len(attempts) == 2
    assert attempt.attempt_number == 2
    assert attempt.parent_attempt_id == attempts[0].id
    assert events[-1].event_type == "run.resumed"
    assert events[-1].attempt_id == attempt.id


def test_continuation_run_can_link_to_parent_run_without_changing_runner_contract(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    parent_bridge = AgentRunRuntimeBridge(
        repository.agent_run_records,
        workspace_id="workspace-a",
        turn_id="turn-parent",
        message="生成视频",
        kind="creation",
    )
    parent = parent_bridge.finish("succeeded")
    observed: list[dict[str, object]] = []

    def runner(*, workspace_id, turn_id, message, on_event):
        assert (workspace_id, turn_id, message) == ("workspace-a", "turn-child", "检查结果")
        on_event({"type": "text_end"})
        return "已检查", None

    result = run_with_agent_run(
        runner,
        store=repository.agent_run_records,
        kind="creation",
        runner_args=(),
        runner_kwargs={
            "workspace_id": "workspace-a",
            "turn_id": "turn-child",
            "message": "检查结果",
            "on_event": observed.append,
            "_agent_parent_run_id": parent.id,
        },
    )

    assert result == ("已检查", None)
    child = repository.agent_run_records.find_agent_run_by_idempotency_key(
        "assistant-turn:turn-child"
    )
    assert child is not None
    assert child.parent_run_id == parent.id
    assert child.trace_group_id != parent.trace_group_id
    assert observed[0]["type"] == "agent_run_attached"
    assert observed[1:] == [{"type": "text_end"}]


def test_confirmation_resumes_same_task_run_and_a_new_input_gets_its_own(tmp_path, monkeypatch):
    from app import main

    repository = _repository(tmp_path)
    monkeypatch.setattr(main, "production_repo", repository)
    scope = {"workspace_id":"workspace-a", "conversation_id":"conversation-a", "task_id":"task-a",
             "caller_user_id":"member-a"}
    original = AgentRunRuntimeBridge(repository.agent_run_records, workspace_id="workspace-a",
        turn_id="turn-original", message="剪去片头", kind="edit", conversation_id="conversation-a",
        creation_task_id="task-a", caller_user_id="member-a").wait_for_user(reason="confirmation_required")

    def runner(*, on_event, **_values):
        on_event({"type":"text_end"})
        return "已处理", {"kind":"runtime_receipt"}

    _, continued = main._agent_run_task_turn(runner=runner, **scope, turn_id="turn-confirmed", message="采用剪辑",
        continuation_context={"original_turn_id":"turn-original", "business_event":{"phase":"apply", "status":"confirmed"}})
    store = repository.agent_run_records
    assert continued["agent_run_id"] == original.id
    assert store.get_agent_run("workspace-a", original.id).state == "running"
    assert len(store.list_agent_runs("workspace-a")) == 1

    _, started = main._agent_run_task_turn(runner=runner, **scope, turn_id="turn-new", message="制作另一版",
        continuation_context={"original_turn_id":"turn-original", "business_event":{"phase":"input"}})
    assert started["agent_run_id"] != original.id
    assert len(store.list_agent_runs("workspace-a")) == 2


def test_terminal_turn_finalization_is_idempotent_and_request_receipt_reads_completed_status(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    conversations = ConversationRepository(repository.database_path)
    conversation = conversations.create("workspace-a", "member-a", "task", "task-1", "测试作品")
    draft = conversations.save_draft(
        conversation["id"], "workspace-a", "member-a", "只回复 OK", 0,
    )
    turn, created = conversations.create_turn_idempotent(
        conversation["id"], "workspace-a", "member-a", "只回复 OK", "request-1",
        draft["draft_version"], request_context={"kind": "task", "task_id": "task-1"},
    )
    assert created is True
    bridge = AgentRunRuntimeBridge(
        repository.agent_run_records,
        workspace_id="workspace-a",
        turn_id=turn["id"],
        message=turn["user_message"],
        kind="conversation",
        conversation_id=conversation["id"],
        creation_task_id="task-1",
    )
    bridge.ensure_started()
    conversations.finish_turn(turn["id"], "completed", "OK", {"kind": "conversation"})

    first = bridge.finish("succeeded")
    second = bridge.finish("succeeded")
    receipt = conversations.get_request_receipt("request-1", conversation["id"], "workspace-a", "member-a")
    events = repository.agent_run_records.list_events("workspace-a", first.id)

    assert first.state == second.state == "succeeded"
    assert receipt["turn_status"] == "completed"
    assert [event.event_type for event in events].count("run.succeeded") == 1


def test_task_turn_drive_calls_finalizer_after_operation_returns_and_propagates_finalizer_failure() -> None:
    calls: list[tuple[str, str]] = []

    def operation():
        answer = yield "turn-stage"
        calls.append(("operation", answer))
        return type("TurnResult", (), {"turn_id": "turn-1"})()

    adapter = object.__new__(TaskTurnHTTPAdapter)
    adapter._answer = lambda stage, request, on_event, response_model: calls.append(("answer", stage)) or "answer"
    adapter._agent_run_finalize = lambda turn_id: calls.append(("finalize", turn_id))

    result = adapter._drive(operation(), None)

    assert result.turn_id == "turn-1"
    assert calls == [("answer", "turn-stage"), ("operation", "answer"), ("finalize", "turn-1")]

    failed = object.__new__(TaskTurnHTTPAdapter)
    failed._answer = adapter._answer
    failed._agent_run_finalize = lambda _turn_id: (_ for _ in ()).throw(RuntimeError("finalizer failed"))
    with pytest.raises(RuntimeError, match="finalizer failed"):
        failed._drive(operation(), None)


def test_finalizer_observation_records_turn_run_and_result_without_changing_state(
    monkeypatch, caplog,
) -> None:
    import app.main as main

    run = SimpleNamespace(
        id="agent_run_fixture",
        state="running",
        workspace_id="workspace-a",
        kind="conversation",
        source="conversation",
        conversation_id="conversation-a",
        creation_task_id=None,
        creation_request_id=None,
        created_by="member-a",
        goal_summary="只回复 OK",
        idempotency_key="assistant-turn:turn-1",
        current_timeline_version_id=None,
        current_job_id=None,
    )

    class Store:
        def find_agent_run_by_idempotency_key(self, key):
            assert key == "assistant-turn:turn-1"
            return run

    class Conversations:
        def get_task_goal(self, _turn_id):
            return None

        def get_turn(self, turn_id):
            assert turn_id == "turn-1"
            return {"id": turn_id, "conversation_id": "conversation-a", "status": "completed", "user_message": "只回复 OK", "result": {}}

    class Bridge:
        def __init__(self, *_args, **_kwargs):
            pass

        def ensure_started(self):
            return None

        def finish(self, status, **_kwargs):
            return SimpleNamespace(id=run.id, state=status)

    monkeypatch.setattr(main, "production_repo", SimpleNamespace(agent_run_records=Store()))
    monkeypatch.setattr(main, "conversation_repo", Conversations())
    monkeypatch.setattr(main, "AgentRunRuntimeBridge", Bridge)

    with caplog.at_level("INFO", logger="app.main"):
        finalized = main._finalize_agent_run_for_turn("turn-1")

    assert finalized.state == "succeeded"
    assert "assistant_agent_run_finalize_start" in caplog.text
    assert "run_id=agent_run_fixture" in caplog.text


@pytest.mark.parametrize("stream", [False, True], ids=["json", "sse"])
def test_task_turn_json_and_sse_paths_finalize_after_completed_turn(stream: bool) -> None:
    from app.assistant.task_turn_routes import TaskTurnHTTPAdapter

    from app.schemas import CreationTaskAssistantTurnResponse
    from uuid import uuid4

    turn_id = str(uuid4())
    state = {"status": "running"}
    observed: list[tuple[str, str]] = []

    def operation():
        yield "stage"
        state["status"] = "completed"
        return CreationTaskAssistantTurnResponse(turn_id=turn_id, reply="已保存", model="test", provider="local")

    adapter = object.__new__(TaskTurnHTTPAdapter)
    adapter._workspace_for = lambda _request: "workspace-a"
    adapter._answer = lambda *_args, **_kwargs: "answer"
    adapter._agent_run_finalize = lambda turn_id: observed.append((turn_id, state["status"]))
    adapter._stream_for = lambda: SimpleNamespace(response=lambda execute, **_: execute(lambda _event: None))
    adapter.execute = lambda *_args, **_kwargs: adapter._drive(operation(), None)
    request = SimpleNamespace(headers={"accept": "text/event-stream" if stream else "application/json"})

    result = adapter.task_turn("task-1", request, SimpleNamespace())

    assert result.turn_status == "completed"
    assert observed == [(turn_id, "completed")]


def test_background_goal_finalizes_its_claim_after_the_turn_has_been_saved():
    observed = []

    def run_goal(claim, fresh):
        yield "save"
        observed.append("saved")
        # No HTTP response is returned by the goal runner.

    adapter = object.__new__(TaskTurnHTTPAdapter)
    adapter.case = lambda: SimpleNamespace(run_goal=run_goal)
    adapter._answer = lambda *_: None
    adapter._agent_run_finalize = observed.append
    adapter.run_goal({"turn_id": "follow-up", "goal": {"original_turn_id": "original"}}, {})
    assert observed == ["saved", "follow-up"]


def test_projected_job_rechecks_only_its_waiting_run_even_without_another_model_turn(monkeypatch):
    import app.main as main

    run = SimpleNamespace(state="running", creation_task_id="task", current_job_id="job")
    records = SimpleNamespace(find_agent_run_by_idempotency_key=lambda key: (
        run if key == "assistant-turn:original" else None))
    monkeypatch.setattr(main, "production_repo", SimpleNamespace(agent_run_records=records))
    monkeypatch.setattr(main, "_goal_service", lambda: SimpleNamespace(observe_business_result=lambda *_: False))
    finalized = []
    monkeypatch.setattr(main, "_finalize_agent_run_for_turn", finalized.append)
    event = {"task_id": "task", "job_id": "job", "status": "succeeded"}
    for change in ({"task_id": "other"}, {"job_id": "previous"}, {"status": "running"}):
        main._observe_assistant_job_result("original", {**event, **change})
    assert finalized == []
    assert not main._observe_assistant_job_result("original", event)
    run.state = "succeeded"
    main._observe_assistant_job_result("original", event)
    assert finalized == ["original"]


def test_home_replay_path_finalizes_existing_turn(
    monkeypatch,
) -> None:
    from app.assistant.home_plan_http_adapter import HomePlanTurnHTTPAdapter

    calls: list[tuple[str, object]] = []
    fake_response = SimpleNamespace(creation_request=None, turn_id="turn-replay")

    class FakeTaskAdapter:
        def begin(self, *args, **kwargs):
            return "turn-replay", False, {"status": "completed"}

        def replay(self, turn_id, *_args, **_kwargs):
            calls.append(("replay", turn_id))
            return fake_response

    adapter = object.__new__(HomePlanTurnHTTPAdapter)
    adapter.current_workspace_id_for = lambda: (lambda _request: "workspace-a")
    adapter.workspace_settings_for_for = lambda: (lambda _workspace: SimpleNamespace(
        effective_llm_provider="minimax", effective_llm_model="MiniMax-M3",
    ))
    adapter.content_reader_for = lambda: (lambda _request, _workspace: ("member-a", False))
    adapter.task_turn_http_adapter_for = lambda: (lambda: FakeTaskAdapter())
    adapter.workspace_assistant_plan_turn_response_type_for = lambda: object
    adapter.register_adopted_creation_goals_for = lambda: (lambda *_args: None)
    adapter.agent_run_finalize_for = lambda: (lambda turn_id: calls.append(("finalize", turn_id)))

    payload = SimpleNamespace(
        conversation_id="conversation-a", message="只回复 OK", client_request_id="request-a",
        expected_draft_version=1, expected_reference_version=None,
        selected_profile_reference=None, selected_knowledge_reference=None,
    )
    response = adapter.execute(SimpleNamespace(headers={}), payload, None)

    assert response is fake_response
    assert calls == [("replay", "turn-replay"), ("finalize", "turn-replay")]
