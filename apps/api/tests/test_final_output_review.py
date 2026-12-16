"""The review inventory follows the sealed final output, not recent observations."""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.assistant.final_output_review import bind_review_observation, review_facts
from app.assistant.goal_readiness_use_case import GoalReadinessUseCase
from app.creation.contracts import JobRun, TaskEvent
from app.models import utc_now
from app.task_audio import TASK_MEDIA_KIND
from test_task_media_grants import case


def test_only_original_final_file_evidence_authorizes_review_or_reports_samples(tmp_path):
    repo, actor, *_ = case(tmp_path)
    task = repo.task_records.get_creation_task("local", "task")
    version = SimpleNamespace(id="delivery", sequence=2)
    goal = {"original_turn_id": "initial", "member_id": actor.member_id, "conversation_id": "conversation"}
    owner = SimpleNamespace(production=repo,
        conversations=SimpleNamespace(get_task_goal=lambda turn: goal if turn == "original-assistant-turn" else None),
        source_belongs_to_goal=lambda goal, source: source["assistant_turn_id"] == "original-assistant-turn")
    output = {"artifact_id": "mp4", "producer_job_id": "production", "sha256": "current-sha",
              "mtime_ns": 1, "ctime_ns": 2}
    target = {"task_id": task.id, "timeline_version_id": version.id, "timeline_sequence": version.sequence,
              **{key: output[key] for key in ("producer_job_id", "artifact_id", "sha256")}}
    source = {"workspace_id": task.workspace_id, "task_id": task.id, "member_id": actor.member_id,
              "conversation_id": goal["conversation_id"], "assistant_turn_id": "original-assistant-turn"}

    def append(event_id, event_type, job_id, payload):
        repo.execution_records.append_task_event(TaskEvent(event_id, task.workspace_id, task.id,
            job_id, event_type, payload, utc_now()))

    def claim(target_kind="final"):
        request_id = uuid4()
        repo.execution_records.claim_edit_request(task, actor.member_id, request_id, "observation", {
            "expected_timeline_version_id": version.id, "expected_timeline_sequence": version.sequence,
            "target": {"kind": target_kind}, "assistant_turn_id": source["assistant_turn_id"], "request_id": str(request_id)})
        return str(request_id)

    def start(job_id, request_id, *, kind="final", version_id=version.id, sealed=output, bound=source):
        repo.job_records.create_job_run(JobRun(job_id, task.workspace_id, task.id, TASK_MEDIA_KIND, job_id, "digest"))
        append(f"event_{job_id}_start", "task_media_submitted", job_id, {
            "operation": "output_observation", "result_kind": "observation", **actor.identity_payload(),
            "arguments": {"payload": {"target": {"kind": kind}, "request_id": request_id}, "_typed_source": bound},
            "input_facts": {"base_version_id": version_id, "timeline_sequence": version.sequence, "output": sealed},
        })

    def review():
        return review_facts(owner, goal, task, version, output, actor)

    start("old-version", None, version_id="older")
    start("old-file", claim(), sealed={**output, "sha256": "other-sha"})
    start("other-producer", claim(), sealed={**output, "producer_job_id": "other"})
    start("same-version-preview", claim("media_job"), kind="media_job")
    start("different-goal", None, bound={**source, "conversation_id": "other"})
    assert review()["state"] == "no_receipt"

    request = claim()
    assert review()["state"] == "read_original"
    assert review()["receipts"] == [{"request_id": request, "status": "result_unknown"}]
    start("actual-observation", request)
    assert review()["receipts"] == [{"job_id": "actual-observation", "request_id": request, "status": "queued"}]
    repo.job_records.claim_job_run(task.workspace_id, "actual-observation")
    repo.job_records.finish_job_run(task.workspace_id, "actual-observation", status="succeeded", output_refs=[])
    result = {"observation_id": "actual-observation", "task_id": task.id,
        "timeline_version_id": version.id, "timeline_sequence": version.sequence,
        "measurement_scope": "actual_output_bounded_frames", "target": {"kind": "final"},
        "output_role": "composed_output", "output": {key: target[key] for key in ("artifact_id", "producer_job_id", "sha256")},
        "samples": [{"frame_timestamp_seconds": time} for time in (0.3, 1.0, 1.7)]}
    append("event_actual-observation_result", "task_media_result", "actual-observation", {"result": result})
    assert review()["state"] == "sampled"
    assert review()["receipts"][0]["result"] == result


@pytest.mark.parametrize("difference", [None, "other execution", "other digest", "other version", "preview", "unproved inner job"])
def test_review_follows_the_published_inner_render_from_the_original_execution(difference):
    task = SimpleNamespace(id="task", workspace_id="local", current_timeline_version_id="delivery")
    actor = SimpleNamespace(member_id="owner")
    output = {"artifact_id": "mp4", "producer_job_id": "render", "sha256": "actual-sha",
              "logical_ref": "artifacts/preview.mp4", "mtime_ns": 1, "ctime_ns": 2}
    version = SimpleNamespace(id="delivery", sequence=2, task_id=task.id, workspace_id=task.workspace_id,
        parent_version_id="edit", snapshot={"creation_render_request_id": "request",
            "render_input_timeline_version_id": "edit", "render_input_digest": "inputs",
            "output_refs": [output["logical_ref"]], "transform_run_id": "transform",
            "montage": {"status": "rendered", "output_path": output["logical_ref"]}})
    artifact = SimpleNamespace(task_id=task.id, kind="rendered_video", logical_ref=output["logical_ref"],
        sha256=output["sha256"], producer_job_id="render")
    transform = SimpleNamespace(task_id=task.id, job_id="render", transform_type="montage_render",
        status="succeeded", input_digest="inputs", output_refs=[artifact.logical_ref])
    job = SimpleNamespace(id="render", task_id=task.id, kind="creation_task_montage_render",
        status="succeeded", input_digest="inputs", output_refs=[artifact.logical_ref])
    records = SimpleNamespace(get_artifact_record=lambda _, key: {"mp4": artifact}[key],
        final_observation_request_rows=lambda *_: ([], []))
    repo = SimpleNamespace(execution_records=records,
        goal_render_request_row=lambda _, key: {"request": {"state": "done", "owner_id": "execution"}}[key],
        lineage_records=SimpleNamespace(get_transform_run=lambda _, key: {"transform": transform}[key]),
        job_records=SimpleNamespace(get_job_run=lambda _, key: {"render": job}[key]))
    binding = {"kind": "composed_output"}
    producer = "execution"
    if difference == "other execution":
        producer = "other"
    elif difference == "other digest":
        output["sha256"] = "another-file"
    elif difference == "other version":
        task.current_timeline_version_id = "newer-delivery"
    elif difference == "preview":
        binding = {"kind": "composed_preview"}
    elif difference == "unproved inner job":
        transform.job_id = "other-render"
    readiness = GoalReadinessUseCase(
        projection_for=lambda: SimpleNamespace(production=repo), business_for=None, read_timeline=None,
        read_script=None, completed_sources=None, read_request=None, read_media=None, read_execution=None,
        verify_resume=None, observations=None, registered_output=lambda *_: (None, output, binding),
        read_plan=None, read_subtitles=None, safe_text=None)
    goal = {"member_id": actor.member_id}

    review = readiness.final_output_review(goal, task, version, actor, producer, execution_event=True)

    if difference is None:
        assert review["state"] == "no_receipt"
        assert review["target"] == {"task_id": "task", "timeline_version_id": "delivery", "timeline_sequence": 2,
            "producer_job_id": "render", "artifact_id": "mp4", "sha256": "actual-sha"}
        assert readiness.final_output_review(goal, task, version, actor, producer)["state"] == "unknown"
    else:
        assert review == {"state": "unknown"}


@pytest.mark.parametrize("state", ["no_receipt", "read_original", "unknown", "sampled"])
def test_first_tool_dispatch_uses_the_same_frozen_target_and_cannot_create_another_request(state):
    calls = []
    binding = {"input_id": "first", "input_turn_id": "turn", "goal_revision": "1"}
    target = {"task_id": "task", "timeline_version_id": "v2", "timeline_sequence": 2,
              "producer_job_id": "render", "artifact_id": "mp4", "sha256": "original"}
    file_revision = {"mtime_ns": 123, "ctime_ns": 456}

    def owner(operation, arguments, **_kwargs):
        calls.append((operation, arguments))
        return {"ok": True}

    invoke = bind_review_observation(owner, binding, {"state": state, "target": target, "file_revision": file_revision})
    payload = {"target": {"kind": "final"}, "request_id": "original-request",
               "expected_timeline_version_id": "v2", "expected_timeline_sequence": 2}
    def send(**updates):
        return invoke("observe_task_output", {"task_id": "task", "payload": {**payload, **updates}},
            source_binding=binding)

    assert send(expected_timeline_version_id="v3")["failure"]["submission_effect"] == "not_submitted"
    receipt = send()
    if state == "no_receipt":
        assert receipt["ok"]
        assert calls[0][1]["frozen_output"] == {
            "producer_job_id": "render", "artifact_id": "mp4", "sha256": "original", **file_revision}
        assert not send(request_id="another")["ok"]
    else:
        assert not receipt["ok"] and not calls
    assert invoke("read_task_observation_request", {"request_id": "original-request"}, source_binding=binding)["ok"]
    assert invoke("observe_task_output", {"task_id": "task", "payload": payload},
        source_binding={**binding, "input_id": "explicit-new-input", "goal_revision": "2"})["ok"]
    assert "frozen_output" not in calls[-1][1]


def test_resuming_original_success_without_job_id_preserves_bound_execution():
    from app.assistant.goal_readiness_use_case import GoalReadinessUseCase
    from app.assistant_goal_continuation import GoalResultProjection

    event = {"phase": "creation_resume", "task_id": "task"}
    prior_execution = {"video_ready": True, "job": {"id": "original-job", "status": "succeeded"}}
    task = SimpleNamespace(id="task", workspace_id="local", stage="review", output_ready=True,
                           current_timeline_version_id="delivery")
    version = SimpleNamespace(id="delivery", sequence=2)
    actor = SimpleNamespace(member_id="owner")
    owner = SimpleNamespace(
        verify_version=lambda *_: None, pending_preview=lambda *_: None, removed_references=lambda *_: [],
        needs_media_receipt=GoalResultProjection.needs_media_receipt, adopted_operation=lambda *_: (None, None, []),
        deferred_edit_execution=lambda *_: None, ready=GoalResultProjection.ready, output_observation=lambda *_: None)
    business = SimpleNamespace(original=lambda _: (actor, task, {}))
    readiness = GoalReadinessUseCase(
        projection_for=lambda: owner, business_for=lambda: business, read_timeline=lambda *_: version,
        read_script=None, completed_sources=lambda *_: [], read_request=None, read_media=None, read_execution=None,
        verify_resume=lambda *_args, **_kwargs: {"status": "ready", "facts": {"execution_status": prior_execution}},
        observations=lambda *_: {}, registered_output=None, read_plan=None, read_subtitles=None, safe_text=None)
    goal = {"workspace_id": "local", "task_id": "task", "member_id": "owner", "request_context": {"target_snapshot": {}}}

    fresh = readiness.verify(goal, event)
    assert fresh["status"] == "ready"
    assert fresh["production_result"]["job_id"] == "original-job"
    assert fresh["facts"]["execution_status"] == prior_execution
    assert "final_output_review" not in fresh["facts"]
