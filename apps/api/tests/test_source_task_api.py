"""Source creation uses the actual HTTP boundary and isolated persistent owner."""
from dataclasses import asdict, replace
import hashlib
import json
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
import app.main as main
from app.conversation_repository import ConversationRepository
from app.materials.contracts import MaterialSegment
from app.media_observations import MaterialSpeechAnalysis, SegmentUnderstanding, SubtitleSegment
from test_source_task_use_case import source_case as source_case  # noqa: F401


def test_source_task_http_replay_roundtrip_and_boundary_validation(source_case, monkeypatch):
    s = source_case
    monkeypatch.setattr(main, "production_repo", s.repo)
    monkeypatch.setattr(main, "auth_context", SimpleNamespace(enabled=False))
    monkeypatch.setattr(main, "_require_permit_actor", lambda request, workspace: s.actor)
    monkeypatch.setattr(main, "_verify_creation_identity", s.verify)
    client = TestClient(main.app)
    payload = asdict(s.command)
    del payload["delivery_intent"]
    payload["expected_asset_updated_at"] = s.command.expected_asset_updated_at.isoformat()
    unbound = client.post("/api/source-tasks", json={**payload, "delivery_intent": "render_adopted"})
    assert unbound.status_code == 409 and "本轮已消费" in unbound.text
    response = client.post("/api/source-tasks", json=payload)
    assert response.status_code == 201, response.text
    receipt = response.json()
    assert "delivery_intent" not in receipt
    task = s.repo.task_records.get_creation_task("local", receipt["task_id"])
    event, = s.repo.execution_records.list_task_events("local", task.id)
    original_inputs = {**payload, "source_start_seconds": float(payload["source_start_seconds"]),
        "source_end_seconds": float(payload["source_end_seconds"])}
    original_digest = hashlib.sha256(json.dumps({"inputs": original_inputs, "source": {
        "kind": "manual_action", "member_id": s.actor.member_id}},
        sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    assert event.payload["input_digest"] == original_digest
    plan = s.repo.plan_records.get_creation_plan("local", task.plan_id)
    assert plan.source_media == receipt["source_media"]
    assert plan.duration_target_seconds == 9.25 and task.confirmed_script_id is None
    assert main._creation_task_response_adapter().creation_plan_preview_response(plan).source_media == plan.source_media
    assert client.get("/api/source-tasks/" + payload["request_id"]).json() == receipt
    s.path.unlink()
    assert client.post("/api/source-tasks", json=payload).json() == receipt
    assert client.post("/api/source-tasks", json={**payload, "preserve_audio": False}).status_code == 409
    assert client.get("/api/source-tasks/" + str(uuid4())).status_code == 404
    assert client.post("/api/source-tasks", json={**payload, "preserve_audio": "false"}).status_code == 422
    assert client.post("/api/source-tasks", json={**payload, "source_path": "/arbitrary/local/file"}).status_code == 422


def test_source_task_http_identity_unavailable_does_not_create(source_case, monkeypatch):
    s = source_case
    monkeypatch.setattr(main, "production_repo", s.repo)
    monkeypatch.setattr(main, "_require_permit_actor", lambda request, workspace: s.actor)
    monkeypatch.setattr(main, "_verify_creation_identity", lambda actor: "unknown")
    payload = asdict(s.command)
    payload["expected_asset_updated_at"] = s.command.expected_asset_updated_at.isoformat()
    response = TestClient(main.app).post("/api/source-tasks", json=payload)
    assert response.status_code == 503, response.text
    assert s.use_case.read(s.command.request_id, s.actor) is None
    assert not s.repo.task_records.list_creation_tasks("local")


@pytest.mark.parametrize(("blocker", "intent"), [
    (None, "render_adopted"), (None, "pending_edits"), (None, "save_only"),
    ("visual_sample", "render_adopted"), ("visual_fact", "render_adopted"), ("speech_observation", "render_adopted"),
    ("out_of_bounds", "render_adopted"), ("fixed_source", "render_adopted"),
])
def test_overlong_evidence_source_adjusts_only_the_authorized_tail(source_case, monkeypatch, blocker, intent):
    case = source_case
    segment = MaterialSegment("wide", case.asset.id, 12.2, 16.3 if blocker == "out_of_bounds" else 16.433,
        description="场地全景", version=4,
        understanding=SegmentUnderstanding("ready",
            sample_times=[12.835, 14.316, 15.798] + ([16.3] if blocker == "visual_sample" else []),
            facts=[{"sample_times": [16.3]}] if blocker == "visual_fact" else []))
    speech = MaterialSpeechAnalysis("ready", audio_present=True,
        observations=[SubtitleSegment(16167, 16300, "必须保留的语音证据")] if blocker == "speech_observation" else [])
    asset = case.repo._save_asset(replace(case.asset, duration_seconds=17, speech_analysis=speech, segments=[
        MaterialSegment("spoken", case.asset.id, 0, 12, description="完整讲解", version=2), segment]))
    conversations = ConversationRepository(case.repo.database_path)
    monkeypatch.setattr(main, "production_repo", case.repo)
    monkeypatch.setattr(main, "conversation_repo", conversations)
    monkeypatch.setattr(main, "_require_permit_actor", lambda request, workspace: case.actor)
    monkeypatch.setattr(main, "_verify_creation_identity", case.verify)
    member = case.actor.member_id
    chat = conversations.create("local", member, "home", "home")
    message = "选有依据的讲解和场地画面，按原顺序剪成 10–16 秒的短片。" + {
        "render_adopted": "直接出可播放成片。",
        "pending_edits": "补一条标题字幕，做好后再出片。",
        "save_only": "只保存草稿，暂不出片。",
    }[intent]
    draft = conversations.save_draft(chat["id"], "local", member, message, 0)
    context = {"kind": "home", "target_snapshot": {}}
    if blocker == "fixed_source":
        context["target_snapshot"]["material_selection"] = {"asset_id": asset.id}
    turn, _ = conversations.create_turn_idempotent(chat["id"], "local", member, message, str(uuid4()),
        draft["draft_version"], request_context=context)
    cut_source = {"asset_id": asset.id, "expected_asset_updated_at": asset.updated_at.isoformat()}
    cuts = [
        {**cut_source, "segment_id": "spoken", "segment_version": 2, "start_ms": 0, "end_ms": 12000,
            "preserve_audio": True, "reason": "保留完整讲解"},
        {**cut_source, "segment_id": "wide", "segment_version": 4, "start_ms": 12200, "end_ms": 16433,
            "preserve_audio": False, "reason": "交代场地"},
    ]
    request_id = str(uuid4())
    payload = {"request_id": request_id, "name": "场地短片", "aspect_ratio": "16:9",
        "cuts": cuts, "duration_range_seconds": [10, 16], "delivery_intent": intent}
    client = TestClient(main.app)
    endpoint = f"/api/source-tasks?assistant_turn_id={turn['id']}"
    readback = f"/api/source-tasks/{request_id}"
    response = client.post(endpoint, json=payload)
    assert response.status_code == 422 and "16.233" in response.text
    assert client.get(readback + "/input").json() is None
    assert client.get(readback).status_code == 404
    proposal = {**payload, "cuts": [cuts[0], {**cuts[1], "minimum_end_ms": 15832}]}
    assert client.post("/api/source-tasks", json=proposal).status_code == 409
    assert client.post(endpoint, json={**proposal, "delivery_intent": "publish"}).status_code == 422
    assert client.get(readback + "/input").json() is None
    response = client.post(endpoint, json=proposal)
    if blocker:
        assert response.status_code == 409, response.text
        reason = {"fixed_source": "不能覆盖用户已固定", "out_of_bounds": "超出固定证据片段"}
        assert reason.get(blocker, "移除原建议内") in response.text
        assert not case.repo.task_records.list_creation_tasks("local")
        assert client.get(readback).status_code == 404
        return

    assert response.status_code == 201, response.text
    receipt = response.json()
    assert receipt["delivery_intent"] == intent
    expected_adjustment = {"proposed_ms": 16233, "adopted_ms": 16000, "shortened_ms": 233,
        "adjusted_cuts": [{"source_adoption_id": "adoption-2", "source_start_ms": 12200,
            "proposed_end_ms": 16433, "minimum_end_ms": 15832, "adopted_end_ms": 16200}]}
    assert receipt["source_media"]["duration_adjustment"] == expected_adjustment
    frozen = client.get(readback + "/input").json()
    assert frozen["payload"]["delivery_intent"] == receipt["delivery_intent"]
    assert frozen["source"]["message_digest"] == hashlib.sha256(message.encode()).hexdigest()
    assert frozen["payload"]["cuts"] == [
        {**cut, "expected_asset_updated_at": asset.updated_at.isoformat().replace("+00:00", "Z")}
        for cut in proposal["cuts"]]
    assert client.get(readback).json() == receipt
    task = case.repo.task_records.get_creation_task("local", receipt["task_id"])
    plan = case.repo.plan_records.get_creation_plan("local", task.plan_id)
    assert plan.duration_target_seconds == 16 and plan.source_media == receipt["source_media"]
    version = case.repo.timeline_records.get_timeline_version("local", task.current_timeline_version_id)
    montage = version.snapshot["montage"]
    assert montage["duration_seconds"] == 16
    assert [(c["segment_id"], c["source_start_seconds"], c["source_end_seconds"])
        for c in montage["clips"]] == [("spoken", 0, 12), ("wide", 12.2, 16.2)]
    preserved, = montage["audio_timeline"]["tracks"][0]["clips"]
    assert (preserved["source_start_ms"], preserved["source_end_ms"], preserved["timeline_start_ms"]) == (0, 12000, 0)
    event, = case.repo.execution_records.list_task_events("local", task.id)
    assert event.payload["inputs"]["cuts"] == proposal["cuts"]
    assert event.payload["inputs"]["delivery_intent"] == receipt["delivery_intent"]
    assert event.payload["source"] == frozen["source"]
    assert receipt["timeline_version_id"] == version.id
    assert event.payload["receipt"] == receipt
    case.path.unlink()
    assert client.post(endpoint, json=proposal).json() == receipt
    changed_intent = "render_adopted" if intent == "save_only" else "save_only"
    assert client.post(endpoint, json={**proposal, "delivery_intent": changed_intent}).status_code == 409
    assert client.post(endpoint, json={**proposal, "cuts": [cuts[0],
        {**cuts[1], "minimum_end_ms": 15800}]}).status_code == 409
    assert len(case.repo.task_records.list_creation_tasks("local")) == 1
