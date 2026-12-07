import fcntl
import hashlib
import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.creation_execution import CreationExecutionActor
from app.device_scheduler import production_device_blocker
from app.device_session_routes import build_device_session_router
from app.local_members import LocalMemberService, LocalMembersError
from app.models import utc_now
from app.production import ProductionRepository
from app.materials.contracts import MaterialAsset


def add_scene_request(conn, request_id="scene", *, asset_id="asset", workspace_id="local"):
    conn.execute(
        """INSERT INTO device_work_requests
           (id,workspace_id,owner_type,owner_id,input_digest,unit_key,source_refs_json,
            work_class,policy,first_ready_at_utc,state,wait_reason,resources_json,created_at,updated_at)
           VALUES (?,?,?,?,?,?,?,'background','asap',?,'blocked','dependency',?,?,?)""",
        (request_id, workspace_id, "material_asset", asset_id, "a"*64,
         "scene-window:v1:0:" + "b"*64, "[]", "time", '{"kind":"material_scene_window"}', "time", "time"),
    )


@pytest.fixture
def qa(tmp_path, monkeypatch):
    library = tmp_path / "library"
    library.mkdir()
    repo = ProductionRepository(tmp_path / "old.sqlite", library)
    next_repo = ProductionRepository(tmp_path / "next.sqlite", library)
    members = LocalMemberService(repo.database_path)
    owner, owner_token = members.whoami(None)
    _, other_token = members.join(members.create_invite_code(), "Other uploader")
    asset = MaterialAsset("asset", "local", "clip.mp4", str(library / "clip.mp4"), 1, utc_now(),
                          owner_user_id=owner.member_id)
    repo.material_assets.save_asset(asset)
    lock = tmp_path / "device.lock"
    lock.touch()
    ledger = lock.with_suffix(".lock.state")
    ledger.write_text(json.dumps({"state": "free", "database_path": str(repo.database_path), "generation": 8}))
    with repo.connection_factory() as conn:
        conn.execute("UPDATE device_permit SET generation=8, lock_key=?",
                     (hashlib.sha256(str(lock).encode()).hexdigest(),))
        add_scene_request(conn)
    monkeypatch.setattr("app.device_session_routes.device_lock_path", lambda: lock)

    def require_actor(request, workspace_id):
        try:
            member, _ = members.whoami(request.headers.get("X-Local-Member-Token"))
        except LocalMembersError as exc:
            raise HTTPException(401, str(exc)) from exc
        return CreationExecutionActor(workspace_id, member.member_id)

    def never_start_runtime():
        pytest.fail("cancellation must not start the device runtime")

    app = FastAPI()
    app.include_router(build_device_session_router(
        workspace_for=lambda: lambda request: "local", require_actor_for=lambda: require_actor,
        request_actor_for=None, runtime_for=never_start_runtime, control_for=None, repository_for=lambda: repo,
        execution_for=None, heartbeat_type_for=None, executor_type_for=None, quality_kind_for=None,
        cover_kind_for=None, person_kind_for=None, narration_kind_for=None, task_media_kind_for=None,
        preparation_application_for=None,
    ))
    with TestClient(app) as client:
        yield SimpleNamespace(repo=repo, next_repo=next_repo, client=client, owner=owner,
                              owner_token=owner_token, other_token=other_token, lock=lock, ledger=ledger)


def cancel(qa, token=None, reason="已结束这次分析"):
    return qa.client.post(
        "/api/device/queue/scene/cancel-private-material-analysis", json={"reason": reason},
        headers={} if token is None else {"X-Local-Member-Token": token},
    )


def test_owner_cancels_one_request_and_replays_audit_after_handoff(qa):
    assert production_device_blocker(qa.next_repo.database_path, qa.lock, None)
    original_ledger = qa.ledger.read_bytes()
    original_asset = qa.repo.get_asset("local", "asset")
    response = cancel(qa, qa.owner_token)
    assert response.status_code == 200, response.text
    receipt = response.json()
    assert receipt == {
        "request_id": "scene", "asset_id": "asset", "state": "cancelled",
        "actor_id": qa.owner.member_id, "prior_state": "blocked", "prior_wait_reason": "dependency",
        "reason": "已结束这次分析", "audit_id": receipt["audit_id"], "cancelled_at": receipt["cancelled_at"],
    }
    assert qa.repo.get_asset("local", "asset") == original_asset
    assert qa.ledger.read_bytes() == original_ledger
    assert production_device_blocker(qa.next_repo.database_path, qa.lock, None) is None
    qa.ledger.write_text(json.dumps({"state": "free", "database_path": str(qa.next_repo.database_path), "generation": 8}))
    assert cancel(qa, qa.owner_token).json() == receipt
    assert cancel(qa, qa.owner_token, reason="另外一个理由").status_code == 409
    with qa.repo.connection_factory() as conn:
        assert conn.execute("SELECT count(*) FROM private_scene_cancellations").fetchone()[0] == 1


@pytest.mark.parametrize(("boundary", "status"), [
    ("anonymous", 403), ("other_uploader", 404), ("shared", 404), ("wrong_workspace", 404),
    ("ever_granted", 409), ("checkpoint", 409), ("dependent_work", 409), ("live_lease", 409),
])
def test_refusal_leaves_request_history_and_permit_intact(qa, boundary, status):
    token = qa.owner_token
    with qa.repo.connection_factory() as conn:
        if boundary == "anonymous":
            token = None
        elif boundary == "other_uploader":
            token = qa.other_token
        elif boundary == "shared":
            conn.execute("UPDATE material_assets SET visibility='shared'")
        elif boundary == "wrong_workspace":
            conn.execute("UPDATE device_work_requests SET workspace_id='elsewhere'")
        elif boundary == "ever_granted":
            conn.execute("UPDATE device_work_requests SET last_grant_generation=7")
        elif boundary == "checkpoint":
            conn.execute("UPDATE device_work_requests SET checkpoint_ref='existing-scene-result'")
        elif boundary == "dependent_work":
            add_scene_request(conn, "consumer", asset_id="another-asset")
            dep = {"workspace_id": "local", "object_type": "material_asset", "object_id": "asset", "version": "v1"}
            conn.execute("UPDATE device_work_requests SET source_refs_json=? WHERE id='consumer'", (json.dumps([dep]),))
        requests = conn.execute("SELECT * FROM device_work_requests ORDER BY id").fetchall()
    ledger = qa.ledger.read_bytes()
    with qa.lock.open("rb") as held:
        if boundary == "live_lease":
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        response = cancel(qa, token)
    assert response.status_code == status, response.text
    with qa.repo.connection_factory() as conn:
        assert conn.execute("SELECT * FROM device_work_requests ORDER BY id").fetchall() == requests
        assert conn.execute("SELECT count(*) FROM private_scene_cancellations").fetchone()[0] == 0
    assert qa.ledger.read_bytes() == ledger
