import fcntl
import hashlib
import json
from dataclasses import asdict
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.creation.contracts import CreationTask, JobRun, TaskEvent
from app.creation_execution import CreationExecutionActor
from app.device_resource_preparation import _atomic_json
from app.device_resource_profile import _digest
from app.device_scheduler import production_device_blocker
from app.device_session_routes import build_device_session_router
from app.host_resource_probes import SCENE_PREPARATION_UNIT
from app.local_members import LocalMemberService, LocalMembersError
from app.models import utc_now
from app.production import ProductionRepository
from app.materials.contracts import MaterialAsset
from app.scene_window_preparation import SceneWindowPreparation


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

    preparation = SceneWindowPreparation(
        repository=repo, profile_path=tmp_path / "profile.json", device=None, settings=None,
        verify_identity=None, write_paths=dict.fromkeys(("database", "output", "temporary"), tmp_path),
    )
    app = FastAPI()
    app.include_router(build_device_session_router(
        workspace_for=lambda: lambda request: "local", require_actor_for=lambda: require_actor,
        request_actor_for=None, runtime_for=never_start_runtime, control_for=None, repository_for=lambda: repo,
        execution_for=None, heartbeat_type_for=None, executor_type_for=None, quality_kind_for=None,
        cover_kind_for=None, person_kind_for=None, narration_kind_for=None, task_media_kind_for=None,
        preparation_application_for=lambda **_: SimpleNamespace(service=preparation),
    ))
    with TestClient(app) as client:
        yield SimpleNamespace(repo=repo, next_repo=next_repo, client=client, owner=owner,
                              owner_token=owner_token, other_token=other_token, lock=lock, ledger=ledger,
                              preparation=preparation)


def cancel(qa, token=None, reason="已结束这次分析", *, request_id="scene"):
    return qa.client.post(
        f"/api/device/queue/{request_id}/cancel-private-material-analysis", json={"reason": reason},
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


def test_only_the_scene_named_in_the_sealed_preparation_is_protected(qa):
    scene_a, scene_b, plan_id = "a" * 32, "b" * 32, "c" * 32
    qa.repo.material_assets.save_asset(MaterialAsset(
        "asset-b", "local", "alternate.mp4", str(qa.lock.parent / "library/alternate.mp4"),
        1, utc_now(), owner_user_id=qa.owner.member_id,
    ))
    plan = {"id": plan_id, "workspace_id": "local", "member_id": qa.owner.member_id,
            "shape": {"scene_request_id": scene_a}}
    plan["input_digest"] = _digest(plan)
    with qa.repo.connection_factory() as conn:
        conn.execute("UPDATE device_work_requests SET id=? WHERE id='scene'", (scene_a,))
        add_scene_request(conn, scene_b, asset_id="asset-b")
        add_scene_request(conn, "prep", asset_id=plan_id)
        conn.execute(
            """UPDATE device_work_requests SET owner_type='device_preparation', owner_id=?,
               unit_key=?,input_digest=?,member_id=?,work_class='normal_make' WHERE id='prep'""",
            (plan_id, SCENE_PREPARATION_UNIT, plan["input_digest"], qa.owner.member_id),
        )
    missing = cancel(qa, qa.owner_token, request_id=scene_b)
    assert missing.status_code == 409 and "无法核实" in missing.json()["detail"]
    _atomic_json(qa.preparation._plan_path(plan_id), plan)
    assert cancel(qa, qa.owner_token, request_id=scene_a).status_code == 409
    result = cancel(qa, qa.owner_token, request_id=scene_b)
    assert result.status_code == 200 and result.json()["request_id"] == scene_b
    with qa.repo.connection_factory() as conn:
        assert [tuple(row) for row in conn.execute(
            "SELECT id,state FROM device_work_requests ORDER BY id",
        )] == [(scene_a, "blocked"), (scene_b, "cancelled"), ("prep", "blocked")]


@pytest.mark.parametrize(("sealed_version", "expected_status"), [("v1", 409), ("v2", 200)])
def test_cover_dependency_uses_only_its_sealed_timeline(qa, sealed_version, expected_status):
    task = CreationTask(
        id="task", workspace_id="local", plan_id="plan", name="Test", scenario="knowledge_explanation",
        current_timeline_version_id="v2",
    )
    with qa.repo.connection_factory() as conn:
        conn.execute(
            """INSERT INTO creation_tasks (id,workspace_id,plan_id,payload,updated_at)
               VALUES ('task','local','plan',?,'time')""",
            (json.dumps(asdict(task), default=str),),
        )
        for version, asset_id, sequence, parent in (
            ("v1", "asset", 1, None), ("v2", "other-asset", 2, "v1"),
        ):
            conn.execute(
                """INSERT INTO timeline_versions
                   (id,workspace_id,task_id,parent_version_id,sequence,snapshot_json,created_at)
                   VALUES (?,'local','task',?,?,?,'time')""",
                (version, parent, sequence, json.dumps({"montage": {"clips": [{"asset_id": asset_id}]}})),
            )
        conn.execute(
            """INSERT INTO material_segment_usage
               (workspace_id,plan_id,clip_id,asset_id,segment_id,used_at,task_id,timeline_version_id)
               VALUES ('local','plan','clip','asset','segment','time','task','v1')""",
        )
        operation = json.dumps({"base_version_id": sealed_version})
        job = qa.repo.job_records.create_job_run(JobRun(
            id="cover", workspace_id="local", task_id="task", kind="cover_frame_generation",
            idempotency_key="cover:proposal", input_digest=hashlib.sha256(operation.encode()).hexdigest(),
        ), connection=conn)
        qa.repo.execution_records.append_task_event(TaskEvent(
            id="event_cover_cover_start", workspace_id="local", task_id="task", job_id=job.id,
            event_type="cover_submitted", payload={"command": {"operation_json": operation}},
            created_at=job.created_at,
        ), connection=conn)
    response = cancel(qa, qa.owner_token)
    assert response.status_code == expected_status, response.text
