from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agent_runs.projection import AgentRunProjection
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
