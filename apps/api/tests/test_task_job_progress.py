"""任务作业进度：只读已落库的作业行，估时无样本就写未知。

只用隔离临时库，不启调度、不跑模型。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.conversation_repository import ConversationRepository
from app.production import ProductionRepository
from app.job_progress import job_progress_view
from app.creation.plan_contracts import CreationPlan
from app.creation.contracts import CreationPlanVoiceReference, CreationTask, JobRun, TaskEvent

WORKSPACE = "workspace-job"


def make_repo(tmp_path: Path) -> ProductionRepository:
    library = tmp_path / "曜核AI IP一体机"
    library.mkdir(exist_ok=True)
    return ProductionRepository(
        tmp_path / "production.sqlite",
        library,
        duration_reader=lambda path: 1.0,
        scene_reader=lambda path, duration: [],
    )


def seed_task(repo: ProductionRepository, workspace_id: str, task_id: str, *, owner_user_id: str) -> None:
    plan = CreationPlan(
        id=f"plan-{task_id}", workspace_id=workspace_id, goal="测试进度", name="进度任务",
        target_count=1, language="zh-CN", aspect_ratio="9:16", duration_target_seconds=30,
        knowledge_references=[], source_references=[],
        selected_voice=CreationPlanVoiceReference(
            profile_id="voice_1", version="v1", person_profile_id="person_1", person_version="v1",
            person_authorization_id="auth_1", person_authorization_version="v1",
            authorization_id="voice_auth_1", authorization_version="v1",
            language="zh-CN", model_id="test"),
        pronunciation_references=[], approved_asset_count=0, approved_clip_count=0,
        material_rule_summary="测试", model_snapshot=[], confirmation_points=[], blockers=[],
        preflight_fingerprint=f"fingerprint-{task_id}",
    )
    task = CreationTask(
        id=task_id, workspace_id=workspace_id, plan_id=plan.id, name=plan.name,
        scenario="knowledge_explanation", stage="montage", owner_user_id=owner_user_id,
    )
    repo.plan_confirmation.confirm_creation_plan(plan, task, verified_owner_user_id=owner_user_id)
    assert repo.task_records.get_creation_task(workspace_id, task_id).owner_user_id == owner_user_id


@pytest.fixture
def client(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    from app.local_members import LocalMemberService
    members = LocalMemberService(repo.database_path)
    member, token = members.join(members.create_invite_code(), '进度HTTP隔离成员')
    monkeypatch.setattr(main_module, 'auth_context', SimpleNamespace(enabled=False))
    monkeypatch.setattr(main_module, 'local_members_service', members)
    monkeypatch.setattr(main_module, "production_repo", repo)
    monkeypatch.setattr(
        main_module,
        "current_workspace_id",
        lambda request: request.headers.get("x-test-workspace", WORKSPACE),
    )
    monkeypatch.setattr(main_module, '_creation_runtime', lambda: pytest.fail('job progress must not start runtime'))
    client = TestClient(main_module.app, headers={'X-Local-Member-Token':token})
    client.member_id = member.member_id
    client.repo = repo  # type: ignore[attr-defined]
    return client


def test_media_timing_reads_only_authorized_units_from_the_exact_job(client, monkeypatch):
    repo = client.repo
    ws = main_module.LEGACY_WORKSPACE_ID
    monkeypatch.setattr(main_module, "current_workspace_id", lambda request: request.headers.get("x-test-workspace", ws))
    task, job = "timing-task", "original-job"
    seed_task(repo, ws, task, owner_user_id=client.member_id)
    seed_task(repo, ws, "neighbor-task", owner_user_id=client.member_id)
    for job_id, task_id in [(job, task), ("newer-job", task), ("neighbor", "neighbor-task")]:
        repo.job_records.create_job_run(JobRun(
            id=job_id, workspace_id=ws, task_id=task_id, kind="creation_task_execution",
            idempotency_key=job_id, input_digest="original-input",
        ))
    at = datetime(2026, 12, 11, 12, tzinfo=UTC)

    def device_request(conn, request_id, owner_id, unit_key, member_id=client.member_id):
        conn.execute("""INSERT INTO device_work_requests
            (id,workspace_id,member_id,owner_type,owner_id,input_digest,unit_key,source_refs_json,
             work_class,policy,first_ready_at_utc,state,resources_json,created_at,updated_at,
             last_grant_generation,attempt_number)
            VALUES (?,?,?,'creation_job',?,'original-input',?,'[]','normal_make','asap',?,'done','{}',?,?,27,2)""",
            (request_id, ws, member_id, owner_id, unit_key, at.isoformat(), at.isoformat(), at.isoformat()))

    with repo.connection_factory() as conn:
        device_request(conn, "request-a", job, "segment_video:opening:digest")
        device_request(conn, "request-b", job, "render:picture:digest")
        device_request(conn, "request-audio", job, "render:audio-encode:v1:digest")
        device_request(conn, "request-other-member", job, "segment_video:member:digest", "other-member")
        device_request(conn, "request-newer", "newer-job", "segment_video:next:digest")
        conn.executemany("""INSERT INTO device_request_queue_windows
            (request_id,attempt_number,queued_at_utc,permit_generation,granted_at_utc) VALUES (?,?,?,?,?)""", [
                ("request-a", 1, at.isoformat(), 21, (at + timedelta(milliseconds=179)).isoformat()),
                ("request-audio", 1, at.isoformat(), 22, (at + timedelta(milliseconds=379)).isoformat()),
                ("request-a", 1, (at + timedelta(seconds=2)).isoformat(), 23, (at + timedelta(seconds=3)).isoformat()),
                ("request-a", 2, (at + timedelta(seconds=5)).isoformat(), 24, (at + timedelta(seconds=4)).isoformat()),
                ("request-other-member", 1, at.isoformat(), 26, (at + timedelta(milliseconds=1234)).isoformat()),
                ("request-newer", 1, at.isoformat(), 27, (at + timedelta(milliseconds=987)).isoformat()),
            ])

    def event(name, kind, request_id, generation, unit_key, milliseconds, *, owner=job, **facts):
        repo.execution_records.append_task_event(TaskEvent(
            id=name, workspace_id=ws, task_id=task, job_id=owner,
            event_type=f"task_execution_unit_{kind}", created_at=at + timedelta(milliseconds=milliseconds),
            payload={"request_id": request_id, "permit_generation": generation, "unit_key": unit_key,
                     "usage_id": f"{request_id}:{generation}", **facts},
        ))

    opening = "segment_video:opening:digest"
    event("first-start", "started", "request-a", 20, opening, 100)
    event("second-start", "started", "request-a", 21, opening, 200)
    event("second-end", "settled", "request-a", 21, opening, 325, usage_source="local_execution_measurement",
          elapsed_seconds=52)
    event("wrong-first-end", "settled", "request-a", 20, opening, 450,
          usage_source="local_execution_measurement", usage_id="request-a:21")
    event("zero-start", "started", "request-a", 22, opening, 500)
    event("zero-end", "settled", "request-a", 22, opening, 500, usage_source="local_execution_measurement")
    event("duplicate-start-1", "started", "request-a", 23, opening, 550)
    event("duplicate-start-2", "started", "request-a", 23, opening, 560)
    event("duplicate-end", "settled", "request-a", 23, opening, 650, usage_source="local_execution_measurement")
    event("skew-start", "started", "request-a", 24, opening, 800)
    event("skew-end", "settled", "request-a", 24, opening, 700, usage_source="local_execution_measurement")
    event("recovered-start", "started", "request-b", 25, "render:picture:digest", 900, phase="picture_fragment")
    event("recovered-end", "settled", "request-b", 25, "render:picture:digest", 3000,
          usage_source="picture_fragment_worker_output_measurement", output_bytes=0)
    event("foreign-start", "started", "request-other-member", 26, "segment_video:member:digest", 4000)
    event("neighbor-start", "started", "request-newer", 27, "segment_video:next:digest", 5000, owner="newer-job")
    event("wrong-owner", "started", "request-newer", 27, "segment_video:next:digest", 5100)

    url = f"/api/creation-tasks/{task}/job-runs/{job}/timing"
    response = client.get(url)
    assert response.status_code == 200, response.text
    receipt = response.json()
    assert (receipt["workspace_id"], receipt["task_id"], receipt["job_id"]) == (ws, task, job)
    assert receipt["device_queue_ms"] is None
    queue = receipt["device_queue_windows"]
    assert queue[0] == {"request_id": "request-a", "attempt_number": None, "epoch": None,
                        "permit_generation": 20, "phase": "segment_video",
                        "queued_at": None, "granted_at": None, "duration_ms": None}
    assert next(window for window in queue if window["permit_generation"] == 25)["phase"] == "picture_fragment"
    measured = [window for window in queue if window["duration_ms"] is not None]
    assert [(row["request_id"], row["phase"], row["attempt_number"], row["permit_generation"], row["duration_ms"])
            for row in measured] == [("request-a", "segment_video", 1, 21, 179),
                                     ("request-audio", "audio_delivery", 1, 22, 379),
                                     ("request-a", "segment_video", 1, 23, 1000)]
    assert measured[0]["queued_at"] == measured[1]["queued_at"]
    assert len({row["epoch"] for row in measured}) == 3
    assert queue[-1]["attempt_number"] == 2 and queue[-1]["permit_generation"] == 24
    assert queue[-1]["queued_at"] is not None and queue[-1]["granted_at"] is not None
    assert queue[-1]["duration_ms"] is None
    units = receipt["media_units"]
    assert [unit["duration_ms"] for unit in units] == [None, 125, 0, None, None, None]
    assert units[0]["settled_at"] is None
    assert datetime.fromisoformat(units[1]["started_at"]) == at + timedelta(milliseconds=200)
    assert datetime.fromisoformat(units[1]["settled_at"]) == at + timedelta(milliseconds=325)
    assert units[-1]["phase"] == "picture_fragment"
    assert client.get(url, headers={"x-test-workspace": "another-workspace"}).status_code == 404
    assert client.get(url.replace(job, "neighbor")).status_code == 404

    members = main_module.local_members_service
    _, other_token = members.join(members.create_invite_code(), "另一隔离成员")
    assert client.get(url, headers={"X-Local-Member-Token": other_token}).status_code == 404


def test_a_running_job_reports_real_progress_elapsed_and_updated_time(client):
    repo = client.repo
    seed_task(repo, WORKSPACE, "task-job-1", owner_user_id=client.member_id)
    repo.job_records.create_job_run(JobRun(
        id="job-running", workspace_id=WORKSPACE, task_id="task-job-1",
        kind="creation_task_montage_render", idempotency_key="render:1", input_digest="d1",
    ))
    repo.job_records.claim_job_run(WORKSPACE, "job-running")
    repo.job_records.update_job_run_progress(WORKSPACE, "job-running", 40)

    response = client.get("/api/creation-tasks/task-job-1/job-runs")

    assert response.status_code == 200
    body = response.json()
    assert body["total_count"] == 1
    current = body["current"]
    assert (current["id"], current["status"], current["progress"]) == ("job-running", "running", 40)
    assert current["started_at"] is not None
    assert current["updated_at"] is not None
    # 运行中的已耗时按服务端此刻实时算，不会停在最近一次更新时间上。
    assert current["elapsed_seconds"] is not None and current["elapsed_seconds"] >= 0
    # 本次已耗时不是对下一次的可信预测样本：两项估时都明确未知。
    assert current["processing_estimate_seconds"] is None
    assert current["estimate_basis"] is None
    # 排队等待没有落库依据时不编造。
    assert current["wait_estimate_seconds"] is None


def execution_turn(conversations, member_id, task_id, *, workspace_id=WORKSPACE, action="start"):
    chat = conversations.create(workspace_id, member_id, "task", task_id)
    chat = conversations.save_draft(chat["id"], workspace_id, member_id, "开始制作", chat["draft_version"])
    turn, created = conversations.create_turn_idempotent(
        chat["id"], workspace_id, member_id, chat["draft_text"], str(uuid4()), chat["draft_version"],
        request_context={"kind": "task", "task_id": task_id},
    )
    assert created
    return {"workspace_id": workspace_id, "member_id": member_id, "task_id": task_id,
            "conversation_id": chat["id"], "assistant_turn_id": turn["id"], "action": action}


@pytest.mark.parametrize("mismatch", [None, "other_device", "other_account", "missing_actor", "malformed"])
def test_signed_job_origin_requires_the_same_execution_actor_and_conversation_user(tmp_path, mismatch):
    from app.creation_execution import CreationExecutionActor

    repo = make_repo(tmp_path)
    workspace, user, device = (str(uuid4()) for _ in range(3))
    task_id = "phone-command"
    seed_task(repo, workspace, task_id, owner_user_id=user)
    source = execution_turn(ConversationRepository(repo.database_path), user, task_id, workspace_id=workspace)
    actor = CreationExecutionActor.account(workspace, device, str(uuid4()) if mismatch == "other_account" else user)
    start = actor.identity_payload()
    if mismatch == "malformed":
        start["device_id"] = str(uuid4())
    if mismatch != "missing_actor":
        source["actor_identity"] = (CreationExecutionActor.account(workspace, str(uuid4()), user).identity_payload()
                                    if mismatch == "other_device" else start)
    job = repo.creation_execution_jobs.create_creation_execution_job(JobRun(
        id="phone-job", workspace_id=workspace, task_id=task_id,
        kind="creation_task_execution", idempotency_key="phone-job", input_digest="input",
    ), start_payload={**start, "input_digest": "input"}, execution_source=source)
    read_origin = repo.execution_records.read_job_progress_assistant_turn
    assert read_origin(job, user) == (None if mismatch else source["assistant_turn_id"])
    assert read_origin(job, str(uuid4())) is None


def test_current_job_progress_exposes_only_the_members_original_execution_turn(client):
    repo = client.repo
    task_id = "shared-progress"
    seed_task(repo, WORKSPACE, task_id, owner_user_id=client.member_id)
    repo.task_records.set_creation_task_visibility(WORKSPACE, task_id, "shared")
    conversations = ConversationRepository(repo.database_path)
    original = execution_turn(conversations, client.member_id, task_id)
    job = repo.creation_execution_jobs.create_creation_execution_job(JobRun(
        id="bound-job", workspace_id=WORKSPACE, task_id=task_id,
        kind="creation_task_execution", idempotency_key="bound-job", input_digest="frozen-input",
    ), start_payload={"member_id": client.member_id, "input_digest": "frozen-input"}, execution_source=original)
    for action in ("observe", "resume", "start"):
        source = execution_turn(conversations, client.member_id, task_id, action=action)
        repo.creation_execution_jobs.bind_creation_execution_source(job, source)
    before = repo.execution_records.list_task_events(WORKSPACE, task_id)

    url = f"/api/creation-tasks/{task_id}/job-runs"
    response = client.get(url)
    assert response.status_code == 200, response.text
    current = response.json()["current"]
    assert (current["id"], current["status"], current["assistant_turn_id"]) == (
        job.id, "queued", original["assistant_turn_id"],
    )
    assert "assistant_turn_id" not in response.json()["items"][0]

    members = main_module.local_members_service
    _, other_token = members.join(members.create_invite_code(), "另一隔离成员")
    shared = client.get(url, headers={"X-Local-Member-Token": other_token})
    assert shared.status_code == 200, shared.text
    assert shared.json()["current"]["id"] == job.id
    assert shared.json()["current"]["assistant_turn_id"] is None
    assert repo.execution_records.list_task_events(WORKSPACE, task_id) == before
    assert repo.job_records.get_job_run(WORKSPACE, job.id) == job

    # A newer quality check must not hide the original execution's owner.
    repo.job_records.claim_job_run(WORKSPACE, job.id)
    repo.job_records.finish_job_run(WORKSPACE, job.id, status="succeeded")
    quality = repo.job_records.create_job_run(JobRun(
        id="quality-job", workspace_id=WORKSPACE, task_id=task_id,
        kind="quality_check", idempotency_key="quality-job", input_digest="quality-input",
    ))
    assert client.get(url).json()["current"]["id"] == quality.id
    scoped = client.get(url, params={"job_id": job.id}).json()
    assert scoped["current"]["assistant_turn_id"] == original["assistant_turn_id"]
    assert [item["id"] for item in scoped["items"]] == [job.id]
    assert scoped["total_count"] == 1
    other = client.get(url, params={"job_id": job.id}, headers={"X-Local-Member-Token": other_token})
    assert other.json()["current"]["assistant_turn_id"] is None
    seed_task(repo, WORKSPACE, "other-task", owner_user_id=client.member_id)
    absent = client.get("/api/creation-tasks/other-task/job-runs", params={"job_id": job.id}).json()
    assert absent["current"] is None and absent["items"] == []


@pytest.mark.parametrize("other_chat", [False, True])
def test_first_start_by_continuation_identifies_only_its_own_user_command(client, other_chat):
    repo = client.repo
    task_id = "continued-job"
    seed_task(repo, WORKSPACE, task_id, owner_user_id=client.member_id)
    conversations = ConversationRepository(repo.database_path)
    command = execution_turn(conversations, client.member_id, task_id)
    root = command["assistant_turn_id"]
    conversations.finish_turn(root, "completed")
    if other_chat:
        chat_id = conversations.create(WORKSPACE, client.member_id, "task", task_id)["id"]
    else:
        chat_id = command["conversation_id"]
    child = str(uuid4())
    # Replay the persisted shape of an autonomous follow-up, without a new user message.
    with repo._connect() as conn:
        timestamp = datetime.now(UTC).isoformat()
        conn.execute("""INSERT INTO assistant_conversation_turns
            (id,conversation_id,sequence,user_message,assistant_text,status,events_json,created_at,updated_at)
            VALUES(?,?,2,'','','running','[]',?,?)""", (child, chat_id, timestamp, timestamp))
        conn.execute("""INSERT INTO assistant_conversation_request_receipts
            (client_request_id,conversation_id,workspace_id,member_id,scope_kind,scope_id,user_message,
             expected_draft_version,request_context_json,outcome,turn_id,created_at)
            VALUES(?,?,?,?,'task',?,'',0,json_object('kind','task','task_id',?,
                'source_kind','business_event','original_turn_id',?),'consumed',?,?)""",
            (child, chat_id, WORKSPACE, client.member_id, task_id, task_id, root, child, timestamp))
    job = repo.creation_execution_jobs.create_creation_execution_job(JobRun(
        id="continuation-job", workspace_id=WORKSPACE, task_id=task_id,
        kind="creation_task_execution", idempotency_key="continued", input_digest="original-input",
    ), start_payload={"member_id": client.member_id, "input_digest": "original-input"},
        execution_source={**command, "assistant_turn_id": child, "conversation_id": chat_id})
    progress = client.get(f"/api/creation-tasks/{task_id}/job-runs", params={"job_id": job.id})
    assert progress.json()["current"]["assistant_turn_id"] == (None if other_chat else root)


@pytest.mark.parametrize("mismatch", [
    "old_record", "digest", "different_job", "other_task", "other_workspace", "ambiguous", "later_start", "resume",
])
def test_current_job_progress_leaves_unverified_turns_unknown(client, mismatch):
    repo = client.repo
    task_id = "job-origin"
    seed_task(repo, WORKSPACE, task_id, owner_user_id=client.member_id)
    conversations = ConversationRepository(repo.database_path)
    job = repo.creation_execution_jobs.create_creation_execution_job(JobRun(
        id="current-job", workspace_id=WORKSPACE, task_id=task_id,
        kind="creation_task_execution", idempotency_key="current-job", input_digest="current-input",
    ), start_payload={"member_id": client.member_id, "input_digest": "current-input"})
    source = execution_turn(
        conversations, client.member_id, "other-task" if mismatch == "other_task" else task_id,
        workspace_id="other-workspace" if mismatch == "other_workspace" else WORKSPACE,
    )
    payload = {"job_id": job.id, "input_digest": job.input_digest,
               "original_start_event_id": f"event_{job.id}_start",
               "source": {**source, "workspace_id": WORKSPACE, "task_id": task_id}}
    if mismatch in ("later_start", "resume"):
        del payload["original_start_event_id"]
        payload["source"]["action"] = "resume" if mismatch == "resume" else "start"
    elif mismatch == "old_record":
        del payload["source"]["action"]
    elif mismatch == "digest":
        payload["input_digest"] = "older-input"
    elif mismatch == "different_job":
        payload["job_id"] = "other-job"
    elif mismatch == "ambiguous":
        second_turn = execution_turn(conversations, client.member_id, task_id)
        repo.execution_records.append_task_event(TaskEvent(
            id=f"event_assistant_execution_locator_{second_turn['assistant_turn_id']}",
            workspace_id=WORKSPACE, task_id=task_id, job_id=job.id,
            event_type="assistant_execution_located", payload={**payload, "source": second_turn},
        ))
    repo.execution_records.append_task_event(TaskEvent(
        id=f"event_assistant_execution_locator_{source['assistant_turn_id']}",
        workspace_id=WORKSPACE, task_id=task_id, job_id=job.id,
        event_type="assistant_execution_located", payload=payload,
    ))

    response = client.get(f"/api/creation-tasks/{task_id}/job-runs")
    assert response.status_code == 200, response.text
    assert response.json()["current"]["id"] == job.id
    assert response.json()["current"]["assistant_turn_id"] is None


def test_job_progress_keeps_each_persisted_jobs_creation_and_latest_start_separate(client):
    task_id = "elapsed-job-task"
    repo = client.repo
    seed_task(repo, WORKSPACE, task_id, owner_user_id=client.member_id)
    ConversationRepository(repo.database_path)
    created = datetime.fromisoformat("2026-12-14T02:28:23.719538+00:00")
    latest_start = datetime.fromisoformat("2026-12-14T02:29:21.000706+00:00")
    finished = datetime.fromisoformat("2026-12-14T02:29:23.642611+00:00")

    for label, created_at, started_at, finished_at, status in (
        ("completed", created, latest_start, finished, "succeeded"),
        ("interrupted-no-end", created - timedelta(seconds=40), latest_start, None, "interrupted"),
        ("failed-inverted-end", created - timedelta(seconds=30), latest_start, created, "failed"),
        ("cancelled-before-start", created - timedelta(seconds=20), None, created, "cancelled"),
    ):
        repo.job_records.create_job_run(JobRun(
            id=label, workspace_id=WORKSPACE, task_id=task_id,
            kind="creation_task_execution", idempotency_key=label, input_digest=label,
            created_at=created_at,
        ))
        # Seed the persisted historical timestamps, including legacy incomplete receipts.
        with repo._connect() as conn:
            conn.execute(
                "UPDATE job_runs SET status=?, attempt=?, started_at=?, finished_at=?, updated_at=? "
                "WHERE workspace_id=? AND id=?",
                (status, 6 if started_at else 0, started_at.isoformat() if started_at else None,
                 finished_at.isoformat() if finished_at else None, (finished + timedelta(seconds=25)).isoformat(),
                 WORKSPACE, label),
            )

    route = f"/api/creation-tasks/{task_id}/job-runs"
    response = client.get(route)
    assert response.status_code == 200
    payload = response.json()
    history = {item["id"]: item for item in payload["items"]}
    assert payload["current"]["id"] == "completed"
    assert payload["current"]["since_created_seconds"] == pytest.approx(59.923073)
    assert payload["current"]["elapsed_seconds"] == pytest.approx(2.641905)
    assert history["completed"]["since_created_seconds"] == payload["current"]["since_created_seconds"]
    assert history["completed"]["elapsed_seconds"] == payload["current"]["elapsed_seconds"]
    for label in ("interrupted-no-end", "failed-inverted-end"):
        assert history[label]["since_created_seconds"] is None
        assert history[label]["elapsed_seconds"] is None
    assert history["cancelled-before-start"]["since_created_seconds"] == 20
    assert history["cancelled-before-start"]["elapsed_seconds"] is None
    assert client.get(route).json() == payload


@pytest.mark.parametrize("status, started, old_finish, recent_seconds", [
    ("queued", False, False, None),
    pytest.param("queued", True, True, 8, id="resumed-queue-with-old-finish"),
    ("running", True, False, 8),
])
def test_open_jobs_use_server_time_for_their_own_age(status, started, old_finish, recent_seconds):
    created = datetime(2026, 12, 14, 2, 28, tzinfo=UTC)
    run = JobRun(
        id="open", workspace_id=WORKSPACE, task_id="task", kind="creation_task_execution",
        idempotency_key="open", input_digest="input", status=status,
        created_at=created, started_at=created + timedelta(seconds=12) if started else None,
        finished_at=created + timedelta(seconds=14) if old_finish else None,
        updated_at=created + timedelta(seconds=15),
    )

    progress = job_progress_view(run, now=created + timedelta(seconds=20))

    assert progress.since_created_seconds == 20
    assert progress.elapsed_seconds == recent_seconds


def test_a_finished_failed_job_keeps_its_failure_reason_across_reopen(client):
    repo = client.repo
    seed_task(repo, WORKSPACE, "task-job-2", owner_user_id=client.member_id)
    repo.job_records.create_job_run(JobRun(
        id="job-failed", workspace_id=WORKSPACE, task_id="task-job-2",
        kind="creation_task_montage_render", idempotency_key="render:2", input_digest="d2",
    ))
    repo.job_records.claim_job_run(WORKSPACE, "job-failed")
    repo.job_records.finish_job_run(
        WORKSPACE, "job-failed", status="failed",
        failure_reason="输出磁盘写入失败", impact="本次没有成片", repair_action="检查磁盘空间后重新生成",
    )

    first = client.get("/api/creation-tasks/task-job-2/job-runs").json()
    assert first["current"]["status"] == "failed"
    assert first["current"]["failure_reason"] == "输出磁盘写入失败"
    assert first["current"]["impact"] == "本次没有成片"
    assert first["current"]["repair_action"] == "检查磁盘空间后重新生成"
    assert first["current"]["finished_at"] is not None
    # 终态已耗时用结束时间减开始时间。
    assert first["current"]["elapsed_seconds"] is not None and first["current"]["elapsed_seconds"] >= 0
    # 这一次的耗时同样不是可信预测样本，估时仍为未知。
    assert first["current"]["processing_estimate_seconds"] is None
    assert first["current"]["estimate_basis"] is None

    # 重开应用：重新打开同一份库读到的是同一批作业，失败原因和耗时仍在。
    reopened = make_repo(Path(repo.database_path).parent)
    second = client.get("/api/creation-tasks/task-job-2/job-runs")
    assert second.status_code == 200
    again = second.json()["current"]
    assert again["id"] == "job-failed"
    assert again["failure_reason"] == "输出磁盘写入失败"
    assert again["elapsed_seconds"] == first["current"]["elapsed_seconds"]
    assert reopened.job_records.list_job_runs(WORKSPACE, "task-job-2")[0].failure_reason == "输出磁盘写入失败"


def test_job_progress_does_not_cross_workspaces(client):
    repo = client.repo
    seed_task(repo, WORKSPACE, "task-job-3", owner_user_id=client.member_id)
    repo.job_records.create_job_run(JobRun(
        id="job-private", workspace_id=WORKSPACE, task_id="task-job-3",
        kind="creation_task_montage_render", idempotency_key="render:3", input_digest="d3",
    ))

    mine = client.get("/api/creation-tasks/task-job-3/job-runs").json()
    theirs = client.get(
        "/api/creation-tasks/task-job-3/job-runs",
        headers={"x-test-workspace": "workspace-other"},
    )

    assert mine["total_count"] == 1
    assert theirs.status_code == 404


def test_a_task_without_jobs_reports_unknown_rather_than_a_fake_progress(client):
    client.repo  # 任务存在但还没有任何作业
    seed_task(client.repo, WORKSPACE, "task-job-4", owner_user_id=client.member_id)

    response = client.get("/api/creation-tasks/task-job-4/job-runs")

    assert response.status_code == 200
    body = response.json()
    assert body["current"] is None
    assert body["items"] == []
    assert body["total_count"] == 0

def test_an_old_interrupted_job_does_not_hide_the_later_result(client):
    repo = client.repo
    seed_task(repo, WORKSPACE, "task-job-5", owner_user_id=client.member_id)
    # 一次被中断的旧作业，后面重试成功。
    repo.job_records.create_job_run(JobRun(
        id="job-old", workspace_id=WORKSPACE, task_id="task-job-5",
        kind="creation_task_montage_render", idempotency_key="render:old", input_digest="d-old",
    ))
    repo.job_records.claim_job_run(WORKSPACE, "job-old")
    repo.job_records.finish_job_run(WORKSPACE, "job-old", status="interrupted",
                        failure_reason="应用退出时中断", impact="本次没有成片", repair_action="重新生成")
    repo.job_records.create_job_run(JobRun(
        id="job-new", workspace_id=WORKSPACE, task_id="task-job-5",
        kind="creation_task_montage_render", idempotency_key="render:new", input_digest="d-new",
    ))
    repo.job_records.claim_job_run(WORKSPACE, "job-new")
    repo.job_records.finish_job_run(WORKSPACE, "job-new", status="succeeded")

    body = client.get("/api/creation-tasks/task-job-5/job-runs").json()

    # 旧中断不算活跃：当前读数是后来的成功结果，不是那条中断记录。
    assert body["total_count"] == 2
    assert body["current"]["id"] == "job-new"
    assert body["current"]["status"] == "succeeded"
