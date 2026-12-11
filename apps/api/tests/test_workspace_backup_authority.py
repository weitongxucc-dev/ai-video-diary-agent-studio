from contextlib import closing
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from uuid import UUID

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from app.auth import AuthPrincipal
from app.creation_execution import CreationExecutionActor
from app.device_accounts import DeviceAccountError
from app.production import ProductionRepository
from app import workspace_backup
from app.workspace_backup import DATABASE, restore
from app.workspace_backup_routes import build_workspace_backup_router
from app.workspace_restore_state import WorkspaceRestoreActivationRequired, require_active_workspace


MEMBER = str(UUID(int=1))
OTHER = str(UUID(int=2))
SPACE = str(UUID(int=5))
ORIGIN = str(UUID(int=7))
TARGET = str(UUID(int=8))


class Registry:
    """Only the external provenance authority knows source registrations."""

    def __init__(self):
        self.rows = {}
        self.calls = []

    def device(self, device_id):
        registry = self

        class Accounts:
            def require_workspace_access(self, principal):
                if principal.workspace_id != SPACE:
                    raise DeviceAccountError("forbidden", "workspace membership required")

            def workspace_backup_receipt(self, principal, fingerprints, *, register=False):
                registry.calls.append(register)
                key = principal.user_id, principal.workspace_id, fingerprints["manifest_sha256"]
                if register:
                    registry.rows.setdefault(key, {
                        "receipt_id": str(UUID(int=9)), "source_device_id": device_id,
                        "member_id": principal.user_id, "workspace_id": principal.workspace_id,
                        "scope": "single_member_workspace_v1", **fingerprints,
                    })
                return [registry.rows[key]] if key in registry.rows else []

        accounts = Accounts()
        accounts.device_id = device_id
        return accounts


@pytest.fixture
def scenario(tmp_path):
    media, outputs = tmp_path / "materials", tmp_path / "outputs"
    media.mkdir()
    outputs.mkdir()
    database = tmp_path / "studio.sqlite3"
    ProductionRepository(database, media)
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute(
            """INSERT INTO creation_tasks(id,workspace_id,plan_id,payload,updated_at) VALUES
               ('task',?,'plan',json_object('owner_user_id',?), 'now')""",
            (SPACE, MEMBER),
        )
    settings = SimpleNamespace(auth_enabled=True, database_path=str(database),
                               video_inbox_path=str(media), video_output_path=str(outputs))
    return settings, Registry()


def client(settings, accounts, principal, host="127.0.0.1", credential_for=None):
    app = FastAPI()

    @app.middleware("http")
    async def verified_identity(request, call_next):
        request.state.principal = principal
        return await call_next(request)

    app.include_router(build_workspace_backup_router(
        local_host=lambda address: address == "127.0.0.1",
        settings_for=lambda: settings, accounts_for=lambda: accounts, credential_for=credential_for,
    ))
    return TestClient(app, client=(host, 54321))


def test_registered_source_can_be_verified_on_another_device_while_restore_stays_offline(scenario, tmp_path):
    settings, registry = scenario
    actor = CreationExecutionActor.account(SPACE, ORIGIN, MEMBER)
    with closing(sqlite3.connect(Path(settings.database_path))) as conn, conn:
        conn.execute("CREATE TABLE scoped_job_actor (workspace_id TEXT, member_id TEXT)")
        conn.execute("INSERT INTO scoped_job_actor VALUES (?,?)", (SPACE, actor.member_id))
    archive, staged = tmp_path / "archive", tmp_path / "staged"
    principal = AuthPrincipal(MEMBER, SPACE)
    origin = client(settings, registry.device(ORIGIN), principal)
    receipt = origin.post("/api/workspace-backups/registered", json={"directory": str(archive)})
    assert receipt.status_code == 200, receipt.text
    assert receipt.json()["provenance"]["source_device_id"] == ORIGIN
    restore(archive, staged)
    target = client(settings, registry.device(TARGET), principal)
    confirmed = target.post("/api/workspace-backups/provenance", json={"directory": str(staged)})
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json() == receipt.json()
    assert registry.calls == [True, False]
    with pytest.raises(WorkspaceRestoreActivationRequired):
        require_active_workspace(str(staged / "studio.restored.sqlite3"))

    other = client(settings, registry.device(TARGET), AuthPrincipal(OTHER, SPACE))
    assert other.post("/api/workspace-backups/provenance", json={"directory": str(archive)}).status_code == 409
    snapshot = staged / DATABASE
    with snapshot.open("ab") as file:
        file.write(b"changed")
    assert target.post("/api/workspace-backups/provenance", json={"directory": str(staged)}).status_code == 409


def test_rejects_before_registration_for_out_of_scope_database_and_remote_caller(scenario, tmp_path):
    settings, registry = scenario
    remote = client(settings, registry.device(ORIGIN), AuthPrincipal(MEMBER, SPACE), host="192.0.2.10")
    archive = tmp_path / "archive"
    assert remote.post("/api/workspace-backups/registered", json={"directory": str(archive)}).status_code == 403
    with closing(sqlite3.connect(Path(settings.database_path))) as conn, conn:
        conn.execute("UPDATE creation_tasks SET payload=json_object('owner_user_id',?)", (OTHER,))
    origin = client(settings, registry.device(ORIGIN), AuthPrincipal(MEMBER, SPACE))
    response = origin.post("/api/workspace-backups/registered", json={"directory": str(archive)})
    assert response.status_code == 409, response.text
    assert not archive.exists()
    assert not registry.calls


def test_export_does_not_publish_when_snapshot_scope_changes(scenario, tmp_path, monkeypatch):
    settings, registry = scenario
    archive = tmp_path / "archive"
    source = client(settings, registry.device(ORIGIN), AuthPrincipal(MEMBER, SPACE))
    snapshot = workspace_backup._snapshot

    def concurrent_change(database, target):
        with closing(sqlite3.connect(database)) as conn, conn:
            conn.execute("UPDATE creation_tasks SET payload=json_object('owner_user_id',?)", (OTHER,))
        snapshot(database, target)

    monkeypatch.setattr(workspace_backup, "_snapshot", concurrent_change)
    response = source.post("/api/workspace-backups/registered", json={"directory": str(archive)})
    assert response.status_code == 409, response.text
    assert not archive.exists()
    assert not list(tmp_path.glob(".yaohe-backup-export-*"))
    assert not registry.calls

    monkeypatch.setattr(workspace_backup, "_snapshot", snapshot)
    with closing(sqlite3.connect(Path(settings.database_path))) as conn, conn:
        conn.execute("UPDATE creation_tasks SET payload=json_object('owner_user_id',?)", (MEMBER,))
    assert source.post("/api/workspace-backups/registered", json={"directory": str(archive)}).status_code == 200
    original = (archive / DATABASE).read_bytes()
    assert source.post("/api/workspace-backups/registered", json={"directory": str(archive)}).status_code == 409
    assert (archive / DATABASE).read_bytes() == original


def test_export_leaves_destination_created_by_another_writer_intact(scenario, tmp_path, monkeypatch):
    settings, registry = scenario
    archive = tmp_path / "archive"
    accounts = registry.device(ORIGIN)
    send_receipt = accounts.workspace_backup_receipt

    def reserve_during_registration(principal, fingerprints, *, register=True):
        archive.mkdir()
        (archive / "existing.txt").write_text("keep")
        return send_receipt(principal, fingerprints, register=register)

    monkeypatch.setattr(accounts, "workspace_backup_receipt", reserve_during_registration)
    source = client(settings, accounts, AuthPrincipal(MEMBER, SPACE))
    assert source.post("/api/workspace-backups/registered", json={"directory": str(archive)}).status_code == 409
    assert [item.name for item in archive.iterdir()] == ["existing.txt"]
    assert (archive / "existing.txt").read_text() == "keep"
    assert not list(tmp_path.glob(".yaohe-backup-export-*"))


def test_confirmed_restore_keeps_original_queue_until_current_device_releases_same_uuid(scenario, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from dataclasses import asdict, replace
    from datetime import datetime, timedelta, timezone
    import json
    import os
    import shutil
    import socket
    import subprocess
    import sys
    import time
    from urllib.request import urlopen

    from app import main
    from app.artifact_store import ArtifactStore
    from app.creation.contracts import ArtifactRecord, JobRun, TaskEvent, TransformRun
    from app.creation_execution import CreationJobOwnerVerifier
    from app.device_accounts import DeviceCredential
    from app.device_scheduler import DeviceScheduler
    from app.host_resource_probes import HostResourceDecision
    from app.graphic_sources import graphic_source_facts
    from app.media_script import ScriptToolchain
    from app.task_audio import TASK_MEDIA_KIND, TaskMediaJobs, media_digest
    from app.task_media_routes import build_task_media_router
    from app.workspace_restore_activation import released_portable_media_request_ids
    from app.workspace_restore_state import request_held_for_restore

    settings, registry = scenario
    settings.supabase_jwt_issuer_resolved = "https://fixture.invalid/auth/v1"
    source = CreationExecutionActor.account(SPACE, ORIGIN, MEMBER)
    target = CreationExecutionActor.account(SPACE, TARGET, MEMBER)
    old_runtime = {"python": "/origin/python", "stdlib": "/origin/lib", "python_library": "/origin/pylib",
                   "pillow": "/origin/pillow", "version": "same", "digest": "a" * 64}
    current_toolchain = ScriptToolchain(
        **{key: Path(value.replace("/origin/", "/target/")) if value.startswith("/") else value
           for key, value in old_runtime.items()},
    )
    request_id, queue_id = str(UUID(int=22)), str(UUID(int=23))
    resources = {"input_count": 0}
    event = {
        **source.identity_payload(), "operation": "media_script_preview", "result_kind": "graphic_source",
        "arguments": {"payload": {"input_refs": []}, "_typed_source": {"request_id": request_id},
                      "_script_toolchain": old_runtime},
        "input_facts": {"toolchain": old_runtime, "base_version_id": None},
        "resources": resources,
    }
    digest = media_digest(event)
    event["input_digest"] = digest
    repository = ProductionRepository(Path(settings.database_path), Path(settings.video_inbox_path))
    with repository._connect() as connection:
        connection.execute("UPDATE creation_tasks SET payload=json_object('id','task','workspace_id',?,"
                           "'plan_id','plan','name','Restore test','scenario','Test','owner_user_id',?)",
                           (SPACE, MEMBER))
        repository.job_records.create_job_run(JobRun("job", SPACE, "task", TASK_MEDIA_KIND, "original", digest),
                                              connection=connection)
        repository.execution_records.append_task_event(
            TaskEvent("event_job_start", SPACE, "task", "job", "task_media_submitted", event),
            connection=connection,
        )
        connection.execute("""INSERT INTO device_work_requests
            (id,workspace_id,member_id,owner_type,owner_id,input_digest,unit_key,source_refs_json,
             work_class,policy,first_ready_at_utc,state,resources_json,created_at,updated_at)
            VALUES (?,?,?,'creation_job','job',?,?,'[]','preview_dependency','asap',
                    '2026-01-01T00:00:00+00:00','waiting',?,
                    '2026-01-01T00:00:00+00:00','2026-01-01T00:00:00+00:00')""",
            (queue_id, SPACE, source.member_id, digest, "task_media:" + digest, json.dumps(resources)),
        )
        connection.execute("""INSERT INTO task_authorizations
            (workspace_id,task_id,id,revision,identity_json,goal_revision,allowed_operations_json,
             resource_scope_json,last_verdict) VALUES (?,'task','sealed',1,?,'original','["task_media"]','{}','ready')""",
            (SPACE, json.dumps({"workspace_id": SPACE, **source.identity_payload()})),
        )

    credentials = DeviceCredential(TARGET, "b" * 64)
    principal = AuthPrincipal(MEMBER, SPACE)
    archive, restored = tmp_path / "archive", tmp_path / "other-root"
    source_client = client(settings, registry.device(ORIGIN), principal)
    observed = source_client.post("/api/workspace-backups/registered", json={"directory": str(archive)})
    assert observed.status_code == 200, observed.text
    target_client = client(settings, registry.device(TARGET), principal, credential_for=lambda: credentials)
    staged_source = tmp_path / "staged-sources"
    restore(archive, staged_source)
    # The working DB in a staging directory is not the sealed snapshot.
    with closing(sqlite3.connect(staged_source / "studio.restored.sqlite3")) as conn, conn:
        conn.execute("UPDATE job_runs SET status='cancelled' WHERE id='job'")
    command = {"directory": str(staged_source), "destination": str(restored),
               "receipt_id": observed.json()["provenance"]["receipt_id"]}
    accepted = target_client.post("/api/workspace-backups/activate", json=command)
    assert accepted.status_code == 200, accepted.text
    assert target_client.post("/api/workspace-backups/activate", json=command).json() == accepted.json()
    working = Path(accepted.json()["database"])
    with pytest.raises(WorkspaceRestoreActivationRequired):
        require_active_workspace(str(working), issuer=settings.supabase_jwt_issuer_resolved,
                                 device_id=TARGET, device_proof="e" * 64)
    moved = tmp_path / "copied.sqlite3"
    shutil.copy2(working, moved)
    with pytest.raises(WorkspaceRestoreActivationRequired):
        require_active_workspace(str(moved), issuer=settings.supabase_jwt_issuer_resolved,
                                 device_id=TARGET, device_proof=credentials.proof)
    assert require_active_workspace(str(working), issuer=settings.supabase_jwt_issuer_resolved,
                                    device_id=TARGET, device_proof=credentials.proof)["source_device_id"] == ORIGIN

    empty = tmp_path / "empty.env"
    empty.touch()
    entry = Path(__file__).resolve().parents[1] / "server.py"
    storage = {}
    for key in ("DRAFT_OUTPUT_PATH", "JIANYING_DRAFT_ROOT_PATH", "OBSIDIAN_VAULT_PATH",
                "MODEL_ROOT_PATH", "TEMPORARY_ROOT_PATH", "HERMES_RADAR_PATH"):
        configured = tmp_path / key.lower()
        configured.mkdir()
        storage[key] = str(configured)
    for attempt in range(2):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = {
            **storage,
            "PATH": os.environ["PATH"], "HOME": str(tmp_path), "AUTH_MODE": "supabase",
            "SUPABASE_URL": "https://fixture.invalid", "SUPABASE_PUBLISHABLE_KEY": "local-fixture",
            "DEVICE_ID": TARGET, "DEVICE_PROOF": credentials.proof, "DATABASE_PATH": str(working),
            "VIDEO_INBOX_PATH": accepted.json()["materials"], "VIDEO_OUTPUT_PATH": accepted.json()["outputs"],
            "AI_VIDEO_DIARY_DOTENV": str(empty), "API_HOST": "127.0.0.1", "API_PORT": str(port),
        }
        log = tmp_path / f"startup-{attempt}.log"
        with log.open("w") as output:
            process = subprocess.Popen([sys.executable, str(entry)], cwd=entry.parent,
                                       env=env, stdout=output, stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 20
                while True:
                    try:
                        with urlopen(f"http://127.0.0.1:{port}/api/version", timeout=0.2) as response:
                            assert response.status == 200
                        break
                    except OSError:
                        if process.poll() is not None or time.monotonic() >= deadline:
                            pytest.fail(log.read_text())
                        time.sleep(0.1)
                with closing(sqlite3.connect(working)) as conn:
                    assert request_held_for_restore(conn, queue_id)
                    assert conn.execute("SELECT state,attempt_number FROM device_work_requests").fetchone() == ("waiting", 1)
                    assert conn.execute("SELECT count(*) FROM local_members WHERE token IS NOT NULL").fetchone() == (0,)
            finally:
                process.terminate()
                try:
                    process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)

    active_repository = ProductionRepository(working, restored / "materials")
    authorizations = active_repository.task_authorization_records
    assert authorizations.list_task_authorizations(due_before=datetime.now(timezone.utc)) == []
    # A scheduler with the real on-disk queue must discard the held row before
    # consulting any owner, resource or process probe.
    scheduler = DeviceScheduler(working, tmp_path / "isolated-device.lock", owners=None,
                                resources=None, processes=None)
    assert scheduler.pick_and_grant() is None
    assert released_portable_media_request_ids(active_repository) == frozenset()

    def facts(_workspace, _task_id, _operation, arguments, current_actor):
        assert current_actor == target
        descriptor = {key: str(value) if isinstance(value, Path) else value for key, value in asdict(current_toolchain).items()}
        assert arguments["_script_toolchain"] == descriptor
        return {"toolchain": descriptor, "base_version_id": None}, resources

    media = TaskMediaJobs(active_repository, facts=facts,
                          verify_identity=lambda actor: "ready" if actor == target else "unauthorized",
                          media_script=SimpleNamespace(configured_toolchain=lambda: current_toolchain))
    saved_job, saved_event = media.read(SPACE, "job")
    assert media.actor_for_media(saved_job, saved_event) == target
    assert media.authorization_verdict(saved_job, saved_event, target) == "ready"
    assert media.check(saved_job, saved_event, target) == "ready"
    with pytest.raises(PermissionError):
        media.release_restored_request(source, "task", "job", request_id)
    with pytest.raises(KeyError):
        media.release_restored_request(target, "task", "job", str(UUID(int=24)))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [future.result() for future in (
            pool.submit(media.release_restored_request, target, "task", "job", request_id),
            pool.submit(media.release_restored_request, target, "task", "job", request_id),
        )]
    assert set(results) == {(queue_id, True), (queue_id, False)}
    with closing(sqlite3.connect(working)) as conn:
        assert not request_held_for_restore(conn, queue_id)
        assert conn.execute("SELECT id,state,attempt_number FROM device_work_requests").fetchall() == [(queue_id, "waiting", 1)]
        assert conn.execute("SELECT id,status,attempt FROM job_runs").fetchall() == [("job", "queued", 0)]
        assert json.loads(conn.execute("SELECT payload_json FROM task_events WHERE id='event_job_start'").fetchone()[0]) == event

    rest_api = FastAPI()
    rest_api.include_router(build_task_media_router(
        workspace_for=lambda: lambda request: SPACE, actor_for=lambda: lambda request, workspace: target,
        task_for=None, list_for=None, read_for=None, read_components_for=lambda: lambda: (media, scheduler),
        runtime_for=lambda: lambda: SimpleNamespace(wake=lambda: None), repository_for=None, receipt_for=None,
        observations_for=None, route_names=("resume_restored_media_job",),
    ))
    replayed = TestClient(rest_api).post(
        "/api/creation-tasks/task/media-jobs/job/restore-resume", params={"request_id": request_id},
    )
    assert replayed.status_code == 202
    assert replayed.json() == {"job_id": "job", "request_id": request_id, "device_request_id": queue_id,
                               "recovered": True, "status": "released"}

    # Reproduce the old runtime's damage: after the explicit release it
    # observed the archived source grant using the destination credential.
    original = authorizations.get_task_authorization(SPACE, "task")
    observed_at = datetime.now(timezone.utc)
    declined = replace(original, revision=original.revision + 1, revoked_at=observed_at,
                       last_checked_at=observed_at, last_verdict="unauthorized")
    authorizations.save_task_authorization(declined, expected_revision=original.revision)
    with active_repository._connect() as conn:
        conn.execute("UPDATE device_work_requests SET state='blocked', wait_reason='authorization_lost' WHERE id=?",
                     (queue_id,))
    original_queue = scheduler._get(queue_id)
    owner = CreationJobOwnerVerifier(active_repository, task_media=media, verify_identity=media.verify_identity)
    with active_repository._connect() as conn:
        assert owner.check_current(original_queue, conn) == "ready"
        captured = owner.capture_local(original_queue, conn)
        assert owner.check_local(original_queue, conn, captured) == "ready"
    assert authorizations.get_task_authorization(SPACE, "task") == declined

    # Normal startup must assemble only the device driver for this one
    # released original. Neither a held row nor unrelated waiting work may
    # enter admission now that a dispatcher is running.
    with active_repository._connect() as conn:
        for name in ("held", "unrelated"):
            conn.execute(
                """INSERT INTO device_work_requests
                   (id,workspace_id,member_id,owner_type,owner_id,input_digest,unit_key,source_refs_json,
                    work_class,policy,first_ready_at_utc,state,resources_json,created_at,updated_at)
                   SELECT ?,workspace_id,member_id,owner_type,?,input_digest,unit_key,source_refs_json,
                          work_class,policy,first_ready_at_utc,'waiting',resources_json,created_at,updated_at
                   FROM device_work_requests WHERE id=?""",
                (name, name, queue_id),
            )
        conn.execute("INSERT INTO workspace_restore_requests "
                     "(request_id,workspace_id,owner_id,original_member_id) VALUES ('held',?,'held',?)",
                     (SPACE, source.member_id))
        conn.execute("UPDATE device_work_requests SET last_grant_generation=1 WHERE id=?", (queue_id,))
    assert not released_portable_media_request_ids(active_repository)
    with active_repository._connect() as conn:
        conn.execute("UPDATE device_work_requests SET last_grant_generation=NULL WHERE id=?", (queue_id,))
    assert released_portable_media_request_ids(active_repository) == frozenset({queue_id})

    observed_requests, start_options, interactive_wakes = [], [], []
    scheduler.owners = owner
    candidate_check = scheduler._observe_candidate
    def observe_candidate(request):
        observed_requests.append(request.id)
        return candidate_check(request)

    monkeypatch.setattr(scheduler, "_observe_candidate", observe_candidate)
    scheduler.resources = SimpleNamespace(admit=lambda request: HostResourceDecision(False, request.resources, {}))
    cold_runtime = SimpleNamespace(scheduler=scheduler, running=False, last_error=None,
                                   registrations={"creation_job": owner},
                                   task_authorizations=SimpleNamespace(start=lambda: interactive_wakes.append("authorize")),
                                   wake=lambda: interactive_wakes.append("wake"))

    def start(*, observe_task_authorizations=True):
        start_options.append(observe_task_authorizations)
        cold_runtime.running = True
        assert scheduler.pick_and_grant() is None  # The isolated resource probe refuses the actual grant.

    cold_runtime.start = start
    def frozen():
        pytest.fail("the restore's normal startup must not unfreeze other recovery drivers")

    monkeypatch.setattr(main, "_restore_activation", {"target_device_id": TARGET})
    monkeypatch.setattr(main, "production_repo", active_repository)
    monkeypatch.setattr(main, "device_runtime", None)
    monkeypatch.setattr(main, "_start_material_ingestion", frozen)
    monkeypatch.setattr(main, "_recover_creation_executions", frozen)
    monkeypatch.setattr(main, "recover_interrupted_quality_checks", lambda _runtime: frozen())
    monkeypatch.setattr(main, "_build_device_components", lambda **_kwargs: (cold_runtime, None))
    main.resume_persisted_creation_executions()
    main.resume_persisted_creation_executions()
    assert start_options == [False] and observed_requests == [queue_id]
    assert scheduler.startup_request_ids == frozenset({queue_id})
    assert scheduler._get("held").state == scheduler._get("unrelated").state == "waiting"
    assert scheduler._get(queue_id).wait_reason == "resource_busy"
    assert scheduler._get(queue_id).last_grant_generation is None
    assert main._creation_runtime_locked() is cold_runtime
    assert scheduler.startup_request_ids is None and interactive_wakes == ["authorize", "wake"]

    media.verify_identity = lambda _actor: "unauthorized"
    with active_repository._connect() as conn:
        assert owner.check_current(original_queue, conn) == "unauthorized"

    media.verify_identity = lambda current_actor: "ready" if current_actor == target else "unauthorized"

    snapshot = restored / DATABASE
    archived_bytes = snapshot.read_bytes()
    snapshot.write_bytes(archived_bytes + b"changed")
    with active_repository._connect() as conn:
        assert owner.check_current(original_queue, conn) == "unauthorized"
    snapshot.write_bytes(archived_bytes)

    with active_repository._connect() as conn:
        too_early = (observed_at - timedelta(days=1)).isoformat()
        conn.execute("UPDATE task_authorizations SET revoked_at=?,last_checked_at=? WHERE task_id='task'",
                     (too_early, too_early))
    with active_repository._connect() as conn:
        assert owner.check_current(original_queue, conn) == "unauthorized"

    # Settle the same original with a fixture publication. The archived producer
    # event must remain on the source device while the image is usable on target.
    store = ArtifactStore(restored / "outputs")
    artifact = store.publish_bytes("artifacts/task/job/card.png", b"script output fixture")
    stat = store.resolve_file(artifact.logical_ref).stat()
    running = active_repository.job_records.claim_job_run(SPACE, "job")
    assert running.attempt == 1
    record = ArtifactRecord("script-image", SPACE, "task", "graphic_source", artifact.logical_ref,
                            artifact.sha256, artifact.size_bytes, "job", [], running.created_at)
    active_repository.execution_records.create_artifact_record(record)
    active_repository.lineage_records.create_transform_run(TransformRun(
        id="script-transform", workspace_id=SPACE, task_id="task", job_id="job", transform_type="media_script",
        input_digest=digest, input_refs=[], output_refs=[record.logical_ref], engine="fixture",
        parameters={"width": 16, "height": 16, "owner_member_id": MEMBER, "file_revision": {
            "size_bytes": stat.st_size, "mtime_ns": stat.st_mtime_ns, "ctime_ns": stat.st_ctime_ns}},
        status="succeeded", started_at=running.started_at, finished_at=running.started_at))
    active_repository.job_records.finish_job_run(SPACE, "job", status="succeeded", output_refs=[record.logical_ref])
    selected = graphic_source_facts(active_repository, store, SPACE, "task", record.logical_ref, actor=target)
    assert (selected["artifact_id"], selected["producer_job_id"], selected["sha256"]) == (record.id, "job", artifact.sha256)
    for other in (source, CreationExecutionActor.account(SPACE, TARGET, OTHER),
                  CreationExecutionActor.account(SPACE, str(UUID(int=99)), MEMBER)):
        with pytest.raises(PermissionError):
            graphic_source_facts(active_repository, store, SPACE, "task", record.logical_ref, actor=other)
    with active_repository._connect() as conn:
        assert active_repository.execution_records.get_task_event(SPACE, "event_job_start", connection=conn).payload == event
        conn.execute("UPDATE workspace_restore_requests SET released_at=NULL WHERE request_id=?", (queue_id,))
        with pytest.raises(PermissionError, match="尚未完成接管释放"):
            graphic_source_facts(active_repository, store, SPACE, "task", record.logical_ref, actor=target, connection=conn)


def test_registered_restore_rebinds_completed_png_without_rewriting_source(scenario, tmp_path):
    from io import BytesIO

    from PIL import Image

    from app.artifact_store import ArtifactStore
    from app.creation.contracts import ArtifactRecord, JobRun, TaskEvent, TransformRun
    from app.creation.media_result_use_case import MediaResultRejected, MediaResultUseCase
    from app.device_accounts import DeviceCredential
    from app.graphic_sources import graphic_source_facts, graphic_sources, resolve_graphic_source
    from app.task_audio import TASK_MEDIA_KIND, TaskMediaJobs, media_digest

    settings, registry = scenario
    settings.supabase_jwt_issuer_resolved = "https://fixture.invalid/auth/v1"
    member = AuthPrincipal(MEMBER, SPACE)
    publisher = CreationExecutionActor.account(SPACE, str(UUID(int=6)), MEMBER)
    target = CreationExecutionActor.account(SPACE, TARGET, MEMBER)
    reference = "artifacts/task/job/card.png"
    original_store = ArtifactStore(settings.video_output_path)
    image = BytesIO()
    Image.new("RGB", (16, 16), "blue").save(image, format="PNG")
    original_file = original_store.publish_bytes(reference, image.getvalue())
    original_path = original_store.resolve_file(reference)
    recorded = original_path.stat()
    original_repository = ProductionRepository(Path(settings.database_path), Path(settings.video_inbox_path))
    with original_repository._connect() as conn:
        conn.execute("UPDATE creation_tasks SET payload=json_object('id','task','workspace_id',?,"
                     "'plan_id','plan','name','PNG restore test','scenario','Test','owner_user_id',?,"
                     "'current_timeline_version_id','current-version')",
                     (SPACE, MEMBER))
    start = {**publisher.identity_payload(), "operation": "media_script_preview", "result_kind": "graphic_source",
             "input_facts": {"base_version_id": "original-version"}, "arguments": {"payload": {"input_refs": []}},
             "resources": {"input_count": 0}}
    digest = media_digest(start)
    start["input_digest"] = digest
    original_repository.job_records.create_job_run(JobRun("job", SPACE, "task", TASK_MEDIA_KIND, "key", digest))
    job = original_repository.job_records.claim_job_run(SPACE, "job")
    original_repository.execution_records.append_task_event(TaskEvent("event_job_start", SPACE, "task", job.id,
        "task_media_submitted", start))
    original_repository.execution_records.create_artifact_record(ArtifactRecord("image", SPACE, "task", "graphic_source",
        reference, original_file.sha256, original_file.size_bytes, job.id, []))
    published = {"source_ref": reference, "artifact_id": "image", "sha256": original_file.sha256,
                 "size_bytes": original_file.size_bytes, "width": 16, "height": 16, "name": "card.png", "applied": False}
    original_repository.execution_records.append_task_event(TaskEvent("event_job_result", SPACE, "task", job.id,
        "task_media_result", {"result": published}))
    transform = TransformRun(id="transform", workspace_id=SPACE, task_id="task", job_id=job.id,
        transform_type="media_script", input_digest=digest, input_refs=[], output_refs=[reference],
        engine="python-pillow", parameters={"width": 16, "height": 16, "owner_member_id": MEMBER, "file_revision": {
            "size_bytes": recorded.st_size, "mtime_ns": recorded.st_mtime_ns, "ctime_ns": recorded.st_ctime_ns}},
        status="succeeded", started_at=job.started_at, finished_at=job.started_at)
    original_repository.lineage_records.create_transform_run(transform)
    original_repository.job_records.finish_job_run(SPACE, job.id, status="succeeded", output_refs=[reference])

    # The export can be on a different device from the archived producer. A
    # settled job has no new hold or release receipt in the restored workspace.
    archive, destination = tmp_path / "archive", tmp_path / "activated"
    origin = client(settings, registry.device(ORIGIN), member)
    registered = origin.post("/api/workspace-backups/registered", json={"directory": str(archive)})
    assert registered.status_code == 200, registered.text
    assert restore(archive, destination)["status"] == "verified"
    recipient = client(settings, registry.device(TARGET), member, credential_for=lambda: DeviceCredential(TARGET, "b" * 64))
    alias = archive / ".." / destination.name
    request = {"directory": str(destination), "destination": str(alias),
               "receipt_id": registered.json()["provenance"]["receipt_id"]}
    linked = tmp_path / "linked"
    linked.symlink_to(destination, target_is_directory=True)
    assert recipient.post("/api/workspace-backups/activate", json={**request, "destination": str(linked)}).status_code == 409
    opened = recipient.post("/api/workspace-backups/activate", json=request)
    assert opened.status_code == 200, opened.text
    repo = ProductionRepository(Path(opened.json()["database"]), destination / "materials")
    store = ArtifactStore(opened.json()["outputs"])
    copied_path = resolve_graphic_source(repo, store, SPACE, "task", reference)
    assert copied_path != original_path and copied_path.stat().st_ino != recorded.st_ino
    assert store.describe(reference) == original_file
    assert graphic_sources(repo, SPACE, "task", store) == graphic_sources(original_repository, SPACE, "task", original_store)
    assert repo.lineage_records.get_transform_run(SPACE, transform.id) == transform
    facts = graphic_source_facts(repo, store, SPACE, "task", reference, actor=target)
    assert (facts["artifact_id"], facts["sha256"], facts["producer_job_id"]) == ("image", original_file.sha256, job.id)
    original_job = repo.job_records.get_job_run(SPACE, job.id)
    task = repo.task_records.get_creation_task(SPACE, "task")
    assert task.current_timeline_version_id == "current-version"
    revoked = set()
    media = TaskMediaJobs(repo, facts=lambda *_: pytest.fail("historical read cannot recheck execution inputs"),
        verify_identity=lambda actor: "unauthorized" if actor in revoked else "ready")
    results = MediaResultUseCase(repo, SimpleNamespace(artifact_store=store))
    receipt = results.read(media, task.id, job.id, target, scheduler=None)
    assert (receipt["job_id"], receipt["status"], receipt["input_digest"], receipt["base_version_id"], receipt["result"]) == (
        job.id, "succeeded", digest, "original-version", published)
    assert results.list(media, task, target, scheduler=None) == {"items": [receipt], "next_cursor": None}
    assert results.list(media, task, target, scheduler=None, cursor=job.id) == {"items": [], "next_cursor": None}
    assert media.actor_for_media(original_job, start) == publisher
    assert media.check(original_job, start, target) == "unauthorized"
    with pytest.raises(KeyError):
        media.release_restored_request(target, task.id, job.id, "key")
    for other in (publisher, CreationExecutionActor.account(SPACE, TARGET, OTHER),
                  CreationExecutionActor.account(SPACE, ORIGIN, MEMBER)):
        with pytest.raises(PermissionError):
            graphic_source_facts(repo, store, SPACE, "task", reference, actor=other)
        with pytest.raises(MediaResultRejected) as missing:
            results.read(media, task.id, job.id, other, scheduler=None)
        assert missing.value.status_code == 404
        assert results.list(media, task, other, scheduler=None)["items"] == []
    revoked.add(target)
    with pytest.raises(MediaResultRejected) as missing:
        results.read(media, task.id, job.id, target, scheduler=None)
    assert missing.value.status_code == 404
    revoked.clear()
    assert recipient.post("/api/workspace-backups/activate", json=request).json() == opened.json()
    with closing(sqlite3.connect(Path(opened.json()["database"]))) as conn:
        assert conn.execute("SELECT count(*) FROM workspace_restore_requests").fetchone()[0] == 0
        assert conn.execute("SELECT target_path FROM workspace_restore_graphic_files").fetchone() == (str(copied_path),)

    replacement = copied_path.with_name("replacement.png")
    replacement.write_bytes(image.getvalue())
    replacement.replace(copied_path)
    with pytest.raises(ValueError, match="文件修订已变化"):
        resolve_graphic_source(repo, store, SPACE, "task", reference)
    assert graphic_sources(repo, SPACE, "task", store) == []
    with pytest.raises(MediaResultRejected) as missing:
        results.read(media, task.id, job.id, target, scheduler=None)
    assert missing.value.status_code == 404
    assert results.list(media, task, target, scheduler=None)["items"] == []
    assert repo.job_records.get_job_run(SPACE, job.id) == original_job
    assert resolve_graphic_source(original_repository, original_store, SPACE, "task", reference) == original_path
