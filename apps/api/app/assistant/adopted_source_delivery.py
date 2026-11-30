"""Host continuation for explicitly unchanged, already adopted source cuts."""
import time

from starlette.exceptions import HTTPException

from app.assistant.failures import AssistantUnavailable, FAILURE_TOOL_FAILED
from app.assistant.task_business_errors import TaskBusinessRejected
from app.assistant.turn_control import AssistantStopped
from app.creation.execution_control import ExecutionControlRejected
from app.creation_execution import KIND as CREATION_EXECUTION_KIND
from app.device_runtime import RuntimeUnavailable


def adopted_source_delivery_receipt(production, conversations, goal, *, connection=None):
    adoption = goal.get("creation_adoption") or {}
    if adoption.get("kind") != "source_task" or goal.get("revision") != 0:
        return None
    frozen = conversations.read_source_task_input(
        goal["workspace_id"], goal["member_id"], adoption["request_id"], connection=connection)
    if frozen is None or frozen["source"] != adoption["source"]:
        return None
    intent = frozen["payload"].get("delivery_intent")
    if intent is None:
        return None
    saved = production.execution_records.get_task_event(
        goal["workspace_id"], adoption["event_id"], connection=connection)
    receipt = saved.payload["receipt"]
    if (saved.event_type != "source_task_created" or saved.task_id != goal["task_id"]
            or saved.payload["source"] != frozen["source"] or receipt["request_id"] != adoption["request_id"]
            or receipt.get("delivery_intent") != intent):
        return None
    return receipt


def adopted_source_delivery_action(production, conversations, goal, event, *, connection=None):
    adoption = goal.get("creation_adoption") or {}
    if not ((event.get("phase") == "creation" and event.get("status") == "confirmed"
             and event.get("source_task_event_id") == adoption.get("event_id"))
            or event.get("phase") == "execution"):
        return None
    receipt = adopted_source_delivery_receipt(production, conversations, goal, connection=connection)
    return receipt["delivery_intent"] if receipt is not None else None


def _unavailable(reason, detail=None):
    failure = AssistantUnavailable(f"原片已采用，{reason}", cause=FAILURE_TOOL_FAILED)
    failure.business_failure = detail
    return failure


def continue_adopted_source(business, binding, event, stopped):
    """Use the same preflight, original-input guard and execution owner as Pi."""
    deadline = time.monotonic() + 120

    def check(connection=None):
        if stopped.is_set():
            raise AssistantStopped("原制作仍可按原请求回查。")
        actor, task, goal, origin, _ = business.check(binding, stopped, deadline, connection=connection)
        receipt = adopted_source_delivery_receipt(business.production, business.conversations, goal, connection=connection)
        if receipt is None or receipt["delivery_intent"] != "render_adopted":
            raise TaskBusinessRejected("原输入没有当前版本的直接出片授权")
        return actor, task, goal, origin, receipt

    def guard_new_start(connection):
        _, task, _, _, _ = check(connection)
        # Another entry point can submit after the read-only preflight.
        if connection.execute("SELECT 1 FROM job_runs WHERE workspace_id=? AND task_id=? AND kind=? LIMIT 1",
                              (task.workspace_id, task.id, CREATION_EXECUTION_KIND)).fetchone() is not None:
            raise TaskBusinessRejected("当前作品已有制作作业，未提交新的制作。", kind="conflict")

    try:
        actor, task, goal, origin, saved = check()
        if event.get("base_version_id") != saved["timeline_version_id"]:
            raise TaskBusinessRejected("作业已离开原片采用版本，须核对当前作品。", kind="conflict")
        if event["phase"] == "execution":
            execution = business.read_execution(goal, actor, job_id=event["job_id"])
            return _execution_reply(execution, completed_event=True)
        if task.current_timeline_version_id != saved["timeline_version_id"]:
            raise TaskBusinessRejected("原采用版本已变化，未提交制作。", kind="conflict")
        original = business.read_execution(goal, actor)
        if original["job"] is not None:
            return _execution_reply(original)
        if business.execution.execution.latest(task.workspace_id, task.id) is not None:
            raise TaskBusinessRejected("当前作品已有其他来源的制作作业，未提交新的制作。", kind="conflict")
        preview = business.execution.preview(task.workspace_id, task.id, actor_for=lambda: actor)
        requirements = preview["requirements"]
        if not requirements["can_continue"]:
            raise _unavailable(requirements["continuation_blocker"] or "当前制作条件尚未就绪。")
        check()
        result = business.execute_creation("start_creation_execution", {"payload": {
            "script_id": preview["script_id"], "input_digest": preview["input_digest"], "requirements_confirmed": True,
        }}, actor, task, goal, {**origin, "assistant_turn_id": binding["turn_id"]}, guard_new_start)
        return _execution_reply(result)
    except (TaskBusinessRejected, ExecutionControlRejected, RuntimeUnavailable, HTTPException) as exc:
        detail = getattr(exc, "detail", None)
        reason = detail.get("reason", str(exc)) if isinstance(detail, dict) else detail or str(exc)
        raise _unavailable(reason, detail if isinstance(detail, dict) else None) from exc


def _execution_reply(execution, *, completed_event=False):
    job = execution.get("job") or {}
    state = job.get("status")
    if state == "succeeded" and execution.get("video_ready") and execution.get("output_version"):
        reply = "成片已生成，可以在作品中播放和导出。"
    elif state == "queued":
        reply = "已按原委托提交制作。" + (execution.get("waiting_reason") or "成片仍在排队。")
    elif state == "running":
        reply = "原制作作业正在运行，成片生成后可在同一作品中查看。"
    elif state == "failed":
        reply = "原制作作业未完成。" + (job.get("failure_reason") or "可在作品中查看原因。")
    else:
        reply = "已核对原制作作业，当前成片仍待核验。"
    return reply, {"kind": "adopted_source_delivery", "job_id": job["id"]} if completed_event else None
