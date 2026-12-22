"""Normal HTTP and permit ledger; media and resource observations are controlled."""

from dataclasses import replace
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app import clip_preview_preparation
from app.canvas import preview_size
from app.clip_preview_resource_contract import CLIP_PREVIEW_MEASUREMENT
from app.device_resource_profile import load_device_resource_profile
from app.device_runtime import DeviceRuntime, build_device_runtime
from app.granted_subprocess import ObservedCommandResources
from app.local_members import LocalMemberService
from app.member_permits import MemberDeviceAccess
from test_device_resource_profile import BACKENDS, DEVICE, profile_document, write_profile
from test_device_scheduler import Processes, Resources
from test_task_media_grants import _visual_scope_case


@pytest.mark.parametrize(("failure", "operation", "aspect_ratio"), [
    (None, "candidate", "1:1"),
    ("second_side_sampling", "candidate", "1:1"),
    ("revoked_before_execution", "candidate", "1:1"),
    (None, "AdjustVisualEffects", "1:1"),
    (None, "ChangeCrop", "1:1"),
    (None, "ChangeClipSpeed", "1:1"),
    (None, "candidate", "16:9"),
    (None, "candidate", "9:16"),
])
def test_prepare_silent_pair_through_original_http_and_permit(tmp_path, monkeypatch, failure, operation, aspect_ratio):
    main, repository, actor, _media, original_runtime, client, original_plan, _, _ = _visual_scope_case(
        tmp_path, monkeypatch, short_candidate=True, aspect_ratio=aspect_ratio)
    profile_dir = tmp_path / "device"
    temp_dir = tmp_path / "prep-temp"
    profile_dir.mkdir()
    temp_dir.mkdir()
    profile = profile_document()
    width, height = preview_size(aspect_ratio)
    if width != height:
        profile["budget"]["cpu_render"].update(max_width_px=height, max_height_px=width)
    profile["budget"]["clip_preview"] = profile["budget"]["cpu_render"].copy()
    backends = {**BACKENDS, "clip_preview": "actual-tool-identity-fixture"}
    profile["backends"] = backends
    profile_path = write_profile(profile_dir, profile)
    original_bytes = profile_path.read_bytes()

    def load():
        return load_device_resource_profile(profile_path, device=DEVICE, backend_identities=backends)

    assert load().budget.clip_preview is None
    assert load().unavailable["clip_preview"] == "clip_preview_preparation_required"
    cpu_before = load().budget.cpu_render

    from app import device_resource_configuration, device_resource_preparation

    monkeypatch.setattr(device_resource_configuration, "current_device_identity", lambda _: DEVICE)
    monkeypatch.setattr(device_resource_preparation, "backend_identity", lambda name, *args, **kwargs: backends.get(name))
    monkeypatch.setattr(clip_preview_preparation, "backend_identity", lambda name, *args, **kwargs: backends.get(name))
    monkeypatch.setattr(main, "_device_operation_budget", lambda operation: getattr(load().budget, operation))
    monkeypatch.setattr(main, "settings", replace(main.settings, device_resource_mode="normal",
        device_resource_profile_path=str(profile_path), temporary_root_path=str(temp_dir)))
    allowed = {"value": True}
    ensured = []
    def ensure(task, current_actor):
        assert (task.id, current_actor) == ("task", actor)
        ensured.append(task.id)
    def authorize(current_actor, task_id, operation, *, references, connection):
        assert (current_actor, task_id, operation) == (actor, "task", "task_media")
        assert "asset:asset" in references
        assert ensured == ["task"]
        return "ready" if allowed["value"] else "unauthorized"
    monkeypatch.setattr(main, "_task_authorizations_for_goal", lambda *args: SimpleNamespace(ensure=ensure, verdict=authorize))
    access = MemberDeviceAccess(LocalMemberService(repository.database_path))
    monkeypatch.setattr(main, "_verify_creation_identity", access.verify_identity)
    monkeypatch.setattr(DeviceRuntime, "start", lambda self: None)

    def bind(**kwargs):
        return build_device_runtime(database_path=repository.database_path, device_lock_path=tmp_path / "device.lock",
            device_access=access, registrations=kwargs["registrations"], resources=Resources(),
            processes=Processes(), dispatch_owner=kwargs["dispatch_owner"]), None

    monkeypatch.setattr(main, "bind_device_runtime", bind)
    monkeypatch.setattr(clip_preview_preparation, "_host_sample", lambda: {"available_memory_bytes": 4_000_000_000})
    measured = []
    rendered_clips = []

    actual_aspect_ratio = aspect_ratio
    def render(clip, source, output, context, *, aspect_ratio, record_resources):
        context.check()
        measured.append((output.stem, context.grant.request_id, context.grant.generation, context.deadline_monotonic))
        rendered_clips.append(clip)
        assert source.is_file() and aspect_ratio == actual_aspect_ratio
        incomplete = failure == "second_side_sampling" and output.stem == "after"
        for _ in range(2):
            record_resources(ObservedCommandResources(100_000_000, 5, not incomplete, True))
        output.write_bytes(output.stem.encode() * 1000)
        return {"silent": True, "duration_seconds": 2, "width_px": width, "height_px": height}

    monkeypatch.setattr(clip_preview_preparation, "render_granted_clip_preview", render)
    root = "/api/creation-tasks/task/timeline/candidates"
    endpoint = "/api/device/resource-preparations"
    candidate_id = str(uuid4())
    base = {"expected_timeline_version_id": "timeline", "expected_timeline_sequence": 1}
    try:
        assert client.post(root, json={**base, "candidate_id": candidate_id}).status_code == 200
        candidate = f"{root}/{candidate_id}"
        edited = client.post(f"{candidate}/edits/exact", json={
            **base, "request_id": str(uuid4()), "operation_type": "ChangeCrop",
            "clip_id": "clip_1", "crop_x": .35, "crop_y": .5, "fit_mode": "fill",
        })
        assert edited.status_code == 200, edited.text
        version = edited.json()["version"]
        request = {"request_id": str(uuid4()), "clip_id": "clip_1",
            "expected_timeline_version_id": version["id"], "expected_timeline_sequence": version["sequence"]}
        preview_url = f"{candidate}/previews"
        if operation != "candidate":
            preview_url = "/api/creation-tasks/task/edits/exact/preview"
            values = {
                "AdjustVisualEffects": {"clip_ids": ["clip_1"], "effects": {"exposure": .3}},
                "ChangeCrop": {"clip_id": "clip_1", "fit_mode": "fill", "crop_x": .2, "crop_y": .5},
                "ChangeClipSpeed": {"clip_id": "clip_1", "playback_rate": 1.5},
            }[operation]
            request = {**base, "request_id": str(uuid4()), "operation_type": operation, **values}
        unavailable = client.post(preview_url, json=request)
        assert unavailable.status_code == 503, unavailable.text
        detail = unavailable.json()["detail"]
        assert detail["code"] == "clip_preview_preparation_required" and detail["prepare_endpoint"] == endpoint
        preparation = {"request_id": str(uuid4()), "kind": detail["kind"], "shape": detail["shape"]}
        assert client.post(endpoint, json={**preparation, "shape": {**detail["shape"], "with_audio": True}}).status_code == 422
        queued = client.post(endpoint, json=preparation)
        assert queued.status_code == 200, queued.text
        original_request = queued.json()
        assert client.post(endpoint, json=preparation).json() == original_request
        request_url = f'{endpoint}/{original_request["id"]}'
        assert client.post(f"{request_url}/finalize").status_code == 409
        assert profile_path.read_bytes() == original_bytes
        with repository._connect() as conn:
            assert conn.execute("SELECT count(*) FROM device_work_requests").fetchone()[0] == 1

        if failure == "revoked_before_execution":
            allowed["value"] = False
            assert not main.device_runtime.run_once()
            assert not measured and profile_path.read_bytes() == original_bytes
            assert client.get(request_url).json()["state"] != "done"
            return

        assert main.device_runtime.run_once()
        status = client.get(request_url).json()
        assert [part[0] for part in measured] == ["before", "after"]
        assert measured[0][1:] == measured[1][1:]
        assert list(temp_dir.iterdir()) == []
        finalized = client.post(f"{request_url}/finalize")
        assert finalized.status_code == 200, finalized.text
        if failure:
            assert status["failure_code"] == "device_preparation_sampling_incomplete"
            assert not finalized.json()["profile_published"]
            assert profile_path.read_bytes() == original_bytes
            return

        assert status["state"] == "done" and finalized.json()["profile_published"]
        current = load()
        assert current.budget.cpu_render == cpu_before
        assert (current.budget.clip_preview.max_width_px, current.budget.clip_preview.max_height_px) == (width, height)
        assert current.budget.clip_preview.max_output_bytes == 22_000
        assert current.budget.clip_preview.additional_memory_bytes == 200_000_000
        evidence_path = profile_dir / "resource-profile-evidence" / f'{current.evidence["clip_preview"]["reference"]}.json'
        evidence = json.loads(evidence_path.read_bytes())
        assert evidence["method"] == CLIP_PREVIEW_MEASUREMENT
        assert evidence["observations"]["request_id"] == original_request["id"]
        assert evidence["observations"]["generation"] == measured[0][2]
        assert set(evidence["observations"]["sides"]) == {"before", "after"}
        assert repository.get_creation_task_montage_plan("local", "task") == original_plan
        if operation != "candidate":
            # Exact previews keep the original preflight refusal in their
            # receipt history. An explicit new preview uses the measured scope.
            assert client.post(preview_url, json=request).json() == unavailable.json()
            request = {**request, "request_id": str(uuid4())}
            assert rendered_clips[0] != rendered_clips[1]
        submitted = client.post(preview_url, json=request)
        assert submitted.status_code == 202, submitted.text
        job_id = submitted.json()["job_id"]
        assert client.post(preview_url, json=request).json()["job_id"] == job_id
    finally:
        runtime = main.device_runtime
        if runtime is not None and runtime is not original_runtime:
            runtime.stop(0)
        original_runtime.stop(0)
        client.close()
