from dataclasses import replace

import pytest

from app.quality_inspection import QualityCheckRepository
from test_quality_inspection_api import system as system, seed_render  # noqa: F401


@pytest.fixture(autouse=True)
def observation_metadata_guard(request, monkeypatch, tmp_path):
    if request.node.originalname not in {
        "test_observation_get_keeps_original_quality_facts_and_current_version_separate",
        "test_registered_png_can_be_observed_after_the_timeline_advances",
        "test_account_observation_discovery_requires_the_original_device",
        "test_observation_request_rejects_arbitrary_paths_and_stale_version",
        "test_reads_installed_faces_and_coverage_under_task_access",
    }:
        return None
    import subprocess
    import wave
    import app.main as main
    from app.auth import SupabaseAuthContext
    from app.config import Settings
    from app.device_runtime import DeviceRuntime
    from app.device_scheduler import DeviceScheduler
    from app.creation.quality_execution import QualityCheckUnitExecutor
    calls = []

    def forbidden(*args, **kwargs):
        calls.append("execution")
        pytest.fail("observation metadata forbids runtime, worker and media execution")

    # Autouse setup precedes the imported system fixture and its metadata seed.
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(wave, "open", forbidden)
    for name in ("start", "run_once", "wake"):
        monkeypatch.setattr(DeviceRuntime, name, forbidden)
    monkeypatch.setattr(DeviceScheduler, "pick_and_grant", forbidden)
    monkeypatch.setattr(QualityCheckUnitExecutor, "execute", forbidden)
    monkeypatch.setattr(main, "_creation_runtime", forbidden)
    monkeypatch.setattr(main, "_start_device_runtime", forbidden)
    monkeypatch.setattr(main.montage_renderer, "render", forbidden)
    monkeypatch.setattr(main.narration_generator, "generate_for_creation_task", forbidden)
    settings = Settings(database_path=str(tmp_path / "studio.sqlite"),
        video_inbox_path=str(tmp_path / "inbox"), video_output_path=str(tmp_path / "output"),
        model_root_path=str(tmp_path / "models"), temporary_root_path=str(tmp_path / "temporary"),
        draft_output_path=str(tmp_path / "drafts"), jianying_draft_root_path=str(tmp_path / "jianying"),
        obsidian_vault_path=None, hermes_radar_path=None, local_whisper_python_path=None,
        local_whisper_cli_path=None, local_whisper_model_path=None,
        supabase_url=None, supabase_publishable_key=None)
    monkeypatch.setattr(main, "settings", settings)
    monkeypatch.setattr(main, "auth_context", SupabaseAuthContext(settings))

    def verify_no_execution():
        assert calls == []

    request.addfinalizer(verify_no_execution)

    def snapshot(repository):
        with repository._connect() as connection:
            tables = [row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
            facts = {name: sorted((tuple(row) for row in connection.execute(
                'SELECT * FROM "' + name.replace('"', '""') + '"')), key=repr) for name in tables}
        tree = {str(item.relative_to(tmp_path)): item.read_bytes() if item.is_file() else None
                for item in tmp_path.rglob('*')}
        return facts, tree

    return snapshot


def test_reads_installed_faces_and_coverage_under_task_access(system, observation_metadata_guard):
    from app.font_coverage import installed_font_families
    client, repo, _, _, headers, other_token, _ = system
    before = observation_metadata_guard(repo)
    path = "/api/creation-tasks/task/observations"
    families = installed_font_families()
    assert families
    family = next(name for name in ("PingFang SC", "Noto Sans CJK SC") if name in families)
    catalogue = client.get(path, params={"font_query": "installed", "prefix": family}, headers=headers)
    assert catalogue.status_code == 200
    assert family in catalogue.json()["families"]
    params = {"font_query": "coverage", "family": family, "text": "QA 中文 Font"}
    coverage = client.get(path, params=params, headers=headers)
    assert coverage.status_code == 200
    assert coverage.json()["font_coverage"]["status"] == "covered"
    assert coverage.json()["font_coverage"]["family"] == family
    absent = client.get(path, params={**params, "family": "Missing QA Font 129"},
                        headers=headers)
    assert absent.json()["font_coverage"]["status"] == "font_unavailable"
    assert client.get(path, params={"font_query": "coverage", "family": family},
                      headers=headers).status_code == 422
    assert client.get(path, params=params, headers={"X-Local-Member-Token": other_token}).status_code == 404
    assert observation_metadata_guard(repo) == before


def test_observation_get_keeps_original_quality_facts_and_current_version_separate(system, observation_metadata_guard, monkeypatch):
    client, repo, _, checks, headers, other_token, _ = system
    publication = seed_render(system)
    old = checks.begin("local", "task", "v1", "artifacts/video.mp4", publication.sha256)
    checks.finish("local", "task", old, evidence={"status": "issues_found", "findings": [
        {"kind": "black_frame", "start_seconds": 0, "end_seconds": .5, "duration_seconds": .5,
         "detail": "实际黑帧", "clip_ids": ["clip-1"]}], "unavailable": []})
    import app.main as main
    from datetime import datetime, timedelta, timezone
    from app.creation.contracts import ArtifactRecord, JobRun, TaskEvent
    from app.production import ProductionRepository
    from app.schemas import CreationTaskObservationTarget
    from app.task_audio import TASK_MEDIA_KIND

    # Historical declarations only: no observation, preview or image generation is executed.
    actor = client.quality_actor
    other_member = main.local_members_service.resolve_member(other_token).member_id
    _path, current_output, _binding = main._registered_observation_output(
        'local', 'task', CreationTaskObservationTarget(kind='final'), actor)
    when = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def declare_job(identity, operation, member_id, base_version_id, created_at, *, succeeded=False):
        job = repo.job_records.create_job_run(JobRun(identity, 'local', 'task', TASK_MEDIA_KIND,
            identity, 'a' * 64, created_at=created_at))
        start = {**replace(actor, member_id=member_id).identity_payload(), 'operation': operation,
            'input_facts': {'base_version_id': base_version_id, 'output': current_output},
            'arguments': {'payload': {'target': {'kind': 'final'},
                'expected_timeline_version_id': 'v1', 'expected_timeline_sequence': 1}}}
        repo.execution_records.append_task_event(TaskEvent('event_' + identity + '_start',
            'local', 'task', identity, 'task_media_submitted', start))
        if succeeded:
            # Stored past success is input to the reader, not worker acceptance.
            with repo._connect() as connection:
                connection.execute("UPDATE job_runs SET status='succeeded',progress=100 WHERE id=?", (identity,))
        return job

    for index in range(6):
        job = declare_job('observation-' + str(index), 'output_observation', actor.member_id,
            'v1' if index >= 4 else 'prior-version', when + timedelta(seconds=index // 2),
            succeeded=index in {0, 5})
        if index in {0, 5}:
            repo.execution_records.append_task_event(TaskEvent('event_' + job.id + '_result',
                'local', 'task', job.id, 'declared_observation_result',
                {'result': {'observation_id': job.id, 'declared_history': True}}))
    declare_job('foreign-observation', 'output_observation', other_member, 'v1',
        when + timedelta(days=1))

    def declare_target(index, *, member_id=actor.member_id, base='v1'):
        identity = 'target-' + str(index)
        job = declare_job(identity, 'declared_preview', member_id, base,
            when + timedelta(seconds=index), succeeded=True)
        suffix = '.txt' if index == 10 else '.png' if index == 9 else '.mp4'
        kind = 'graphic_source' if index == 9 else 'declared_preview'
        repo.execution_records.create_artifact_record(ArtifactRecord('artifact-' + identity,
            'local', 'task', kind, 'artifacts/' + identity + suffix, 'b' * 64, 10, job.id, []))

    for index in range(11):
        declare_target(index)
    declare_target(98, base='other-version')
    declare_target(99, member_id=other_member)
    # Complete preparation and reopen before any read-only snapshot.
    repo = ProductionRepository(repo.database_path, repo.video_library_path)
    monkeypatch.setattr(main, 'production_repo', repo)
    before_read = observation_metadata_guard(repo)
    response = client.get("/api/creation-tasks/task/observations", headers=headers)
    assert response.status_code == 200, response.text
    facts = response.json()
    assert facts["timeline_sequence"] == 1
    assert facts["quality_history"][0]["render_ref"] == publication.sha256
    assert facts["targets"][0]["output_role"] == "composed_output"
    assert [item['job_id'] for item in facts['observations']] == [
        'observation-' + str(index) for index in range(5, 0, -1)]
    assert [item['stale'] for item in facts['observations']] == [False, False, True, True, True]
    assert facts['observations'][0]['result'] == {
        'observation_id': 'observation-5', 'declared_history': True}
    assert [item['artifact_id'] for item in facts['targets'][1:]] == [
        'artifact-target-' + str(index) for index in range(8, -1, -1)]
    assert all(item['output_role'] == 'composed_preview' for item in facts['targets'][1:])
    assert len(facts['targets']) == 10 and facts['next_source_after'] is None
    route = "/api/creation-tasks/task/observations"
    response = client.get(route, headers=headers, params=[("observation_job_id", job_id)
        for job_id in ("observation-0", "observation-5")])
    assert response.status_code == 200, response.text
    selected = {item["job_id"]: item for item in response.json()["observations"]}
    assert set(selected) == {"observation-0", "observation-5"}
    assert selected["observation-0"]["stale"] is True
    assert selected["observation-0"]["result"] == {"observation_id": "observation-0", "declared_history": True}
    assert selected["observation-5"]["stale"] is False
    for unavailable_job in ("foreign-observation", "target-1", "missing"):
        response = client.get(route, headers=headers, params=[("observation_job_id", "observation-0"),
            ("observation_job_id", unavailable_job)])
        assert response.status_code == 200, response.text
        assert response.json()["observations"] == [selected["observation-0"]]
    assert client.get(route, headers={"X-Local-Member-Token": other_token},
        params={"observation_job_id": ["observation-0", "observation-5"]}).status_code == 404
    assert client.get(route, headers=headers, params={"observation_job_id": ["observation-0"]}).status_code == 422
    assert observation_metadata_guard(repo) == before_read
    current = repo.timeline_records.get_timeline_version("local", "v1")
    repo.timeline_records.create_timeline_version(replace(current, id="v2", parent_version_id="v1", sequence=2))
    before_new_reads = observation_metadata_guard(repo)
    facts = client.get("/api/creation-tasks/task/observations", headers=headers).json()
    assert facts["quality_check"]["stale"] is True and facts["quality_check"]["findings"] == []
    assert facts["quality_history"][0]["timeline_version_id"] == "v1"
    assert facts["quality_history"][0]["findings"][0]["clip_ids"] == ["clip-1"]
    assert facts["targets"][0]["output_role"] == "composed_output"
    assert client.get("/api/creation-tasks/task/observations").status_code == 403
    assert client.get("/api/creation-tasks/task/observations", headers={"X-Local-Member-Token": other_token}).status_code == 404
    assert all(item['stale'] for item in facts['observations'])
    assert len(facts['observations']) == 5 and len(facts['targets']) == 1
    assert observation_metadata_guard(repo) == before_new_reads


def _register_output(repo, store, actor, task_id, name, kind, base):
    from base64 import b64decode

    from app.creation.contracts import ArtifactRecord, JobRun, TaskEvent, TransformRun
    from app.models import utc_now
    from app.schemas import CreationTaskObservationTarget
    from app.task_audio import TASK_MEDIA_KIND

    workspace = actor.workspace_id
    png = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jH2kAAAAASUVORK5CYII=")
    data = png if kind == "graphic_source" else b"metadata-only-preview-fixture"
    ref = "artifacts/" + name
    output = store.publish_bytes(ref, data)
    job = repo.job_records.create_job_run(JobRun(name, workspace, task_id, TASK_MEDIA_KIND, name, output.sha256))
    repo.job_records.claim_job_run(workspace, job.id)
    record = repo.execution_records.create_artifact_record(ArtifactRecord(
        f"artifact-{name}", workspace, task_id, kind, ref, output.sha256, output.size_bytes, job.id, []))
    stat = store.resolve_file(ref).stat()
    revision = {"size_bytes": stat.st_size, "mtime_ns": stat.st_mtime_ns, "ctime_ns": stat.st_ctime_ns}
    repo.execution_records.append_task_event(TaskEvent(f"event_{job.id}_start", workspace, task_id, job.id,
        "task_media_submitted", {**actor.identity_payload(), "input_facts": {"base_version_id": base}}))
    repo.execution_records.append_task_event(TaskEvent(f"event_{job.id}_verified", workspace, task_id, job.id,
        "task_media_verified", {"outputs": [{"reference": ref, **revision}]}))
    repo.job_records.finish_job_run(workspace, job.id, status="succeeded", output_refs=[ref])
    if kind == "graphic_source":
        repo.lineage_records.create_transform_run(TransformRun(f"transform-{name}", workspace, task_id, job.id,
            "media_script", job.input_digest, [], [ref], "isolated-existing-png",
            {"width": 1, "height": 1, "owner_member_id": actor.user_id or actor.member_id, "file_revision": revision},
            "succeeded", utc_now(), utc_now()))
    return CreationTaskObservationTarget(kind="media_job", job_id=job.id, artifact_id=record.id), output.sha256



def test_registered_png_can_be_observed_after_the_timeline_advances(system, observation_metadata_guard):
    import app.main as main

    client, repo, store, _, headers, other_token, _ = system
    seed_render(system)
    actor = client.quality_actor

    graphic, digest = _register_output(repo, store, actor, "task", "original.png", "graphic_source", "v1")
    preview, _ = _register_output(repo, store, actor, "task", "old-preview.mp4", "preview", "v1")
    route = "/api/creation-tasks/task/observations"

    def listed_targets():
        response = client.get(route, headers=headers)
        assert response.status_code == 200, response.text
        return {item["artifact_id"]: item for item in response.json()["targets"]}

    assert set(listed_targets()) >= {graphic.artifact_id, preview.artifact_id}
    _, result, scope = main._registered_observation_output("local", "task", graphic, actor)
    assert (result["sha256"], scope["kind"]) == (digest, "graphic_source")
    v1 = repo.timeline_records.get_timeline_version("local", "v1")
    repo.timeline_records.create_timeline_version(replace(v1, id="v2", parent_version_id="v1", sequence=2))
    current, _ = _register_output(repo, store, actor, "task", "current.mp4", "preview", "v2")

    def changed_source(index):
        name = f"stale-{index:02d}.png"
        _register_output(repo, store, actor, "task", name, "graphic_source", "v1")
        store.resolve_file(f"artifacts/{name}").write_bytes(b"changed")

    for index in range(10):
        changed_source(index)
    before = observation_metadata_guard(repo)

    targets = listed_targets()
    assert targets.get(graphic.artifact_id) == {
        "target": graphic.model_dump(), "artifact_id": graphic.artifact_id, "sha256": digest,
        "output_role": "graphic_source",
    }
    assert current.artifact_id in targets
    assert preview.artifact_id not in targets
    observation = main._output_observation_use_case(repo).prepare_source("local", "task", {"payload": {
        "target": targets[graphic.artifact_id]["target"], "expected_timeline_version_id": "v2",
        "expected_timeline_sequence": 2,
    }}, actor)
    assert observation.version.id == "v2"
    assert (observation.output["artifact_id"], observation.output["producer_job_id"],
            observation.output["sha256"], observation.binding["kind"]) == (
        graphic.artifact_id, graphic.job_id, digest, "graphic_source")
    with pytest.raises(PermissionError):
        main._registered_observation_output("local", "task", preview, actor)
    assert client.get(route, headers={"X-Local-Member-Token": other_token}).status_code == 404
    with pytest.raises(PermissionError):
        main._registered_observation_output("local", "task", graphic, replace(actor, member_id="another-member"))
    assert observation_metadata_guard(repo) == before

    for index in range(10, 21):
        changed_source(index)
    before_page = observation_metadata_guard(repo)
    first = client.get(route, headers=headers).json()
    assert current.artifact_id in {item["artifact_id"] for item in first["targets"]}
    assert not any(item["output_role"] == "graphic_source" for item in first["targets"])
    cursor = first["next_source_after"]
    assert cursor
    page = client.get(route, headers=headers, params={"source_after": cursor})
    assert page.status_code == 200, page.text
    assert page.json()["targets"] == [targets[graphic.artifact_id]]
    assert page.json()["next_source_after"] is None
    assert client.get(route, params={"source_after": cursor},
                      headers={"X-Local-Member-Token": other_token}).status_code == 404
    assert observation_metadata_guard(repo) == before_page

    store.resolve_file("artifacts/original.png").write_bytes(b"changed")
    assert client.get(route, headers=headers, params={"source_after": cursor}).json()["targets"] == []
    with pytest.raises(ValueError, match="登记图片文件修订已变化"):
        main._registered_observation_output("local", "task", graphic, actor)


def test_account_observation_discovery_requires_the_original_device(system, observation_metadata_guard, monkeypatch):
    from types import SimpleNamespace
    from uuid import UUID
    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient

    import app.main as main
    from app.creation_execution import CreationExecutionActor
    from app.device_accounts import DeviceAccountError

    _, repo, store, _, _, _, _ = system
    seed_render(system)
    workspace = str(UUID(int=3701))
    actor = CreationExecutionActor.account(workspace, str(UUID(int=3702)), str(UUID(int=3703)))
    plan = replace(repo.plan_records.get_creation_plan("local", "plan"), id="account-plan", workspace_id=workspace)
    local_task = repo.task_records.get_creation_task("local", "task")
    task_id = "account-task"
    repo.plan_confirmation.confirm_creation_plan(plan, replace(local_task, id=task_id,
        plan_id=plan.id, workspace_id=workspace, owner_user_id=None, current_timeline_version_id=None),
        verified_owner_user_id=actor.user_id)
    v1 = repo.timeline_records.get_timeline_version("local", "v1")
    repo.timeline_records.create_timeline_version(replace(v1, id="account-v1", workspace_id=workspace, task_id=task_id))
    source, digest = _register_output(repo, store, actor, task_id, "account.png", "graphic_source", "account-v1")
    repo.timeline_records.create_timeline_version(replace(v1, id="account-v2", workspace_id=workspace, task_id=task_id,
        parent_version_id="account-v1", sequence=2))
    task = repo.task_records.get_creation_task(workspace, task_id)
    monkeypatch.setattr(main, "auth_context", SimpleNamespace(enabled=True))
    # Inject the verified member that the outer auth middleware normally supplies.
    monkeypatch.setattr(main, "_exact_edit_access", lambda *_: (task, actor.user_id))
    monkeypatch.setattr(main, "_creation_task_quality_check_response",
                        lambda *_: SimpleNamespace(model_dump=lambda **__: {}))
    api = FastAPI()

    @api.middleware("http")
    async def verified_account(request: Request, call_next):
        request.state.principal = SimpleNamespace(authenticated=True, workspace_id=workspace, user_id=actor.user_id)
        return await call_next(request)

    api.include_router(main._task_observation_http_router(("get_creation_task_observations",)))
    path = f"/api/creation-tasks/{task_id}/observations"
    before = observation_metadata_guard(repo)
    with TestClient(api) as client:
        monkeypatch.setattr(main, "trusted_device_credential", lambda: SimpleNamespace(device_id=actor.device_id))
        response = client.get(path)
        assert response.status_code == 200, response.text
        expected = {"target": source.model_dump(), "artifact_id": source.artifact_id,
                    "sha256": digest, "output_role": "graphic_source"}
        assert response.json()["targets"] == [expected]
        pi_facts = main._task_observation_response_adapter().metadata(task, actor.user_id, actor=actor)
        assert pi_facts["targets"] == [expected]

        other_device = str(UUID(int=3704))
        monkeypatch.setattr(main, "trusted_device_credential", lambda: SimpleNamespace(device_id=other_device))
        assert client.get(path).json()["targets"] == []
        wrong_actor = CreationExecutionActor.account(workspace, other_device, actor.user_id)
        pi_facts = main._task_observation_response_adapter().metadata(task, actor.user_id, actor=wrong_actor)
        assert pi_facts["targets"] == []

        def no_device():
            raise DeviceAccountError("unavailable", "isolated fixture lacks a trusted device")

        monkeypatch.setattr(main, "trusted_device_credential", no_device)
        response = client.get(path)
        assert response.status_code == 200
        assert response.json()["targets"] == []
    assert observation_metadata_guard(repo) == before


def test_late_quality_completion_retains_each_original_binding(system):
    _, repo, _, checks, _, _, _ = system
    publication = seed_render(system)
    old = checks.begin("local", "task", "v1", "artifacts/video.mp4", publication.sha256)
    new = checks.begin("local", "task", "v2", "artifacts/new.mp4", "b" * 64)
    checks.finish("local", "task", old, evidence={"status": "clean", "findings": [], "unavailable": []})
    assert checks.get("local", "task")["check_id"] == new
    history = QualityCheckRepository(repo.database_path).history("local", "task")
    previous = next(item for item in history if item["check_id"] == old)
    assert previous["timeline_version_id"] == "v1" and previous["result_status"] == "clean"


def test_history_migration_preserves_existing_current_check(system):
    _, repo, _, checks, _, _, _ = system
    check_id = checks.begin("local", "task", "old-version", "old.mp4", "a" * 64)
    checks.finish("local", "task", check_id, evidence={"status": "clean", "findings": [], "unavailable": []})
    previous = checks.get("local", "task")
    with repo._connect() as conn:
        conn.execute("DROP TABLE creation_task_quality_history")  # Prior schema, isolated DB only.
    upgraded = QualityCheckRepository(repo.database_path)
    assert upgraded.get("local", "task") == previous
    assert upgraded.history("local", "task") == [previous]


def test_observation_request_rejects_arbitrary_paths_and_stale_version(system, observation_metadata_guard):
    client, repo, _, _, headers, _, _ = system
    seed_render(system)
    before_rejects = observation_metadata_guard(repo)
    route = "/api/creation-tasks/task/observations"
    payload = {"expected_timeline_version_id": "v1", "expected_timeline_sequence": 1,
               "target": {"kind": "final", "path": "/etc/passwd"}}
    assert client.post(route, headers=headers, json=payload).status_code == 422
    payload["target"] = {"kind": "final"}
    payload["expected_timeline_sequence"] = 0
    assert client.post(route, headers=headers, json=payload).status_code == 409
    assert repo.job_records.list_job_runs("local", "task")[0].kind == "creation_task_montage_render"
    assert observation_metadata_guard(repo) == before_rejects
