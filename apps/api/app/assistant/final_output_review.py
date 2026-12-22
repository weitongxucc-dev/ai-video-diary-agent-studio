"""Evidence and write boundary for an automatic review of one original delivery."""

import json
import math
import re

from app.creation_execution import CreationExecutionActor


OUTPUT_IDENTITY = ("producer_job_id", "artifact_id", "sha256")
FILE_REVISION = ("mtime_ns", "ctime_ns")


# Classify the entire original request, never a tool name or a fragment of
# assistant text. Named sample points, repairs, judgements and follow-ups
# need more than a receipt for bounded frames.
_EXPORT = r"(?:重新)?(?:(?:导出|输出)(?:当前剪辑|当前版本|这版成片|成片|视频)?|(?:生成|制作)(?:成片|视频))"
_SAMPLE = r"(?:(?:导出|输出|生成|制作)(?:成片|视频)?(?:并|后|再|并且))?(?:实际)?抽查(?:当前)?成片(?:的?画面)?"


def output_request(message):
    text = message.strip()
    for kind, pattern in (("export", _EXPORT), ("sample", _SAMPLE)):
        if re.fullmatch(r"(?:请)?(?:帮我)?(?:只)?(?:实际)?" + pattern + r"[。！!]?", text):
            return kind
    return None


def verified_output_report(goal, event, version, review):
    """Only the host's current read and a matching persisted proof can end a goal."""
    if (not review or goal.get("revision", 0) or goal.get("source_input_id") or goal.get("creation_adoption")
            or event.get("status") != "succeeded" or event.get("task_id") != goal["task_id"]):
        return None
    target = review.get("target") or {}
    if (not target.get("sha256") or not target.get("artifact_id") or not target.get("producer_job_id")
            or event.get("result_version_id", version["timeline_version_id"]) != version["timeline_version_id"]
            or target.get("task_id") != goal["task_id"]
            or any(target.get(key) != version[key] for key in ("timeline_version_id", "timeline_sequence"))):
        return None
    intent = output_request(goal["original_instruction"])
    if intent == "export" and event.get("phase") == "execution" and review["state"] == "no_receipt":
        job = goal.get("production_result") or {}
        if (job.get("video_ready") is True and job.get("status") == "succeeded"
                and job.get("job_id") == target["producer_job_id"] == event.get("job_id")
                and job.get("timeline_version_id") == target["timeline_version_id"]):
            return {"status": "production_completed", "reason": "output_not_checked",
                    "reply": "成片已生成，可以查看或保存。", "steps": [], "execution": None}
    if intent != "sample" or review["state"] != "sampled":
        return None
    checkpoint = goal.get("completed_output_checkpoint") or {}
    if (checkpoint.get("status") != "completed" or checkpoint.get("scope") != "production_and_output_observation"
            or checkpoint.get("job_id") != target["producer_job_id"]
            or checkpoint.get("timeline_version_id") != target["timeline_version_id"]
            or checkpoint.get("sha256") != target["sha256"]):
        return None
    sample = review["receipts"][0]
    if (sample.get("status") != "succeeded" or sample["job_id"] != checkpoint.get("observation_job_id")
            or not confirmed_samples(sample.get("result"), target, sample["job_id"])):
        return None
    if (event.get("phase") == "observation" and event.get("result_kind") == "observation"
            and event.get("job_id") == sample["job_id"] or event.get("phase") == "execution"
            and event.get("job_id") == target["producer_job_id"]):
        return {"status": "output_checked", "reason": "bounded_output_checkpoint_completed",
                "reply": "成片已生成，实际画面抽查已完成。请在作品中查看采样结果和未检查的范围。",
                "steps": [], "execution": None}
    return None


def review_facts(owner, goal, task, version, output, actor):
    records = owner.production.execution_records
    jobs, claims = records.final_observation_request_rows(
        task.workspace_id, task.id, goal["member_id"], version.id, version.sequence)
    identity = {key: output[key] for key in OUTPUT_IDENTITY}
    target = {"task_id": task.id, "timeline_version_id": version.id, "timeline_sequence": version.sequence, **identity}
    located = set()
    pending = []
    sampled = []
    for row in jobs:
        start = json.loads(row["payload_json"])
        args = start["arguments"]
        request_id = args["payload"].get("request_id")
        if request_id:
            located.add(request_id)
        frozen = start["input_facts"]["output"]
        if frozen != output:
            continue
        if CreationExecutionActor.from_event(task.workspace_id, start) != actor:
            continue
        source = args.get("_typed_source") or {}
        if (source.get("workspace_id"), source.get("task_id"), source.get("member_id"), source.get("conversation_id")) != (
                task.workspace_id, task.id, goal["member_id"], goal["conversation_id"]):
            continue
        if not source.get("assistant_turn_id") or not owner.source_belongs_to_goal(goal, source):
            continue
        fact = {"job_id": row["id"], "status": row["status"], **({"request_id": request_id} if request_id else {})}
        result = json.loads(row["result_json"]).get("result") if row["result_json"] else None
        if row["status"] == "succeeded" and confirmed_samples(result, target, row["id"]):
            sampled.append({**fact, "result": result})
        else:
            pending.append(fact)
    unknown = []
    for row in claims:
        claim = json.loads(row["payload_json"])
        request_id = claim["request_id"]
        if request_id in located:
            continue
        turn_id = claim["inputs"].get("assistant_turn_id")
        bound = owner.conversations.get_task_goal(turn_id) if turn_id else None
        if bound and bound["original_turn_id"] != goal["original_turn_id"]:
            continue
        receipt = json.loads(row["result_json"]) if row["result_json"] else None
        # Only a settled rejection that explicitly has no side effect can
        # rule out a job when a claim exists without a start.
        if (receipt and receipt["status_code"] >= 400
                and receipt.get("response", {}).get("submission_effect") == "not_submitted"):
            continue
        # The claim can survive a loss before the start is stored. Its final
        # bytes are unknown, so it cannot prove sampling or absence.
        unknown.append({"request_id": request_id, "status": "result_unknown"})
    proof = {"target": target, "file_revision": {key: output[key] for key in FILE_REVISION}}
    if sampled:
        return {"state": "sampled", **proof, "receipts": sampled[:1]}
    if pending or unknown:
        return {"state": "read_original", **proof, "receipts": (pending + unknown)[:1]}
    return {"state": "no_receipt", **proof, "receipts": []}


def confirmed_samples(result, target, observation_job_id):
    if not result:
        return False
    if (result.get("observation_id") != observation_job_id
            or result.get("output_role") != "composed_output"
            or result.get("target", {}).get("kind") != "final"
            or result.get("measurement_scope") != "actual_output_bounded_frames"
            or any(result.get(key) != target[key] for key in ("task_id", "timeline_version_id", "timeline_sequence"))
            or any((result.get("output") or {}).get(key) != target[key] for key in OUTPUT_IDENTITY)):
        return False
    return any(type(timestamp) in (int, float) and math.isfinite(timestamp) and timestamp >= 0
        for item in result.get("samples", []) if (timestamp := item.get("frame_timestamp_seconds")) is not None)


def bind_review_observation(handler, source, review):
    """Apply the same frozen target from the first tool dispatch, through persistence."""
    input_keys = ("input_id", "input_turn_id", "goal_revision")
    original_input = tuple(source.get(key) for key in input_keys)
    attempted_request = None

    def invoke(operation, arguments, **kwargs):
        nonlocal attempted_request
        active = kwargs["source_binding"]
        if operation != "observe_task_output" or tuple(active.get(key) for key in input_keys) != original_input:
            return handler(operation, arguments, **kwargs)
        payload = arguments.get("payload") or {}
        request_id = payload.get("request_id")
        target = review.get("target") or {}
        if (review["state"] != "no_receipt" or not request_id or arguments.get("task_id") != target["task_id"]
                or payload.get("target") != {"kind": "final"}
                or payload.get("expected_timeline_version_id") != target["timeline_version_id"]
                or payload.get("expected_timeline_sequence") != target["timeline_sequence"]
                or attempted_request not in (None, request_id)):
            return {"ok": False, "failure": {"status_code": 409, "error": "original_output_review_conflict",
                "reason": "成片观察未提交。请核对原成片版本及其原观察回执。",
                "stage": "host_business", "submission_effect": "not_submitted"}}
        attempted_request = request_id
        frozen = {**{key: target[key] for key in OUTPUT_IDENTITY}, **review["file_revision"]}
        return handler(operation, {**arguments, "frozen_output": frozen}, **kwargs)

    return invoke
