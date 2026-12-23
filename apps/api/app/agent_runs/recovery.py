"""Idempotent reconciliation for completed assistant turns."""
from __future__ import annotations

from .contracts import AgentRun
from .projection import AgentRunProjection


class AgentRunReconciliationError(ValueError):
    def __init__(self, message: str, *, status_code: int = 409):
        super().__init__(message)
        self.status_code = status_code


class AgentRunReconciler:
    def __init__(self, *, records, conversations, finalize_for):
        self.records = records
        self.conversations = conversations
        self.finalize_for = finalize_for

    def available(self, run: AgentRun, *, viewer_user_id: str | None, local_diagnostic: bool) -> bool:
        if run.state not in {"running", "needs_confirmation"} or not AgentRunProjection.can_view(
            run, viewer_user_id=viewer_user_id, local_diagnostic=local_diagnostic
        ):
            return False
        prefix = "assistant-turn:"
        if not isinstance(run.idempotency_key, str) or not run.idempotency_key.startswith(prefix):
            return False
        turn_id = run.idempotency_key.removeprefix(prefix)
        turn = self.conversations.get_turn(turn_id)
        result = turn.get("result") if isinstance(turn and turn.get("result"), dict) else {}
        return bool(
            turn
            and turn.get("conversation_id") == run.conversation_id
            and turn.get("status") == "completed"
            and result.get("agent_run_id") == run.id
        )

    def reconcile(
        self,
        workspace_id: str,
        run_id: str,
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
        prefix = "assistant-turn:"
        if not isinstance(run.idempotency_key, str) or not run.idempotency_key.startswith(prefix):
            raise AgentRunReconciliationError("这次运行没有可核对的对话轮次。")
        turn_id = run.idempotency_key.removeprefix(prefix)
        if not turn_id:
            raise AgentRunReconciliationError("这次运行没有可核对的对话轮次。")
        turn = self.conversations.get_turn(turn_id)
        if turn is None or turn.get("conversation_id") != run.conversation_id:
            raise AgentRunReconciliationError("这次对话轮次不存在或不属于当前运行。", status_code=404)
        result = turn.get("result") if isinstance(turn.get("result"), dict) else {}
        if turn.get("status") != "completed":
            raise AgentRunReconciliationError("对话轮次尚未完成，暂不能核对运行结果。")
        if result.get("agent_run_id") != run.id:
            raise AgentRunReconciliationError("对话轮次与运行记录不匹配。")
        if run.state in {"running", "needs_confirmation"}:
            finalized = self.finalize_for(turn_id)
            if finalized is not None:
                run = finalized
            else:
                run = self.records.get_agent_run(workspace_id, run_id)
            return run
        if run.state == "succeeded":
            return run
        raise AgentRunReconciliationError("这次运行当前状态不支持重新核对。")
