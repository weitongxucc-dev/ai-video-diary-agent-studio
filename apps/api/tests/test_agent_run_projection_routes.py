from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

from app.agent_runs.projection import AgentRunProjection
from app.agent_runs.recovery import AgentRunReconciliationError, AgentRunReconciler
from app.agent_runs.routes import build_agent_run_projection_router
from app.agent_runs.runtime import AgentRunRuntimeBridge
from app.production import ProductionRepository


def _repository(tmp_path: Path) -> ProductionRepository:
    return ProductionRepository(
        database_path=tmp_path / "agent-run-projection-routes.sqlite3",
        video_library_path=tmp_path / "library",
    )


def test_projection_routes_return_home_and_trajectory_without_writes(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    bridge = AgentRunRuntimeBridge(
        repository.agent_run_records,
        workspace_id="workspace-a",
        turn_id="turn-route",
        message="生成一条短视频",
        kind="creation",
        caller_user_id="member-a",
    )
    bridge.ensure_started()
    run = bridge.finish("succeeded")
    app = FastAPI()
    app.include_router(
        build_agent_run_projection_router(
            projection_for=lambda: AgentRunProjection(
                repository.agent_run_records,
                production=repository,
            ),
            workspace_for=lambda: (lambda _request: "workspace-a"),
            reader_for=lambda: (lambda _request, _workspace: ("member-a", False)),
        )
    )
    client = TestClient(app)

    before = repository.agent_run_records.list_events("workspace-a", run.id)
    home = client.get("/api/agent-runs/home?limit=10")
    trajectory = client.get(f"/api/agent-runs/{run.id}/trajectory?limit=10")
    after = repository.agent_run_records.list_events("workspace-a", run.id)

    assert home.status_code == 200, home.text
    assert home.json()["groups"]["recent_completed"][0]["run_id"] == run.id
    assert trajectory.status_code == 200, trajectory.text
    assert trajectory.json()["run"]["state"] == "succeeded"
    assert [item.event_id for item in after] == [item.event_id for item in before]


def test_projection_route_hides_missing_or_forbidden_run(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    app = FastAPI()
    app.include_router(
        build_agent_run_projection_router(
            projection_for=lambda: AgentRunProjection(repository.agent_run_records),
            workspace_for=lambda: (lambda _request: "workspace-a"),
            reader_for=lambda: (lambda _request, _workspace: ("member-a", False)),
        )
    )

    response = TestClient(app).get("/api/agent-runs/missing/trajectory")

    assert response.status_code == 404
    assert response.json()["detail"] == "未找到这次运行，或当前成员无权查看。"


def test_reconcile_route_finalizes_matching_completed_turn_and_is_idempotent(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    bridge = AgentRunRuntimeBridge(
        repository.agent_run_records,
        workspace_id="workspace-a",
        turn_id="turn-reconcile",
        message="只回复 OK",
        kind="conversation",
        conversation_id="conversation-a",
        caller_user_id="member-a",
    )
    bridge.ensure_started()
    run = bridge.run
    assert run is not None
    turn = {"id": "turn-reconcile", "conversation_id": "conversation-a", "status": "completed",
            "result": {"agent_run_id": run.id}}
    conversations = type("Conversations", (), {"get_turn": lambda self, _turn_id: turn})()
    reconciler = AgentRunReconciler(
        records=repository.agent_run_records,
        conversations=conversations,
        finalize_for=lambda turn_id: bridge.finish("succeeded") if turn_id == "turn-reconcile" else None,
    )
    app = FastAPI()
    app.include_router(build_agent_run_projection_router(
        projection_for=lambda: AgentRunProjection(
            repository.agent_run_records,
            production=repository,
            reconcile_available_for=lambda current, viewer, diagnostic: reconciler.available(
                current, viewer_user_id=viewer, local_diagnostic=diagnostic,
            ),
        ),
        workspace_for=lambda: (lambda _request: "workspace-a"),
        reader_for=lambda: (lambda _request, _workspace: ("member-a", False)),
        reconcile_for=lambda: reconciler,
    ))
    client = TestClient(app)

    first = client.post(f"/api/agent-runs/{run.id}/reconcile")
    second = client.post(f"/api/agent-runs/{run.id}/reconcile")

    assert first.status_code == second.status_code == 200
    assert first.json()["run"]["state"] == second.json()["run"]["state"] == "succeeded"
    assert [event.event_type for event in repository.agent_run_records.list_events("workspace-a", run.id)].count("run.succeeded") == 1

    forbidden = FastAPI()
    forbidden.include_router(build_agent_run_projection_router(
        projection_for=lambda: AgentRunProjection(repository.agent_run_records, production=repository),
        workspace_for=lambda: (lambda _request: "workspace-a"),
        reader_for=lambda: (lambda _request, _workspace: ("member-b", False)),
        reconcile_for=lambda: reconciler,
    ))
    forbidden_client = TestClient(forbidden)
    assert forbidden_client.post(f"/api/agent-runs/{run.id}/reconcile").status_code == 404
    assert client.post("/api/agent-runs/missing/reconcile").status_code == 404


def test_reconcile_rejects_mismatched_turn_incomplete_turn_and_nonrunning_failure(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    bridge = AgentRunRuntimeBridge(repository.agent_run_records, workspace_id="workspace-a", turn_id="turn-check",
                                   message="检查", kind="conversation", conversation_id="conversation-a",
                                   caller_user_id="member-a")
    bridge.ensure_started()
    run = bridge.run
    assert run is not None
    current = {"id": "turn-check", "conversation_id": "conversation-a", "status": "running",
               "result": {"agent_run_id": run.id}}
    conversations = type("Conversations", (), {"get_turn": lambda self, _turn_id: current})()
    reconciler = AgentRunReconciler(records=repository.agent_run_records, conversations=conversations,
                                    finalize_for=lambda _turn_id: None)
    with pytest.raises(AgentRunReconciliationError, match="尚未完成"):
        reconciler.reconcile("workspace-a", run.id, viewer_user_id="member-a", local_diagnostic=False)
    current["status"] = "completed"
    current["result"] = {"agent_run_id": "other-run"}
    with pytest.raises(AgentRunReconciliationError, match="不匹配"):
        reconciler.reconcile("workspace-a", run.id, viewer_user_id="member-a", local_diagnostic=False)
    bridge.finish("failed", failure={"cause": "fixture_failure"})
    current["result"] = {"agent_run_id": run.id}
    with pytest.raises(AgentRunReconciliationError, match="不支持"):
        reconciler.reconcile("workspace-a", run.id, viewer_user_id="member-a", local_diagnostic=False)


def test_main_projection_wiring_exposes_reconcile_availability_for_eligible_stale_run(
    tmp_path: Path, monkeypatch,
) -> None:
    import app.main as main

    repository = _repository(tmp_path)
    bridge = AgentRunRuntimeBridge(
        repository.agent_run_records,
        workspace_id="workspace-a",
        turn_id="turn-main-wiring",
        message="只回复 OK",
        kind="conversation",
        conversation_id="conversation-a",
        caller_user_id="member-a",
    )
    bridge.ensure_started()
    run = bridge.run
    assert run is not None
    turn = {"id": "turn-main-wiring", "conversation_id": "conversation-a", "status": "completed",
            "result": {"agent_run_id": run.id}}
    monkeypatch.setattr(main, "production_repo", repository)
    monkeypatch.setattr(main, "conversation_repo", SimpleNamespace(get_turn=lambda _turn_id: turn))
    monkeypatch.setattr(main, "active_workspace_id", lambda: "workspace-a")
    monkeypatch.setattr(main, "_content_identity_http_adapter", lambda: SimpleNamespace(
        reader=lambda _request, _workspace: ("member-a", False),
    ))
    route = next(route for route in main.app.routes if getattr(route, "path", None) == "/api/agent-runs/{run_id}/trajectory")
    request = Request({"type": "http", "headers": [], "client": ("127.0.0.1", 1)})

    response = route.endpoint(run.id, request, after_sequence=0, limit=200, search=None)
    assert response.reconcile_available is True

    turn["status"] = "running"
    response = route.endpoint(run.id, request, after_sequence=0, limit=200, search=None)
    assert response.reconcile_available is False
