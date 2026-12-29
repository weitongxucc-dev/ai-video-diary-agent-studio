from dataclasses import asdict, replace
from datetime import datetime, timedelta
import hashlib
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.creation.source_task_use_case import SourceRevisionRecoveryCommand
from app.materials.discovery_store import DiscoveryStore
from test_source_task_use_case import source_case as source_case  # noqa: F401


def prepare_recovery(case, receipt, *, digest=None, receive=True):
    task = case.repo.task_records.get_creation_task("local", receipt["task_id"])
    version = case.repo.timeline_records.get_timeline_version("local", task.current_timeline_version_id)
    signature = case.path.stat()
    if receive:
        store = DiscoveryStore(case.repo._connect)
        store.save_receipt("local", case.actor.member_id, digest or hashlib.sha256(case.path.read_bytes()).hexdigest(), {
            "path": str(case.path), "asset_id": case.asset.id,
            "revision": [signature.st_dev, signature.st_ino, signature.st_size, signature.st_mtime_ns, signature.st_ctime_ns],
        })
    material = case.repo.get_asset("local", case.asset.id)
    material.updated_at += timedelta(seconds=1)
    case.repo._save_asset(material)
    current = case.repo.get_asset("local", case.asset.id)
    command = SourceRevisionRecoveryCommand(str(uuid4()), version.id, version.sequence, current.id,
        datetime.fromisoformat(receipt["source_media"]["asset_updated_at"]), current.updated_at)
    return task, version, command


@pytest.fixture
def recovery_http(source_case, monkeypatch):
    case = source_case
    monkeypatch.setattr(main, "production_repo", case.repo)
    monkeypatch.setattr(main, "auth_context", SimpleNamespace(enabled=False))
    monkeypatch.setattr(main, "_require_permit_actor", lambda request, workspace: case.actor)
    monkeypatch.setattr(main, "_verify_creation_identity", case.verify)
    return case, TestClient(main.app)


def recover_payload(command):
    return {**asdict(command),
        "expected_bound_asset_updated_at": command.expected_bound_asset_updated_at.isoformat(),
        "expected_asset_updated_at": command.expected_asset_updated_at.isoformat()}


def test_recovery_roundtrips_without_changing_the_editable_version_or_original_receipt(recovery_http):
    case, client = recovery_http
    original_receipt = case.use_case.create(case.command, case.actor)
    task, version, command = prepare_recovery(case, original_receipt)
    plan = case.repo.plan_records.get_creation_plan("local", task.plan_id)
    route = f"/api/creation-tasks/{task.id}/source-revision-recoveries"
    payload = recover_payload(command)
    assert client.get(f"{route}/{command.request_id}").status_code == 404
    assert client.post(route, json={**payload, "expected_timeline_sequence": 2}).status_code == 409
    assert client.post(route, json={**payload, "source_end_seconds": 30}).status_code == 422
    assert client.post(route, json=payload, headers={"X-Assistant-Input-ID": str(uuid4())}).status_code == 409
    saved = client.post(route, json=payload)
    assert saved.status_code == 200, saved.text
    outcome = saved.json()
    assert outcome["timeline_version_id"] == version.id and outcome["timeline_sequence"] == version.sequence
    assert outcome["asset_updated_at"] == command.expected_asset_updated_at.isoformat()
    updated_plan = case.repo.plan_records.get_creation_plan("local", plan.id)
    assert updated_plan == replace(plan, updated_at=updated_plan.updated_at,
        source_media={**plan.source_media, "asset_updated_at": outcome["asset_updated_at"]})
    assert case.repo.timeline_records.list_timeline_versions("local", task.id) == [version]
    assert case.repo.task_records.get_creation_task("local", task.id) == task
    assert case.use_case.read(case.command.request_id, case.actor) == original_receipt
    case.path.unlink()
    assert client.get(f"{route}/{command.request_id}").json() == outcome
    assert client.post(route, json=payload).json() == outcome
    assert client.post(route, json={**payload, "expected_timeline_sequence": 2}).status_code == 409
    assert len(case.repo.execution_records.list_task_events("local", task.id)) == 2


@pytest.mark.parametrize("change", ["missing_proof", "different_digest", "revoke_use", "replace_file", "advance_head", "remove_member"])
def test_recovery_refuses_without_proven_current_bytes_and_writer_facts(recovery_http, monkeypatch, change):
    case, client = recovery_http
    original = case.use_case.create(case.command, case.actor)
    task, version, command = prepare_recovery(case, original, receive=change != "missing_proof",
        digest="0" * 64 if change == "different_digest" else None)

    def change_after_hash(actor):
        case.verify(actor)
        if change == "revoke_use":
            material = case.repo.get_asset("local", case.asset.id)
            material.use_state = "excluded"
            case.repo._save_asset(material)
        elif change == "replace_file":
            case.path.write_bytes(b"x" * case.path.stat().st_size)
        elif change == "advance_head":
            case.repo.timeline_records.create_timeline_version(replace(version, id="advanced", sequence=2,
                parent_version_id=version.id), expected_current_version_id=version.id)
        elif change == "remove_member":
            case.members.remove_member(actor.member_id)
        return "ready"

    route = f"/api/creation-tasks/{task.id}/source-revision-recoveries"
    monkeypatch.setattr(main, "_verify_creation_identity", change_after_hash)
    response = client.post(route, json=recover_payload(command))
    assert response.status_code == (403 if change == "remove_member" else 409), response.text
    plan = case.repo.plan_records.get_creation_plan("local", task.plan_id)
    assert plan.source_media == original["source_media"]
    assert [event.event_type for event in case.repo.execution_records.list_task_events("local", task.id)] == [
        "source_task_created"]


def test_other_member_cannot_recover_visible_work_or_read_its_receipt(recovery_http, monkeypatch):
    case, client = recovery_http
    original = case.use_case.create(case.command, case.actor)
    task, _, command = prepare_recovery(case, original)
    case.use_case.recover_revision(task.id, command, case.actor)
    actor = replace(case.actor, member_id=case.members.add_member("another member").member_id)
    monkeypatch.setattr(main, "_require_permit_actor", lambda request, workspace: actor)
    route = f"/api/creation-tasks/{task.id}/source-revision-recoveries"
    assert client.get(f"{route}/{command.request_id}").status_code == 404
    assert client.post(route, json=recover_payload(command)).status_code == 403


@pytest.mark.parametrize("file_changed", [False, True])
def test_exact_edit_only_marks_a_verified_file_with_an_outdated_binding(recovery_http, monkeypatch, file_changed):
    case, client = recovery_http
    monkeypatch.setattr(main, "local_members_service", case.members)
    with case.repo._connect() as conn:
        token = conn.execute("SELECT token FROM local_members WHERE member_id=?", (case.actor.member_id,)).fetchone()[0]
    headers = {"X-Local-Member-Token": token}
    original = case.use_case.create(case.command, case.actor)
    task, version, recovery = prepare_recovery(case, original)
    if file_changed:
        case.path.write_bytes(b"changed source bytes")
    route = f"/api/creation-tasks/{task.id}"
    edit = {"request_id": str(uuid4()), "operation_type": "TrimClip", "clip_id": "clip-source",
        "source_start_seconds": 0.5, "expected_timeline_version_id": version.id,
        "expected_timeline_sequence": version.sequence}
    refused = client.post(f"{route}/edits/exact", headers=headers, json=edit)
    assert refused.status_code == 409, refused.text
    detail = refused.json()["detail"]
    if file_changed:
        assert isinstance(detail, str)
    else:
        assert detail["error"] == "source_revision_recovery_required"
        assert detail["submission_effect"] == "not_submitted"
        restored = client.post(f"{route}/source-revision-recoveries", headers=headers, json=recover_payload(recovery))
        assert restored.status_code == 200, restored.text
    recorded = client.get(f"{route}/assistant/edit-requests/{edit['request_id']}?phase=apply", headers=headers)
    assert recorded.status_code == 200, recorded.text
    assert recorded.json()["status"] == "recorded"
    assert recorded.json()["submitted_input"] == edit
    assert recorded.json()["result_status_code"] == 409
    assert recorded.json()["result"] == {"detail": detail}
    replay = client.post(f"{route}/edits/exact", headers=headers, json=edit)
    assert replay.status_code == 409 and replay.json()["detail"] == detail
    assert case.repo.timeline_records.list_timeline_versions("local", task.id) == [version]
    assert case.repo.edit_records.list_edit_operations("local", task.id) == []


@pytest.mark.parametrize("revision_delta", [0, 1])
def test_evidence_recovery_requires_original_analysis_bytes_and_unblocks_fragment_render(recovery_http, monkeypatch, revision_delta):
    from app.creation.source_task_use_case import EvidenceCut, EvidenceSourceTaskCommand
    from app.creation.contracts import JobRun
    from app.creation_execution import CreationJobOwnerVerifier
    from app.materials.contracts import MaterialSegment
    import os
    import shutil

    case, client = recovery_http
    monkeypatch.setattr("app.creation_execution.probe_export_hardware", lambda *_args: None)
    monkeypatch.setattr("app.creation_execution.probe_original_video_copy", lambda *_args, **_kwargs: False)
    repo = case.repo
    original_signature = repo.material_source_files.material_copy_revision(case.path.stat())
    original_bytes = case.path.read_bytes()
    run = repo.material_analysis_runs.start("local", case.asset.id, source_revision=original_signature,
        source_digest=hashlib.sha256(original_bytes).hexdigest())
    repo.material_analysis_runs.finish("local", run.id, status="partial")
    segment = MaterialSegment("range", case.asset.id, 0, 5, description="原片取景",
        analysis_version=run.id, source_revision=original_signature)
    material = repo._save_asset(replace(case.asset, segments=[segment]))
    cuts = tuple(EvidenceCut(material.id, material.updated_at, segment.id, segment.version, start, end, False, "取景")
                 for start, end in [(0, 1000), (2000, 3000)])
    cmd = EvidenceSourceTaskCommand(str(uuid4()), "两个取景范围", "16:9", cuts)
    origin = {"kind": "conversation_input", "member_id": case.actor.member_id, "request_id": cmd.request_id}
    original = case.use_case.create_evidence_cut(cmd, case.actor, source=origin, write_guard=lambda _: None)
    task = repo.task_records.get_creation_task("local", original["task_id"])
    version = repo.timeline_records.get_timeline_version("local", task.current_timeline_version_id)
    pristine = case.path.with_suffix(".original")
    case.path.rename(pristine)
    shutil.copy2(pristine, case.path)
    case.path.write_bytes(b"x" * len(original_bytes))
    os.utime(case.path, ns=(pristine.stat().st_atime_ns, pristine.stat().st_mtime_ns))
    updated = repo._save_asset(replace(material, updated_at=material.updated_at + timedelta(seconds=revision_delta)))
    recovery = SourceRevisionRecoveryCommand(str(uuid4()), version.id, version.sequence, material.id,
        material.updated_at, updated.updated_at)
    route = f"/api/creation-tasks/{task.id}/source-revision-recoveries"

    def fragment_facts():
        from app.creation_execution import CpuRenderLimits
        from test_host_resource_probes import _render_budget
        # Exercise recovery for an already sealed fragment plan. New silent
        # projects can otherwise select a single video-only render.
        job = JobRun("job-fragments", "local", task.id, "creation_task_execution", "fragments", "input")
        owner = CreationJobOwnerVerifier(repo, picture_fragments=SimpleNamespace(
            manifest=lambda *_a, **_kw: {"job_id": job.id},
            next_unit=lambda *_a, **_kw: "validated-fragment",
            budget=_render_budget()),
            cpu_render_limits=CpuRenderLimits(_render_budget().max_output_bytes + 1, 1, 60))
        with repo.execution_inputs.creation_execution_read() as conn:
            plan = repo.plan_records.read_creation_plan(conn, "local", task.plan_id)
            return owner._render_facts(conn, task, plan, actor=case.actor, job=job)

    with pytest.raises(ValueError, match="修订"):
        fragment_facts()
    wrong_bytes = client.post(route, json=recover_payload(recovery))
    assert wrong_bytes.status_code == 409 and "摘要" in wrong_bytes.json()["detail"]
    shutil.copy2(pristine, case.path)
    restricted = repo._save_asset(replace(updated, use_state="not_for_automation"))
    assert client.post(route, json=recover_payload(replace(recovery, expected_asset_updated_at=restricted.updated_at))).status_code == 409
    updated = repo._save_asset(updated)
    recovery = replace(recovery, expected_asset_updated_at=updated.updated_at)
    outcome = client.post(route, json=recover_payload(recovery))
    assert outcome.status_code == 200, outcome.text
    assert client.post(route, json=recover_payload(recovery)).json() == outcome.json()
    assert fragment_facts() == "validated-fragment"
    assert repo.timeline_records.list_timeline_versions("local", task.id) == [version]
    assert case.use_case.read(cmd.request_id, case.actor) == original
    revised = repo.plan_records.get_creation_plan("local", task.plan_id).source_media["selections"]
    for before, after in zip(original["source_media"]["selections"], revised, strict=True):
        assert after == {**before, "file_signature": repo.material_source_files.material_copy_revision(case.path.stat()),
                         "asset_updated_at": updated.updated_at.isoformat()}
