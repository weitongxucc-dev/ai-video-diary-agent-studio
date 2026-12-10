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


def client(settings, accounts, principal, host="127.0.0.1"):
    app = FastAPI()

    @app.middleware("http")
    async def verified_identity(request, call_next):
        request.state.principal = principal
        return await call_next(request)

    app.include_router(build_workspace_backup_router(
        local_host=lambda address: address == "127.0.0.1",
        settings_for=lambda: settings, accounts_for=lambda: accounts,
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
