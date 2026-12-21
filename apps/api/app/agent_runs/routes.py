"""Read-only HTTP routes for AgentRun projections.

The routes resolve the current workspace and trusted content identity once,
then delegate all shaping and permission decisions to ``AgentRunProjection``.
They do not update run facts or create a second status store.
"""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, HTTPException, Query, Request

from .projection import (
    AgentRunProjection,
    HomeRunProjectionResponse,
    TrajectoryProjectionResponse,
)


def build_agent_run_projection_router(*, projection_for, workspace_for, reader_for, reconcile_for=None) -> APIRouter:
    router = APIRouter(prefix="/api/agent-runs", tags=["agent-runs"])

    def identity(request: Request) -> tuple[str, str | None, bool]:
        workspace_id = workspace_for()(request)
        viewer_user_id, local_diagnostic = reader_for()(request, workspace_id)
        return workspace_id, viewer_user_id, local_diagnostic

    @router.get("/home", response_model=HomeRunProjectionResponse)
    def get_home_projection(
        request: Request,
        limit: int = Query(default=20, ge=1, le=100),
        cursor: str | None = None,
        group: str | None = None,
        state: str | None = None,
        kind: str | None = None,
        search: str | None = Query(default=None, max_length=200),
        updated_after: datetime | None = None,
    ) -> HomeRunProjectionResponse:
        workspace_id, viewer_user_id, local_diagnostic = identity(request)
        try:
            return projection_for().home(
                workspace_id,
                viewer_user_id=viewer_user_id,
                local_diagnostic=local_diagnostic,
                limit=limit,
                cursor=cursor,
                group=group,
                state=state,
                kind=kind,
                search=search,
                updated_after=updated_after,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/{run_id}/trajectory", response_model=TrajectoryProjectionResponse)
    def get_trajectory_projection(
        run_id: str,
        request: Request,
        after_sequence: int = Query(default=0, ge=0),
        limit: int = Query(default=200, ge=1, le=500),
        search: str | None = Query(default=None, max_length=200),
    ) -> TrajectoryProjectionResponse:
        workspace_id, viewer_user_id, local_diagnostic = identity(request)
        try:
            return projection_for().trajectory(
                workspace_id,
                run_id,
                viewer_user_id=viewer_user_id,
                local_diagnostic=local_diagnostic,
                after_sequence=after_sequence,
                limit=limit,
                search=search,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="未找到这次运行，或当前成员无权查看。") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    if reconcile_for is not None:
        @router.post("/{run_id}/reconcile", response_model=TrajectoryProjectionResponse)
        def reconcile_run(
            run_id: str,
            request: Request,
            turn_id: str = Query(..., min_length=1, max_length=128),
        ) -> TrajectoryProjectionResponse:
            workspace_id, viewer_user_id, local_diagnostic = identity(request)
            try:
                reconcile_for().reconcile(
                    workspace_id,
                    run_id,
                    turn_id,
                    viewer_user_id=viewer_user_id,
                    local_diagnostic=local_diagnostic,
                )
                return projection_for().trajectory(
                    workspace_id,
                    run_id,
                    viewer_user_id=viewer_user_id,
                    local_diagnostic=local_diagnostic,
                )
            except KeyError as exc:
                raise HTTPException(status_code=404, detail="未找到这次运行，或当前成员无权查看。") from exc
            except ValueError as exc:
                status_code = getattr(exc, "status_code", 409)
                raise HTTPException(status_code=status_code, detail=str(exc)) from exc

    return router


__all__ = [
    "build_agent_run_projection_router",
    "AgentRunProjection",
]
