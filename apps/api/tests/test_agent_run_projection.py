from __future__ import annotations

import json
from pathlib import Path

from app.agent_runs.contracts import AgentRunEvent, DecisionRequest
from app.agent_runs.projection import AgentRunProjection
from app.agent_runs.runtime import AgentRunRuntimeBridge
from app.models import utc_now
from app.production import ProductionRepository


def _repository(tmp_path: Path) -> ProductionRepository:
    return ProductionRepository(
        database_path=tmp_path / "agent-run-projection.sqlite3",
        video_library_path=tmp_path / "library",
    )


def _completed_run(repository: ProductionRepository, *, turn_id: str, message: str = "整理素材"):
    bridge = AgentRunRuntimeBridge(
        repository.agent_run_records,
        workspace_id="workspace-a",
        turn_id=turn_id,
        message=message,
        kind="conversation",
        caller_user_id="member-a",
    )
    bridge.ensure_started()
    bridge.observe({"type": "tool_start", "tool_id": 1, "label": "读取素材"})
    bridge.observe(
        {
            "type": "tool_end",
            "tool_id": 1,
            "label": "读取素材",
            "ok": True,
            "summary": "已读取 2 个片段",
        }
    )
    return bridge.finish("succeeded")


def test_trajectory_projection_contains_attempt_tree_tool_receipt_and_event_page(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    run = _completed_run(repository, turn_id="turn-trajectory")
    projection = AgentRunProjection(repository.agent_run_records, production=repository)

    response = projection.trajectory(
        "workspace-a",
        run.id,
        viewer_user_id="member-a",
        limit=3,
    )

    assert response.run.state == "succeeded"
    assert response.run.goal_summary == "整理素材"
    assert len(response.attempts) == 1
    assert len(response.attempts[0].steps) == 1
    step = response.attempts[0].steps[0]
    assert step.kind == "tool_call"
    assert step.status == "succeeded"
    assert step.tool is not None
    assert step.tool.status == "succeeded"
    assert step.tool.output_summary == {"summary": "已读取 2 个片段"}
    assert response.page.returned == 3
    assert response.page.has_more is True
    assert response.page.next_after == response.events[-1].sequence
    assert all("payload" not in event.model_dump() for event in response.events)
    assert response.consistency.status == "ready"
    assert response.diagnostics.model_request_count == 0
    assert response.diagnostics.usage_status_counts == {"known": 0, "estimated": 0, "unknown": 0}

    next_page = projection.trajectory(
        "workspace-a",
        run.id,
        viewer_user_id="member-a",
        after_sequence=response.page.next_after or 0,
        limit=20,
    )
    assert next_page.page.after_sequence == response.page.next_after
    assert next_page.events
    assert next_page.events[0].sequence > response.events[-1].sequence


def test_home_projection_groups_runs_and_cursor_is_read_only(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    first = _completed_run(repository, turn_id="turn-home-1", message="第一条素材")
    second = _completed_run(repository, turn_id="turn-home-2", message="第二条素材")
    projection = AgentRunProjection(repository.agent_run_records, production=repository)

    first_page = projection.home("workspace-a", viewer_user_id="member-a", limit=1)
    assert first_page.has_more is True
    assert first_page.next_cursor
    assert first_page.counts["recent_completed"] == 2
    first_ids = [card.run_id for card in first_page.groups["recent_completed"]]
    assert len(first_ids) == 1

    second_page = projection.home(
        "workspace-a",
        viewer_user_id="member-a",
        limit=1,
        cursor=first_page.next_cursor,
    )
    second_ids = [card.run_id for card in second_page.groups["recent_completed"]]
    assert second_ids
    assert set(first_ids + second_ids) == {first.id, second.id}
    assert first_page.groups["recent_completed"][0].goal_summary in {"第一条素材", "第二条素材"}


def test_trajectory_and_home_project_open_decision_requests(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    bridge = AgentRunRuntimeBridge(
        repository.agent_run_records,
        workspace_id="workspace-a",
        turn_id="turn-decision",
        message="发布视频",
        kind="publish",
        caller_user_id="member-a",
    )
    run, attempt = bridge.ensure_started()
    step = repository.agent_run_records.list_agent_steps("workspace-a", attempt.id)
    # The runtime creates the first tool step lazily. A decision can still
    # reference a stable planning step created by the caller's use case.
    from app.agent_runs.contracts import AgentStep

    decision_step = AgentStep(
        id="step-decision",
        run_id=run.id,
        attempt_id=attempt.id,
        parent_step_id=None,
        sequence=len(step) + 1,
        kind="decision",
        title="确认发布",
    )
    repository.agent_run_records.create_agent_step(decision_step)
    decision = DecisionRequest(
        id="decision-publish",
        workspace_id="workspace-a",
        run_id=run.id,
        attempt_id=attempt.id,
        step_id=decision_step.id,
        kind="publish_confirmation",
        title="确认发布",
        question="是否发布当前版本？",
        target_refs=["timeline_version_1"],
        options=[{"id": "publish", "label": "发布"}, {"id": "cancel", "label": "暂不发布"}],
        default_option_id="publish",
        requested_by="assistant",
        required_authority="member",
    )
    repository.agent_run_records.create_decision_request(decision)
    bridge.wait_for_user(reason="等待发布确认", decision_request_id=decision.id)
    projection = AgentRunProjection(repository.agent_run_records, production=repository)

    trajectory = projection.trajectory("workspace-a", run.id, viewer_user_id="member-a")
    home = projection.home("workspace-a", viewer_user_id="member-a")

    assert len(trajectory.decisions) == 1
    assert trajectory.decisions[0].status == "open"
    assert trajectory.decisions[0].blocking is True
    assert home.groups["needs_user_decision"][0].run_id == run.id


def test_trajectory_diagnostics_summarizes_recovery_without_replaying_facts(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    first = AgentRunRuntimeBridge(
        repository.agent_run_records,
        workspace_id="workspace-a",
        turn_id="turn-diagnostics",
        message="生成视频",
        kind="creation",
        caller_user_id="member-a",
    )
    initial, attempt = first.ensure_started()
    repository.agent_run_records.transition_run_attempt(initial.workspace_id, attempt.id, "unknown",
        failure={"cause": "timeout"}, usage={"model_attempts": [], "usage_status": "unknown"})

    recovered = AgentRunRuntimeBridge(
        repository.agent_run_records,
        workspace_id="workspace-a",
        turn_id="turn-diagnostics",
        message="生成视频",
        kind="creation",
        caller_user_id="member-a",
    )
    recovered.ensure_started()
    run = recovered.finish(
        "succeeded",
        usage={
            "provider": "deepseek",
            "model": "local-4B",
            "usage_status": "known",
            "model_attempts": [
                {"id": "request-a:1", "request_id": "request-a", "usage_status": "unknown"},
                {
                    "id": "request-a:1",
                    "request_id": "request-a",
                    "provider": "deepseek",
                    "model": "local-4B",
                    "status": "succeeded",
                    "usage_status": "known",
                    "provider_usage": {"input": 12, "output": 8},
                },
                {
                    "id": "request-b:1",
                    "request_id": "request-b",
                    "retry_of": "request-a:1",
                    "provider": "deepseek",
                    "model": "local-4B",
                    "status": "failed",
                    "usage_status": "unknown",
                },
            ],
        },
    )
    projection = AgentRunProjection(repository.agent_run_records, production=repository)

    response = projection.trajectory(
        "workspace-a",
        run.id,
        viewer_user_id="member-a",
    )

    assert response.diagnostics.status == "complete"
    assert response.diagnostics.attempt_count == 2
    assert response.diagnostics.recovery_count == 1
    assert response.diagnostics.current_attempt_id == run.current_attempt_id
    assert response.diagnostics.current_attempt_number == 2
    assert response.diagnostics.model_names == ["local-4B"]
    assert response.diagnostics.usage_status_counts == {
        "known": 1,
        "estimated": 0,
        "unknown": 1,
    }
    assert response.diagnostics.model_request_count == 2
    assert response.diagnostics.model_retry_count == 1
    assert response.diagnostics.attempts[0].status == "unknown"
    assert response.diagnostics.attempts[0].usage_status == "unknown"
    assert response.diagnostics.attempts[1].provider == "deepseek"
    assert response.diagnostics.attempts[1].usage_status == "mixed"
    assert response.diagnostics.attempts[1].model_request_count == 2
    assert response.diagnostics.attempts[1].model_retry_count == 1
    assert response.diagnostics.failure_reasons == ["这次等待时间过长。请先查看已保存的内容，再决定是否继续。"]
    assert response.diagnostics.attempts[1].parent_attempt_id == response.diagnostics.attempts[0].attempt_id

    home = projection.home("workspace-a", viewer_user_id="member-a")
    card = home.groups["recent_completed"][0]
    assert card.recovery_count == 1

    again = projection.trajectory("workspace-a", run.id, viewer_user_id="member-a")
    assert again.diagnostics.attempt_count == 2
    assert len(repository.agent_run_records.list_run_attempts("workspace-a", run.id)) == 2


def test_trajectory_projects_bound_resource_wait_for_current_job(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    timestamp = "2026-01-01T12:00:00+00:00"
    with repository._connect() as connection:
        connection.execute(
            """
            INSERT INTO job_runs (
                id, workspace_id, task_id, kind, idempotency_key, input_digest,
                status, progress, attempt, output_refs_json, failure_reason,
                impact, repair_action, created_at, started_at, finished_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "job-resource",
                "workspace-a",
                "task-resource",
                "creation_task_execution",
                "job-resource-key",
                "digest-resource",
                "queued",
                0,
                0,
                "[]",
                None,
                None,
                None,
                timestamp,
                None,
                None,
                timestamp,
            ),
        )
        connection.execute(
            """
            INSERT INTO device_work_requests (
                id, workspace_id, member_id, owner_type, owner_id, input_digest,
                unit_key, source_refs_json, work_class, policy, not_before_utc,
                window_json, first_ready_at_utc, eligible_since_utc,
                eligible_wait_seconds, state, wait_reason, checkpoint_ref,
                resources_json, created_at, updated_at, attempt_number,
                retry_not_before_utc, last_failure_reason, last_grant_generation
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "request-resource",
                "workspace-a",
                "member-a",
                "creation_job",
                "job-resource",
                "digest-resource",
                "task_media:digest-resource",
                json.dumps([]),
                "normal_make",
                "asap",
                None,
                None,
                timestamp,
                None,
                0,
                "waiting",
                "resource_busy",
                None,
                json.dumps({"cpu": 1}),
                timestamp,
                timestamp,
                1,
                None,
                None,
                None,
            ),
        )
    bridge = AgentRunRuntimeBridge(
        repository.agent_run_records,
        workspace_id="workspace-a",
        turn_id="turn-resource-projection",
        message="生成视频",
        kind="creation",
        creation_task_id="task-resource",
        caller_user_id="member-a",
    )
    run = bridge.wait_for_resource(
        reason="job_pending",
        job_id="job-resource",
        device_request_id="request-resource",
    )
    response = AgentRunProjection(
        repository.agent_run_records,
        production=repository,
    ).trajectory("workspace-a", run.id, viewer_user_id="member-a")

    assert response.run.current_device_request_id == "request-resource"
    assert response.diagnostics.resource_wait is not None
    assert response.diagnostics.resource_wait.state == "waiting"
    assert response.diagnostics.resource_wait.wait_reason == "resource_busy"
    assert response.jobs[0].resource_wait is not None
    assert response.jobs[0].resource_wait.request_id == "request-resource"


def test_projection_exposes_parent_run_for_automatic_continuation(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    parent_bridge = AgentRunRuntimeBridge(
        repository.agent_run_records,
        workspace_id="workspace-a",
        turn_id="turn-original",
        message="制作原片",
        kind="creation",
        caller_user_id="member-a",
    )
    parent = parent_bridge.finish("succeeded")
    child_bridge = AgentRunRuntimeBridge(
        repository.agent_run_records,
        workspace_id="workspace-a",
        turn_id="turn-continuation",
        message="检查原片结果",
        kind="creation",
        caller_user_id="member-a",
        parent_run_id=parent.id,
    )
    child = child_bridge.finish("succeeded")
    projection = AgentRunProjection(repository.agent_run_records, production=repository)

    trajectory = projection.trajectory("workspace-a", child.id, viewer_user_id="member-a")
    home = projection.home("workspace-a", viewer_user_id="member-a")
    card = next(
        item for group in home.groups.values() for item in group if item.run_id == child.id
    )

    assert trajectory.run.parent_run_id == parent.id
    assert card.parent_run_id == parent.id


def test_projection_enforces_run_creator_visibility_and_workspace_boundary(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    run = _completed_run(repository, turn_id="turn-private")
    projection = AgentRunProjection(repository.agent_run_records, production=repository)

    try:
        projection.trajectory("workspace-a", run.id, viewer_user_id="member-b")
    except KeyError:
        pass
    else:
        raise AssertionError("a different member must not read a private run projection")

    try:
        projection.home("workspace-b", viewer_user_id="member-a")
    except Exception as exc:  # the list is empty for another workspace, not a data leak
        raise AssertionError(f"workspace read should remain an empty projection: {exc}") from exc
    assert all(not cards for cards in projection.home("workspace-b", viewer_user_id="member-a").groups.values())


def test_trajectory_keeps_diagnostic_events_out_of_public_projection(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    run = _completed_run(repository, turn_id="turn-diagnostic-visibility")
    existing = repository.agent_run_records.list_events("workspace-a", run.id)
    now = utc_now()
    repository.agent_run_records.append_event(
        AgentRunEvent(
            event_id="event-diagnostic-only",
            workspace_id="workspace-a",
            run_id=run.id,
            sequence=len(existing) + 1,
            event_type="run.failed",
            schema_version=1,
            occurred_at=now,
            source="diagnostic-test",
            payload_schema="agent.run.failed.v1",
            payload={"failure": {"reason": "内部诊断内容不应出现在普通轨迹"}},
            status="failed",
            visibility="diagnostic",
            idempotency_key="diagnostic-only-1",
            producer_version="test",
        )
    )
    projection = AgentRunProjection(repository.agent_run_records, production=repository)

    public = projection.trajectory("workspace-a", run.id, viewer_user_id="member-a")
    assert all(item.event_id != "event-diagnostic-only" for item in public.events)
    assert "内部诊断内容不应出现在普通轨迹" not in str(public.diagnostics.failure_reasons)

    diagnostic = projection.trajectory("workspace-a", run.id, local_diagnostic=True)
    assert any(item.event_id == "event-diagnostic-only" for item in diagnostic.events)
    assert "内部诊断内容不应出现在普通轨迹" in diagnostic.diagnostics.failure_reasons
