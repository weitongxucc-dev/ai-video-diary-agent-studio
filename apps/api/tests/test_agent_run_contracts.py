from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.agent_runs import (
    AgentRun,
    AgentRunEvent,
    AgentStep,
    DecisionRequest,
    RunAttempt,
    ToolReceipt,
)
from app.database_migrations import PRODUCTION_SCHEMA_VERSION
from app.production import ProductionRepository


UTC = timezone.utc


def _time(second: int = 0) -> datetime:
    return datetime(2026, 1, 1, 12, 0, second, tzinfo=UTC)


def _run(*, workspace_id: str = "workspace-a", run_id: str = "run-1") -> AgentRun:
    now = _time()
    return AgentRun(
        id=run_id,
        workspace_id=workspace_id,
        kind="creation",
        source="conversation",
        title="生成一条短视频",
        goal_summary="根据脚本和素材生成可审阅的视频",
        idempotency_key=f"request:{run_id}",
        trace_group_id=f"trace-group:{run_id}",
        created_by="user-1",
        created_at=now,
        updated_at=now,
    )


def _attempt(run: AgentRun, *, attempt_id: str = "attempt-1") -> RunAttempt:
    now = _time()
    return RunAttempt(
        id=attempt_id,
        run_id=run.id,
        workspace_id=run.workspace_id,
        attempt_number=1,
        trace_id=f"trace:{attempt_id}",
        executor_kind="pi",
        runtime_version="test-runtime",
        input_digest="input-digest",
        created_at=now,
        updated_at=now,
    )


def _step(run: AgentRun, attempt: RunAttempt, *, step_id: str = "step-1") -> AgentStep:
    now = _time()
    return AgentStep(
        id=step_id,
        run_id=run.id,
        attempt_id=attempt.id,
        parent_step_id=None,
        sequence=1,
        kind="plan",
        title="制定剪辑计划",
        created_at=now,
        updated_at=now,
    )


def _event(run: AgentRun, *, event_id: str, sequence: int, event_type: str) -> AgentRunEvent:
    return AgentRunEvent(
        event_id=event_id,
        workspace_id=run.workspace_id,
        run_id=run.id,
        sequence=sequence,
        event_type=event_type,
        schema_version=1,
        occurred_at=_time(sequence),
        source="conversation",
        payload_schema=f"agent-run/{event_type}/v1",
        payload={"sequence": sequence},
        idempotency_key=f"event:{event_id}",
        producer_version="test",
    )


def _repository(tmp_path: Path) -> ProductionRepository:
    return ProductionRepository(
        database_path=tmp_path / "agent-run.sqlite3",
        video_library_path=tmp_path / "library",
    )


def test_agent_run_state_transitions_require_explicit_outcomes() -> None:
    run = _run()

    planning = run.transition("running", stage="planning", now=_time(1))
    running = planning.transition("running", progress=20, now=_time(2))
    waiting = running.transition(
        "needs_confirmation",
        waiting_reason="需要选择一个版本",
        now=_time(3),
    )
    assert waiting.needs_user_action is True
    assert waiting.waiting_reason == "需要选择一个版本"

    resumed = waiting.transition("running", now=_time(4))
    failed = resumed.transition(
        "failed",
        failure={"reason": "渲染失败", "recoverable": True},
        now=_time(5),
    )
    assert failed.finished_at == _time(5)
    assert failed.revision == 6

    with pytest.raises(ValueError, match="失败状态必须包含失败信息"):
        resumed.transition("failed", now=_time(5))
    with pytest.raises(ValueError, match="不能从 failed 转为 running"):
        failed.transition("running", now=_time(6))


def test_agent_run_store_persists_the_aggregate_and_related_records(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    store = repository.agent_run_records
    run = _run()
    attempt = _attempt(run)
    step = _step(run, attempt)
    receipt = ToolReceipt(
        id="receipt-1",
        run_id=run.id,
        attempt_id=attempt.id,
        step_id=step.id,
        invocation_id="invocation-1",
        tool_name="render_video",
        tool_version="v1",
        capability_id="video.render",
        request_digest="request-digest",
        idempotency_key="receipt-key-1",
        created_at=_time(),
    )
    decision = DecisionRequest(
        id="decision-1",
        workspace_id=run.workspace_id,
        run_id=run.id,
        attempt_id=attempt.id,
        step_id=step.id,
        kind="approval",
        title="确认采用这个版本",
        question="是否采用当前版本？",
        requested_by="agent",
        required_authority="workspace_editor",
        created_at=_time(),
        updated_at=_time(),
    )

    assert store.create_agent_run(run) == run
    assert store.create_run_attempt(attempt) == attempt
    assert store.create_agent_step(step) == step
    assert store.create_tool_receipt(receipt) == receipt
    assert store.create_decision_request(decision) == decision
    linked_event = AgentRunEvent(
        event_id="event-1",
        workspace_id=run.workspace_id,
        run_id=run.id,
        attempt_id=attempt.id,
        step_id=step.id,
        sequence=1,
        event_type="tool.requested",
        schema_version=1,
        occurred_at=_time(),
        source="conversation",
        payload_schema="agent-run/tool.requested/v1",
        payload={"tool": receipt.tool_name},
        idempotency_key="event-key-1",
        producer_version="test",
    )
    assert store.append_event(linked_event) == linked_event

    progressed = store.transition_agent_run(
        run.workspace_id,
        run.id,
        "running",
        stage="planning",
        now=_time(1),
    )
    assert (progressed.state, progressed.stage) == ("running", "planning")
    assert progressed.revision == 2

    reopened = _repository(tmp_path)
    reopened_store = reopened.agent_run_records
    assert reopened_store.get_agent_run(run.workspace_id, run.id) == progressed
    assert reopened_store.get_run_attempt(run.workspace_id, attempt.id) == attempt
    assert reopened_store.get_agent_step(run.workspace_id, step.id) == step
    assert reopened_store.get_tool_receipt(run.workspace_id, receipt.id) == receipt
    assert reopened_store.get_decision_request(run.workspace_id, decision.id) == decision
    assert reopened_store.list_events(run.workspace_id, run.id) == [linked_event]


def test_agent_run_events_are_idempotent_and_strictly_sequenced(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    store = repository.agent_run_records
    run = _run()
    store.create_agent_run(run)

    first = _event(run, event_id="event-1", sequence=1, event_type="run.created")
    assert store.append_event(first) == first
    assert store.append_event(first) == first

    with pytest.raises(ValueError, match="领域字段不一致"):
        store.append_event(
            AgentRunEvent(
                **{**first.__dict__, "payload": {"changed": True}}
            )
        )
    with pytest.raises(ValueError, match="序号必须连续"):
        store.append_event(_event(run, event_id="event-3", sequence=3, event_type="run.started"))

    second = _event(run, event_id="event-2", sequence=2, event_type="run.started")
    assert store.append_event(second) == second
    assert [event.sequence for event in store.list_events(run.workspace_id, run.id)] == [1, 2]

    with pytest.raises(ValueError, match="事件关联步骤时必须同时关联执行尝试"):
        AgentRunEvent(
            event_id="invalid",
            workspace_id=run.workspace_id,
            run_id=run.id,
            sequence=3,
            event_type="tool.requested",
            schema_version=1,
            occurred_at=_time(3),
            source="conversation",
            payload_schema="agent-run/tool.requested/v1",
            payload={},
            step_id="step-without-attempt",
            idempotency_key="invalid-event",
            producer_version="test",
        )


def test_agent_run_replay_fixture_covers_terminal_and_recovery_paths(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    store = repository.agent_run_records

    def replay(
        run: AgentRun,
        transitions: list[tuple[str, str, dict[str, object] | None]],
    ) -> AgentRun:
        store.create_agent_run(run)
        sequence = 1
        current = run
        for index, (state, event_type, details) in enumerate(transitions, start=1):
            current = store.transition_agent_run(
                current.workspace_id,
                current.id,
                state,
                waiting_reason=details.get("waiting_reason") if details else None,
                failure=details.get("failure") if details else None,
                unknown_result=details.get("unknown_result") if details else None,
                now=_time(index),
            )
            store.append_event(
                AgentRunEvent(
                    event_id=f"{current.id}:event:{sequence}",
                    workspace_id=current.workspace_id,
                    run_id=current.id,
                    sequence=sequence,
                    event_type=event_type,
                    schema_version=1,
                    occurred_at=_time(index),
                    source="conversation",
                    payload_schema=f"agent-run/{event_type}/v1",
                    payload={"state": current.state, **(details or {})},
                    idempotency_key=f"{current.id}:event-key:{sequence}",
                    producer_version="replay-fixture",
                )
            )
            sequence += 1
        return current

    succeeded = replay(
        _run(run_id="replay-succeeded"),
        [("running", "planning.started", None), ("running", "run.started", None), ("succeeded", "run.succeeded", None)],
    )
    recovered_seed = _run(run_id="replay-recovered")
    recovery_attempt = _attempt(recovered_seed, attempt_id="recovery-attempt")
    recovery_step = _step(recovered_seed, recovery_attempt, step_id="recovery-step")
    store.create_agent_run(recovered_seed)
    store.create_run_attempt(recovery_attempt)
    store.create_agent_step(recovery_step)
    store.create_decision_request(
        DecisionRequest(
            id="recovery-decision",
            workspace_id=recovered_seed.workspace_id,
            run_id=recovered_seed.id,
            attempt_id=recovery_attempt.id,
            step_id=recovery_step.id,
            kind="selection",
            title="选择要采用的版本",
            question="请选择一个视频版本",
            options=[{"id": "version-a", "label": "版本 A"}],
            requested_by="agent",
            required_authority="workspace_editor",
            created_at=_time(),
            updated_at=_time(),
        )
    )
    recovered = replay(
        recovered_seed,
        [
            ("running", "planning.started", None),
            ("running", "run.started", None),
            (
                "needs_confirmation",
                "run.waiting",
                {"waiting_reason": "需要选择版本"},
            ),
            ("running", "run.resumed", None),
            (
                "running",
                "job.unknown",
                {"waiting_reason": "verifying_original_request", "unknown_result": {"reason": "外部渲染回执缺失"}},
            ),
            ("running", "run.resumed", None),
            ("succeeded", "run.succeeded", None),
        ],
    )
    failed = replay(
        _run(run_id="replay-failed"),
        [
            ("running", "planning.started", None),
            ("running", "run.started", None),
            ("failed", "run.failed", {"failure": {"reason": "渲染失败"}}),
        ],
    )
    cancelled = replay(
        _run(run_id="replay-cancelled"),
        [("running", "planning.started", None), ("cancelled", "run.cancelled", None)],
    )

    assert succeeded.state == "succeeded"
    assert recovered.state == "succeeded"
    assert failed.state == "failed"
    assert cancelled.state == "cancelled"
    recovered_events = store.list_events(recovered.workspace_id, recovered.id)
    assert [event.event_type for event in recovered_events] == [
        "planning.started",
        "run.started",
        "run.waiting",
        "run.resumed",
        "job.unknown",
        "run.resumed",
        "run.succeeded",
    ]
    assert any(event.payload.get("unknown_result") for event in recovered_events)
    assert store.get_decision_request(recovered.workspace_id, "recovery-decision").status == "open"
    assert [event.sequence for event in store.list_events(failed.workspace_id, failed.id)] == [1, 2, 3]


def test_agent_run_child_records_cannot_cross_runs_or_workspaces(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    store = repository.agent_run_records
    run_a = _run(workspace_id="workspace-a", run_id="run-a")
    run_b = _run(workspace_id="workspace-b", run_id="run-b")
    store.create_agent_run(run_a)
    store.create_agent_run(run_b)
    attempt_a = _attempt(run_a, attempt_id="attempt-a")
    store.create_run_attempt(attempt_a)

    with pytest.raises(ValueError, match="步骤不属于当前 AgentRun"):
        store.create_agent_step(_step(run_b, attempt_a, step_id="cross-step"))

    with pytest.raises(KeyError, match="run-b"):
        store.create_run_attempt(
            RunAttempt(
                id="cross-attempt",
                run_id=run_b.id,
                workspace_id=run_a.workspace_id,
                attempt_number=2,
                trace_id="trace-cross",
                executor_kind="pi",
                runtime_version="test-runtime",
                input_digest="digest",
                created_at=_time(),
                updated_at=_time(),
            )
        )

    with pytest.raises(ValueError, match="自己作为父尝试"):
        store.create_run_attempt(
            RunAttempt(
                id="attempt-self",
                run_id=run_a.id,
                workspace_id=run_a.workspace_id,
                attempt_number=2,
                parent_attempt_id="attempt-self",
                trace_id="trace-self",
                executor_kind="pi",
                runtime_version="test-runtime",
                input_digest="digest",
                created_at=_time(),
                updated_at=_time(),
            )
        )


def test_agent_run_migration_and_repository_wiring_are_present(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    with sqlite3.connect(repository.database_path) as connection:
        version = connection.execute(
            "SELECT max(version) FROM production_schema_migrations"
        ).fetchone()[0]
        assert version == PRODUCTION_SCHEMA_VERSION == 37
        columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(agent_runs)")
        }
        assert "current_device_request_id" in columns
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'agent_%'"
            )
        }
    assert tables == {
        "agent_runs",
        "agent_run_attempts",
        "agent_steps",
        "agent_tool_receipts",
        "agent_decision_requests",
        "agent_run_events",
    }
    assert hasattr(repository, "agent_run_records")
