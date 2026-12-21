"""Idempotent reconciliation for completed assistant turns."""
from __future__ import annotations

from collections.abc import Callable

from .contracts import AgentRun
from .projection import AgentRunProjection


class AgentRunReconciliationError(ValueError):
    def __init__(self, message: str, *, status_code: int = 409):
        super().__init__(message)
        self.status_code = status_code


class AgentRunReconciler:
    def __init__(self, *, records, conversations, projection_for: Callable[[], AgentRunProjection], finalize_for):
        self.records = records
        self.conversations = conversations
        self.projection_for = projection_for
        self.finalize_for = finalize_for

    def reconcile(
        self,
        workspace_id: str,
        run_id: str,
        turn_id: str,
        *,
        viewer_user_id: str | None,
        local_diagnostic: bool,
    ) -> AgentRun:
        try:
            run = self.records.get_agent_run(workspace_id, run_id)
        except KeyError as exc:
            raise AgentRunReconciliationError("未找到这次运行，或当前成员无权查看。", status_code=404) from exc
        if not AgentRunProjection.can_view(
            run, viewer_user_id=viewer_user_id, local_diagnostic=local_diagnostic
        ):
            raise AgentRunReconciliationError("未找到这次运行，或当前成员无权查看。", status_code=404)
        if run.idempotency_key != f"assistant-turn:{turn_id}":
            raise AgentRunReconciliationError("这次运行与对话轮次不匹配。")
        turn = self.conversations.get_turn(turn_id)
        if turn is None or turn.get("conversation_id") != run.conversation_id:
            raise AgentRunReconciliationError("这次对话轮次不存在或不属于当前运行。", status_code=404)
        result = turn.get("result") if isinstance(turn.get("result"), dict) else {}
        if turn.get("status") != "completed":
            raise AgentRunReconciliationError("对话轮次尚未完成，暂不能核对运行结果。")
        if result.get("agent_run_id") != run.id:
            raise AgentRunReconciliationError("对话轮次与运行记录不匹配。")
        if run.state == "running":
            finalized = self.finalize_for(turn_id)
            if finalized is not None:
                run = finalized
            else:
                run = self.records.get_agent_run(workspace_id, run_id)
            return run
        if run.state == "succeeded":
            return run
        raise AgentRunReconciliationError("这次运行当前状态不支持重新核对。")
