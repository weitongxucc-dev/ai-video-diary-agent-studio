"""Host continuation for explicitly unchanged, already adopted source cuts."""
from contextlib import closing, nullcontext
import json
import time

from starlette.exceptions import HTTPException

from app.assistant.failures import AssistantUnavailable, FAILURE_TOOL_FAILED
from app.assistant.inputs import list_inputs
from app.assistant.task_business_errors import TaskBusinessRejected
from app.assistant.turn_control import AssistantStopped
from app.creation.execution_control import ExecutionControlRejected
from app.creation_execution import KIND as CREATION_EXECUTION_KIND
from app.device_runtime import RuntimeUnavailable


def adopted_source_delivery_receipt(production, conversations, goal, *, connection=None):
    def read_adoption(workspace_id, event_id):
        saved = production.execution_records.get_task_event(workspace_id, event_id, connection=connection)
        return saved.event_type, saved.task_id, saved.payload

    return _read_delivery_receipt(conversations, goal, read_adoption, connection=connection)


def _read_delivery_receipt(conversations, goal, read_adoption, *, connection):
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
    saved = read_adoption(goal["workspace_id"], adoption["event_id"])
    if saved is None:
        return None
    event_type, task_id, payload = saved
    receipt = payload["receipt"]
    if (event_type != "source_task_created" or task_id != goal["task_id"]
            or payload["source"] != frozen["source"] or receipt["request_id"] != adoption["request_id"]
            or receipt.get("delivery_intent") != intent):
        return None
    return receipt


def adopted_source_delivery_action(production, conversations, goal, event, *, connection=None):
    if not _source_delivery_event(goal, event):
        return None
    receipt = adopted_source_delivery_receipt(production, conversations, goal, connection=connection)
    action = _delivery_action(event, receipt)
    if action == "save_only" and event["phase"] == "creation":
        task = production.task_records.get_creation_task(goal["workspace_id"], goal["task_id"], connection=connection)
        if task.current_timeline_version_id != receipt["timeline_version_id"]:
            return None
    return action


def _source_delivery_event(goal, event):
    adoption = goal.get("creation_adoption") or {}
    return (adoption.get("kind") == "source_task" and goal.get("revision") == 0
            and event.get("task_id") == goal["task_id"]
            and (event.get("phase") == "execution" or (event.get("phase") == "creation"
                and event.get("status") == "confirmed" and event.get("source_task_event_id") == adoption["event_id"])))


def _delivery_action(event, receipt):
    if receipt is None:
        return None
    intent, adopted_version = receipt["delivery_intent"], receipt["timeline_version_id"]
    if event["phase"] == "creation":
        if (event.get("request_id") != receipt["request_id"]
                or (event.get("base_version_id"), event.get("result_version_id")) != (adopted_version, adopted_version)):
            return None
        return intent
    if intent != "render_adopted":
        return intent
    if (event.get("base_version_id") == adopted_version and event.get("job_id")
            and event.get("status") in {"succeeded", "failed"}):
        return intent
    return None


def source_delivery_action_in_transaction(conversations, goal, event, *, connection):
    """Read the same adopted intent under the conversation writer's snapshot."""
    if not _source_delivery_event(goal, event):
        return None

    def read_adoption(workspace_id, event_id):
        row = connection.execute("SELECT event_type,task_id,payload_json FROM task_events WHERE workspace_id=? AND id=?",
                                 (workspace_id, event_id)).fetchone()
        return (row["event_type"], row["task_id"], json.loads(row["payload_json"])) if row is not None else None

    receipt = _read_delivery_receipt(conversations, goal, read_adoption, connection=connection)
    return _delivery_action(event, receipt)


def source_delivery_quality(connection, workspace_id, task_id, result_version_id):
    """Read check history for this registered output, including a late settlement."""
    if connection.execute("SELECT 1 FROM sqlite_master WHERE name='creation_task_quality_history'").fetchone() is None:
        return None
    row = connection.execute("""SELECT q.check_state,q.result_status,j.id AS job_id,j.input_digest,j.status AS job_status,
                json_extract(q.evidence,'$._source_receipt.artifact_id')=a.id
                    AND json_extract(q.evidence,'$._source_receipt.check_id')=q.check_id AS result_bound
            FROM creation_task_quality_history q
            JOIN timeline_versions v ON v.workspace_id=q.workspace_id AND v.task_id=q.task_id AND v.id=q.timeline_version_id
            JOIN artifact_records a ON a.workspace_id=q.workspace_id AND a.task_id=q.task_id
                 AND a.kind='rendered_video' AND a.logical_ref=q.source_ref AND a.sha256=q.render_ref
            LEFT JOIN creation_task_quality_checks current ON current.workspace_id=q.workspace_id AND current.task_id=q.task_id
                 AND current.check_id=q.check_id
            LEFT JOIN job_runs j ON j.workspace_id=q.workspace_id AND j.task_id=q.task_id
                 AND j.id='job_quality_' || q.check_id AND j.kind='quality_check'
            WHERE q.workspace_id=? AND q.task_id=? AND v.id=?
              AND q.source_ref=json_extract(v.snapshot_json,'$.montage.output_path')
              AND EXISTS (SELECT 1 FROM json_each(v.snapshot_json,'$.output_refs') WHERE value=a.logical_ref)
            ORDER BY current.check_id IS NULL,COALESCE(j.created_at,q.updated_at) DESC,q.check_id DESC LIMIT 1""",
            (workspace_id, task_id, result_version_id)).fetchone()
    if row is None:
        return None
    if row["check_state"] == "done":
        return row["result_status"] if row["result_bound"] else "unavailable"
    if row["check_state"] == "failed":
        return "failed"
    if (row["job_id"] is not None and connection.execute(
            "SELECT 1 FROM sqlite_master WHERE name='device_work_requests'").fetchone() is not None
            and connection.execute("""SELECT 1 FROM device_work_requests WHERE workspace_id=? AND owner_type='quality_check'
                AND owner_id=? AND input_digest=? AND (state='granted' OR (state IN ('waiting','blocked')
                AND wait_reason IS NOT 'authorization_lost' AND wait_reason IS NOT 'input_stale'
                AND wait_reason IS NOT 'dependency_unavailable' AND wait_reason IS NOT 'worker_interrupted'
                AND (? IN ('queued','running') OR (wait_reason='resource_pressure' AND retry_not_before_utc IS NOT NULL)))) LIMIT 1""",
                (workspace_id, row["job_id"], row["input_digest"], row["job_status"])).fetchone() is not None):
        return "checking"
    return "paused" if row["job_status"] == "interrupted" else None


def source_delivery_reply(quality):
    return "成片已生成，可以在作品中播放和导出。" + {
        "checking": "这版成片正在检查。",
        "clean": "这版成片的常规质检已通过。",
        "issues_found": "这版成片的常规质检发现问题，请在作品中查看结果。",
        "unavailable": "这版成片有项目未能检查，请在作品中查看结果。",
        "failed": "这版成片的常规质检未完成，请在作品中查看原因。",
        "paused": "这版成片的质检已暂停，可在作品的成片检查中查看进度。",
    }.get(quality, "暂时没有这版成片的质检结果，可在作品的成片检查中查看。")


def has_pending_source_delivery_input(conversations, goal, *, connection):
    """An accepted append can precede the revision change at consumption."""
    source_turn = (goal.get("creation_adoption") or {}).get("turn_id") or goal["original_turn_id"]
    inputs = list_inputs(connection, goal["conversation_id"], goal["workspace_id"], goal["member_id"])
    for item in inputs:
        if item["status"] != "accepted":
            continue
        if item["target_turn_id"] == source_turn:
            return True
        root = conversations._goal_root(connection, item["target_turn_id"])
        if root is not None and root["id"] == goal["original_turn_id"]:
            return True
    return False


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
        with (closing(business.conversations._connect()) if connection is None else nullcontext(connection)) as conn:
            if connection is None:
                conn.execute("BEGIN")
            actor, task, goal, origin, _ = business.check(binding, stopped, deadline, connection=conn)
            action = adopted_source_delivery_action(business.production, business.conversations, goal, event, connection=conn)
            if action != "render_adopted":
                raise TaskBusinessRejected("原输入没有当前版本的直接出片授权")
            if has_pending_source_delivery_input(business.conversations, goal, connection=conn):
                raise TaskBusinessRejected("还有补充要求等待处理，请先核对原要求。", kind="conflict")
            if event["phase"] == "creation" and task.current_timeline_version_id != event["base_version_id"]:
                raise TaskBusinessRejected("原采用版本已变化，未提交制作。", kind="conflict")
        return actor, task, goal, origin

    def guard_new_start(connection):
        _, task, _, _ = check(connection)
        # Another entry point can submit after the read-only preflight.
        if connection.execute("SELECT 1 FROM job_runs WHERE workspace_id=? AND task_id=? AND kind=? LIMIT 1",
                              (task.workspace_id, task.id, CREATION_EXECUTION_KIND)).fetchone() is not None:
            raise TaskBusinessRejected("当前作品已有制作作业，未提交新的制作。", kind="conflict")

    try:
        actor, task, goal, origin = check()
        if event["phase"] == "execution":
            execution = business.read_execution(goal, actor, job_id=event["job_id"])
            _, task, _, _ = check()
            _require_current_execution(task, event, execution)
            return _execution_reply(execution, completed_event=True)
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


def _require_current_execution(task, event, execution):
    if not source_delivery_execution_matches(event, execution, current_version_id=task.current_timeline_version_id):
        raise TaskBusinessRejected("原制作结果已变化，请重新查看当前作品。", kind="conflict")


def source_delivery_execution_matches(event, execution, *, current_version_id):
    job = execution.get("job") or {}
    result_version = event.get("result_version_id")
    if not result_version or (execution.get("task_id"), job.get("id"), job.get("status"), current_version_id) != (
            event["task_id"], event["job_id"], event["status"], result_version):
        return False
    if event["status"] != "succeeded":
        return event["status"] == "failed"
    output = execution.get("output_version") or {}
    return (execution.get("video_ready") is True and output.get("job_id") == job["id"]
            and (output.get("base_version") or {}).get("timeline_version_id") == event["base_version_id"]
            and (output.get("result_version") or {}).get("timeline_version_id") == result_version)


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
