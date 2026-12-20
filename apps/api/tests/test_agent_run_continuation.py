from __future__ import annotations

from pathlib import Path

from app.agent_runs.runtime import AgentRunRuntimeBridge
from app.production import ProductionRepository


def _repository(tmp_path: Path) -> ProductionRepository:
    return ProductionRepository(
        database_path=tmp_path / "agent-run-continuation.sqlite3",
        video_library_path=tmp_path / "library",
    )


def test_automatic_continuation_keeps_parent_job_and_is_idempotent(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    parent_bridge = AgentRunRuntimeBridge(
        repository.agent_run_records,
        workspace_id="workspace-a",
        turn_id="turn-original",
        message="制作原片",
        kind="creation",
        caller_user_id="member-a",
    )
    parent_bridge.ensure_started()
    parent = parent_bridge.finish("succeeded", job_id="job-original")

    continuation_bridge = AgentRunRuntimeBridge(
        repository.agent_run_records,
        workspace_id="workspace-a",
        turn_id="turn-automatic-continuation",
        message="检查原片结果",
        kind="creation",
        caller_user_id="member-a",
        parent_run_id=parent.id,
    )
    continuation_bridge.ensure_started()
    continuation = continuation_bridge.finish("succeeded", job_id="job-original")

    replay = AgentRunRuntimeBridge(
        repository.agent_run_records,
        workspace_id="workspace-a",
        turn_id="turn-automatic-continuation",
        message="检查原片结果",
        kind="creation",
        caller_user_id="member-a",
        parent_run_id=parent.id,
    )
    replay_run, replay_attempt = replay.ensure_started()

    runs = repository.agent_run_records.list_agent_runs("workspace-a")
    attempts = repository.agent_run_records.list_run_attempts("workspace-a", continuation.id)
    assert {run.id for run in runs} == {parent.id, continuation.id}
    assert continuation.parent_run_id == parent.id
    assert parent.current_job_id == continuation.current_job_id == "job-original"
    assert replay_run.id == continuation.id
    assert replay_attempt.id == attempts[0].id
    assert len(attempts) == 1
