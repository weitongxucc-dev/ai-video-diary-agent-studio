"""A typed checkpoint fixture exercises the persisted source proof without decoding."""
from dataclasses import replace
from datetime import timedelta
import hashlib
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.artifact_store import ArtifactStore
from app.creation.assembly_manifest import plan_audio_assembly
from app.creation.execution_control import CreationExecutionControl
from app.creation.contracts import ArtifactRecord, JobRun, TransformRun
from app.creation.source_task_use_case import (
    SourceRevisionRecoveryCommand, SourceTaskCommand, SourceTaskConflict, SourceTaskUseCase,
    resolve_adopted_manual_source,
)
from app.creation_execution import CreationExecutionActor
from app.device_scheduler import DeviceScheduler
from app.local_members import LocalMemberService
from app.material_ingestion import MaterialHashOwnerVerifier, MaterialIngestionService
from app.material_probe import parse_ffprobe_output
from app.material_scene import SceneWindowFacts
from app.materials.discovery_store import DiscoveryStore
from app.media.picture_preview import PicturePreviewRenderer
from app.models import utc_now
from app.montage import creation_task_montage_plan_from_payload
from app.production import ProductionRepository
from app.task_audio import TaskAudio
from test_material_probe import _Processes, _Resources, probe_payload


@pytest.fixture
def analysed_source(tmp_path):
    root = tmp_path / "library"
    root.mkdir()
    path = root / "original.mp4"
    path.write_bytes(b"registered synthetic checkpoint fixture")
    repo = ProductionRepository(tmp_path / "media.sqlite3", root)
    member = LocalMemberService(repo.database_path).add_member("original owner")
    actor = CreationExecutionActor("local", member.member_id)
    repo.material_source_files.bind_material_ingestion("local", expected_directory=str(root))
    repo.material_source_files.confirm_material_copy_complete(
        "local", relative_path=path.name, expected_revision=repo.material_source_files.material_copy_revision(path.stat()),
        confirmation_source="manual", verified_owner_user_id=actor.member_id,
    )
    scheduler = DeviceScheduler(repo.database_path, tmp_path / "device.lock",
        owners=MaterialHashOwnerVerifier(repo), resources=_Resources(), processes=_Processes())
    service = MaterialIngestionService(repo, execution_mode="scheduled", scheduler=scheduler, stable_seconds=0)
    try:
        service.discover_and_submit_hashes()
        service.discover_and_submit_hashes()
        ingress = scheduler.pick_and_grant()
        assert ingress is not None and service.run_granted_hash(ingress)
        probe = scheduler.pick_and_grant()
        assert probe is not None
        candidate = repo.probe_records.material_probe_candidate_for_grant(probe)
        metadata = parse_ffprobe_output(probe_payload())
        scheduler.complete_unit(probe, checkpoint_database_path=repo.database_path,
            checkpoint_write=lambda conn, active: repo.probe_records.commit_material_probe(conn, active, candidate, metadata))
        service.submit_pending_scene_windows()
        scene = scheduler.pick_and_grant()
        assert scene is not None
        candidate = repo.scene_records.material_scene_candidate_for_grant(scene)
        facts = SceneWindowFacts(candidate.window, ())
        scheduler.complete_unit(scene, checkpoint_database_path=repo.database_path,
            checkpoint_write=lambda conn, active: repo.scene_records.commit_material_scene(conn, active, candidate, facts))
    finally:
        scheduler.close()
    asset = repo.get_asset("local", candidate.asset_id)
    command = SourceTaskCommand(str(uuid4()), asset.id, asset.updated_at, .25, 2.5, "原声",
                                "16:9", True)
    return repo, path, actor, SourceTaskUseCase(repo, lambda _: "ready"), command


def test_manual_adoption_binds_same_current_authority_checkpoints_and_ranges(analysed_source):
    repo, path, actor, case, command = analysed_source
    receipt = case.create(command, actor)
    task = repo.task_records.get_creation_task("local", receipt["task_id"])
    plan = repo.plan_records.get_creation_plan("local", task.plan_id)
    montage = creation_task_montage_plan_from_payload(repo.get_creation_task_montage_plan("local", task.id))
    proof = resolve_adopted_manual_source(repo, task, plan, actor)
    assert proof.video(montage.clips[0]) == Path(path)
    original, = montage.audio_timeline.tracks[0].clips
    assert proof.audio([original]) == path
    with pytest.raises(PermissionError):
        proof.video(replace(montage.clips[0], source_end_seconds=3))
    with pytest.raises(PermissionError):
        proof.audio([original.model_copy(update={"source_start_ms": 0})])
    with pytest.raises(PermissionError):
        resolve_adopted_manual_source(repo, task, plan, None)
    assert case.create(command, actor) == receipt
    assert repo.get_asset("local", command.asset_id).analysis_status == "blocked"
    with repo._connect() as conn:
        conn.execute("DELETE FROM material_analysis_checkpoints WHERE unit_key LIKE 'scene-window:v1:%'")
    with pytest.raises(PermissionError, match="检查点"):
        resolve_adopted_manual_source(repo, task, plan, actor)


def test_ready_source_returns_to_normal_render_validation_after_revision_recovery(analysed_source):
    repo, path, actor, case, command = analysed_source
    receipt = case.create(command, actor)
    task = repo.task_records.get_creation_task("local", receipt["task_id"])
    plan = repo.plan_records.get_creation_plan("local", task.plan_id)
    version = repo.timeline_records.get_timeline_version("local", task.current_timeline_version_id)
    asset = repo.get_asset("local", command.asset_id)
    signature = path.stat()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    DiscoveryStore(repo._connect).save_receipt("local", actor.member_id, digest, {
        "path": str(path), "asset_id": asset.id,
        "revision": [signature.st_dev, signature.st_ino, signature.st_size, signature.st_mtime_ns,
                     signature.st_ctime_ns],
    })
    ready = replace(asset, analysis_status="ready", updated_at=asset.updated_at + timedelta(seconds=1))
    repo._save_asset(ready)
    with pytest.raises(ValueError, match="修订已变化"):
        resolve_adopted_manual_source(repo, task, plan, actor)
    unverified_plan = replace(plan, source_media={
        **plan.source_media, "asset_updated_at": ready.updated_at.isoformat(),
    })
    with pytest.raises(PermissionError, match="复核绑定"):
        resolve_adopted_manual_source(repo, task, unverified_plan, actor)

    recovery = SourceRevisionRecoveryCommand(str(uuid4()), version.id, version.sequence, asset.id,
        asset.updated_at, ready.updated_at)
    assert case.recover_revision(task.id, recovery, actor)["status"] == "recovered"
    recovered_plan = repo.plan_records.get_creation_plan("local", plan.id)
    assert resolve_adopted_manual_source(repo, task, recovered_plan, actor) is None
    assert case.read(command.request_id, actor) == receipt


def test_preparation_checks_authorized_audio_while_semantic_analysis_is_pending(analysed_source, tmp_path):
    repo, path, actor, case, command = analysed_source
    task = repo.task_records.get_creation_task("local", case.create(command, actor)["task_id"])
    audio = TaskAudio(repo, ArtifactStore(tmp_path / "outputs"), tmp_path)
    control = CreationExecutionControl(repo, None, SimpleNamespace(metadata=SimpleNamespace(audio_service=audio)), None)
    assert control.source_audio_needs_preparation(task, actor, lambda: {"status": "missing"})
    assert not control.source_audio_needs_preparation(task, actor, lambda: {
        "status": "verified", "max_input_bytes": path.stat().st_size, "max_input_count": 1, "max_source_duration_seconds": 120})


def test_picture_and_derived_audio_require_the_original_manual_source(analysed_source, tmp_path, monkeypatch):
    repo, path, actor, case, command = analysed_source
    receipt = case.create(command, actor)
    task = repo.task_records.get_creation_task("local", receipt["task_id"])
    plan = repo.plan_records.get_creation_plan("local", task.plan_id)
    montage = creation_task_montage_plan_from_payload(repo.get_creation_task_montage_plan("local", task.id))
    proof = resolve_adopted_manual_source(repo, task, plan, actor)
    store = ArtifactStore(tmp_path / "outputs")
    audio = TaskAudio(repo, store, tmp_path)
    graph = montage.audio_timeline
    assert audio.recording_edit_source("local", task.id, proof.reference, [graph], actor=actor) == path
    outside = graph.model_copy(deep=True)
    outside.tracks[0].clips[0].source_start_ms = 0
    with pytest.raises(PermissionError, match="区间"):
        audio.recording_edit_source("local", task.id, proof.reference, [graph, outside], actor=actor)
    renderer = PicturePreviewRenderer(repo, store, audio, None, None, verify_identity=lambda _: "ready",
        presenter_model_ids={}, output_root=tmp_path, portrait_worker_path=tmp_path, temporary_root=tmp_path)
    with pytest.raises(ValueError, match="processing"):
        renderer.qualified_picture_sources("local", task, montage, [montage], actor)
    qualified, _ = renderer.qualified_picture_sources("local", task, montage, [montage], actor, manual_source=proof)
    assert qualified == [[proof.reference, path.stat().st_size, path.stat().st_mtime_ns, path.stat().st_ctime_ns]]
    job = repo.job_records.create_job_run(JobRun("job_assembly", "local", task.id, "creation_task_execution", "test", "input"))
    manifest = plan_audio_assembly(montage.audio_timeline, 2250, workspace_id="local", task_id=task.id,
        producer_job_id=job.id, source_hashes={proof.reference: proof.sha256}, max_input_count=1)
    for unit in manifest.units:
        ref = unit.output_ref(task.id)
        repo.execution_records.create_artifact_record(ArtifactRecord(f"artifact_audio_assembly_{unit.id}", "local",
            task.id, "audio_assembly_fragment", ref, "0" * 64, 1, job.id, list(unit.input_refs)))
        repo.lineage_records.create_transform_run(TransformRun(f"transform_audio_assembly_{unit.id}", "local",
            task.id, job.id, "audio_assembly", unit.id, list(unit.input_refs), [ref], "test",
            {"manifest_digest": manifest.digest}, "succeeded", utc_now(), finished_at=utc_now()))
    assert audio._manual_assembly_sources(job, manifest, [manifest.final.id], actor=actor, manual_source=proof) == {
        unit.output_ref(task.id) for unit in manifest.units}
    get_transform = repo.lineage_records.get_transform_run

    def wrong_manifest(*args, **kwargs):
        record = get_transform(*args, **kwargs)
        return replace(record, parameters={"manifest_digest": "another-manifest"})

    monkeypatch.setattr(repo.lineage_records, "get_transform_run", wrong_manifest)
    with pytest.raises(ValueError, match="同清单"):
        audio._manual_assembly_sources(job, manifest, [manifest.final.id], actor=actor, manual_source=proof)
    with repo._connect() as conn:
        conn.execute("DELETE FROM local_members WHERE member_id=?", (actor.member_id,))
    with pytest.raises(PermissionError, match="成员"):
        resolve_adopted_manual_source(repo, task, plan, actor)


@pytest.mark.parametrize("condition", ["automated", "range", "changed-file", "missing-hash", "invalid-scene",
                                      "revoked", "wrong-revision"])
def test_manual_adoption_does_not_bypass_current_source_constraints(analysed_source, condition):
    repo, path, actor, case, command = analysed_source
    source = None
    if condition == "automated":
        source = {"kind": "assistant_turn", "selected_asset_id": command.asset_id}
    elif condition == "range":
        command = replace(command, source_end_seconds=4)
    elif condition == "changed-file":
        path.write_bytes(b"same byte count".ljust(path.stat().st_size, b" "))
    elif condition in {"missing-hash", "invalid-scene", "revoked"}:
        with repo._connect() as conn:
            if condition == "missing-hash":
                conn.execute("DELETE FROM material_analysis_checkpoints WHERE unit_key LIKE 'hash:v1:%'")
            elif condition == "invalid-scene":
                conn.execute("UPDATE material_analysis_checkpoints SET result_json='{}' WHERE unit_key LIKE 'scene-window:v1:%'")
            else:
                conn.execute("DELETE FROM local_members WHERE member_id=?", (actor.member_id,))
    else:
        command = replace(command, expected_asset_updated_at=command.expected_asset_updated_at - timedelta(seconds=1))
    with pytest.raises((SourceTaskConflict, PermissionError, ValueError)):
        case.create(command, actor, source=source)
    with repo._connect() as conn:
        assert conn.execute("SELECT count(*) FROM creation_tasks").fetchone()[0] == 0


def test_consumed_source_window_cannot_change_sound_range_or_revision(analysed_source):
    repo, path, actor, case, command = analysed_source
    source = {'kind':'conversation_input', 'member_id':actor.member_id,
        'selected_window':{'asset_id':command.asset_id,'asset_updated_at':command.expected_asset_updated_at.isoformat(),
            'start_ms':250,'end_ms':2500,'preserve_audio':True}}
    for changed in (replace(command, source_start_seconds=0), replace(command, preserve_audio=False),
                    replace(command, expected_asset_updated_at=command.expected_asset_updated_at + timedelta(seconds=1))):
        with pytest.raises(SourceTaskConflict):
            case.create(changed, actor, source=source, write_guard=lambda conn: None)
    with pytest.raises(SourceTaskConflict):
        case.create(command, actor, source=source)
    receipt = case.create(command, actor, source=source, write_guard=lambda conn: None)
    task = repo.task_records.get_creation_task('local',receipt['task_id'])
    plan = repo.plan_records.get_creation_plan('local',task.plan_id)
    assert plan.adoption['kind']=='delegated_system'
    assert resolve_adopted_manual_source(repo,task,plan,actor).path==path
