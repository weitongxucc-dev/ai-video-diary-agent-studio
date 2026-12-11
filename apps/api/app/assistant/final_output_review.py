"""Evidence and write boundary for an automatic review of one original delivery."""

import json
import math

from app.creation_execution import CreationExecutionActor


OUTPUT_IDENTITY = ("producer_job_id", "artifact_id", "sha256")
FILE_REVISION = ("mtime_ns", "ctime_ns")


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
