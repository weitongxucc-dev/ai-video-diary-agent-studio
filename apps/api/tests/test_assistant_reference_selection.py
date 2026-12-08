from types import SimpleNamespace
import pytest

from app.assistant.references import AssistantReferenceConflict, normalize_selection, validate_timeline_reference
from app.conversation_repository import ConversationRepository, ConversationReferenceVersionConflict


def test_selection_keeps_one_cas_store_and_survives_restart(tmp_path):
    path = tmp_path / "conversations.sqlite"
    repo = ConversationRepository(path)
    conversation = repo.create("w", "m", "home", "home")
    item = {"kind": "shot", "task_id": "t", "object_id": "c", "version": "v", "label": "镜头1"}
    selection = normalize_selection({"kind": "selection", "items": [item, item]})
    saved = repo.save_reference(conversation["id"], "w", "m", selection, 0)
    assert saved["selected_reference"]["items"] == [item]
    assert ConversationRepository(path).get(conversation["id"], "w", "m")["selected_reference"] == selection
    with pytest.raises(ConversationReferenceVersionConflict):
        repo.save_reference(conversation["id"], "w", "m", None, 0)
    assert repo.get(conversation["id"], "w", "other") is None
    with pytest.raises(AssistantReferenceConflict):
        normalize_selection({"kind": "selection", "items": [item, {**item, "version": "new"}]})


def test_same_source_supports_distinct_ranges_without_rebinding_a_range():
    material = {"kind": "material", "label": "原片", "selection": {
        "scope": "asset", "asset_id": "source", "expected_updated_at": "first",
    }}
    first = {**material, "source_window": {"start_ms": 1500, "end_ms": 2600, "preserve_audio": True}}
    second = {**material, "source_window": {"start_ms": 250, "end_ms": 1000, "preserve_audio": True}}
    assert normalize_selection({"kind": "selection", "items": [first, second, first]})["items"] == [first, second]
    stale = {**second, "selection": {**material["selection"], "expected_updated_at": "next"}}
    with pytest.raises(AssistantReferenceConflict):
        normalize_selection({"kind": "selection", "items": [first, second, stale]})


def test_timeline_reference_uses_actual_object_bounds_and_never_rebinds():
    task = SimpleNamespace(id="t", workspace_id="w", current_timeline_version_id="v")
    timeline = SimpleNamespace(id="v", workspace_id="w", task_id="t", snapshot={"montage": {
        "clips": [{"id": "c", "timeline_start_seconds": 2, "timeline_end_seconds": 5}],
    }})
    item = {"kind": "shot", "task_id": "t", "object_id": "c", "version": "v", "label": "镜头1", "start_ms": 2000, "end_ms": 5000}
    assert validate_timeline_reference(item, task=task, timeline=timeline) == item
    for change in ({"version": "old"}, {"task_id": "other"}, {"object_id": "missing"}, {"start_ms": 0}, {"end_ms": 5001}):
        with pytest.raises(AssistantReferenceConflict):
            validate_timeline_reference({**item, **change}, task=task, timeline=timeline)


def test_catalog_sticker_is_frozen_on_the_original_task_request_without_adoption(tmp_path, monkeypatch):
    from dataclasses import asdict, replace
    from datetime import datetime, timezone
    import json
    from uuid import uuid4

    import app.main as main
    from app import editing_resource_catalog as catalog_module
    from app.creation.script_contracts import CreationTaskScript, CreationTaskScriptSection
    from fastapi.testclient import TestClient
    from script_seed_fixtures import script_seed_payload
    from test_metadata_edit_use_case import metadata_state

    workspace_id = "local"
    state = metadata_state(tmp_path, workspace_id=workspace_id)
    state.task = replace(state.task, confirmed_script_id="fixed-script")
    stamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
    script = CreationTaskScript("fixed-script", workspace_id, state.task.id, "fixture-run", "fixture-topic",
        "固定文案", "zh-CN", [CreationTaskScriptSection("section", "段落", "原字幕", "素材画面", [])],
        selection_status="confirmed", created_at=stamp, updated_at=stamp, confirmed_at=stamp)
    with state.repo._connect() as conn:
        conn.execute("UPDATE creation_tasks SET payload=? WHERE id=?", (json.dumps(asdict(state.task), default=str), state.task.id))
        conn.execute("INSERT INTO creation_task_scripts (id, workspace_id, task_id, run_id, payload, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                     (script.id, workspace_id, state.task.id, script.run_id, script_seed_payload(state.repo, conn, script), stamp.isoformat()))
    state.client = TestClient(main.app, headers={"X-Local-Member-Token": state.token})
    conversations = ConversationRepository(state.repo.database_path)
    monkeypatch.setattr(main, "production_repo", state.repo)
    monkeypatch.setattr(main, "local_members_service", state.members)
    monkeypatch.setattr(main, "current_workspace_id", lambda _: workspace_id)
    monkeypatch.setattr(main, "conversation_repo", conversations)
    monkeypatch.setattr(main, "_wake_assistant_continuations", lambda: None)
    monkeypatch.setattr(main, "_workspace_settings_for", lambda _: SimpleNamespace(
        effective_llm_provider="fixture", effective_llm_model="fixture", effective_llm_api_key=""))
    monkeypatch.setattr(main, "run_task_turn", lambda *_args, **_kwargs: ("可以查看此版本的出处。", None))
    plan = state.repo.plan_records.get_creation_plan(workspace_id, state.task.plan_id)
    other_plan = replace(plan, id="other-plan")
    other_task = replace(state.task, id="other-task", plan_id=other_plan.id, current_timeline_version_id=None)
    state.repo.plan_confirmation.confirm_creation_plan(other_plan, other_task, verified_owner_user_id=state.member.member_id)

    def conversation(task_id):
        current = state.client.post("/api/assistant/conversations/current", json={"scope_kind": "task", "scope_id": task_id})
        assert current.status_code == 200, current.text
        return f"/api/assistant/conversations/{current.json()['id']}", current.json()

    original_url, current = conversation(state.task.id)
    other_url, _ = conversation(other_task.id)
    ref_url = original_url + "/reference"
    resource_id = "fluent:sticker-party-popper"
    reference = {"kind": "catalog_resource", "resource_id": resource_id, "version": 1, "label": "用户标签"}
    for invalid in ({**reference, "version": 9}, {**reference, "resource_id": "builtin:stickers"}):
        response = state.client.patch(ref_url, json={"selected_reference": invalid, "expected_reference_version": 0})
        assert response.status_code == 409, response.text
    saved = state.client.patch(ref_url, json={"selected_reference": reference, "expected_reference_version": 0})
    assert saved.status_code == 200, saved.text
    fixed = saved.json()["selected_reference"]
    assert fixed["label"] == "庆祝礼炮 · Fluent" and fixed["version"] == 1
    assert fixed["provenance"][0]["repository"] == "https://github.com/microsoft/fluentui-emoji"
    assert fixed["provenance"][0]["path"] == "assets/Party popper/Flat/party_popper_flat.svg"
    assert state.client.get(other_url + "/reference").json()["selected_reference"] is None

    original_montage = state.repo.get_creation_task_montage_plan(workspace_id, state.task.id)
    original_jobs = state.repo.job_records.list_job_runs(workspace_id, state.task.id)
    message = "请只告诉我这个贴纸的来源。"
    draft = state.client.patch(original_url, json={"draft_text": message, "expected_draft_version": 0})
    assert draft.status_code == 200, draft.text
    request_id = str(uuid4())
    turn_path = f"/api/creation-tasks/{state.task.id}/assistant/turn"
    request = {
        "conversation_id": current["id"], "client_request_id": request_id,
        "expected_draft_version": draft.json()["draft_version"], "expected_reference_version": 1,
        "expected_timeline_version_id": state.base.id, "expected_timeline_sequence": state.base.sequence,
        "message": message, "context_stage": "montage", "selected_object_refs": [],
    }
    catalog = catalog_module.editing_resource_catalog()
    without_fixed = catalog.model_copy(update={"resources": [item for item in catalog.resources if item.id != resource_id]})
    with monkeypatch.context() as unavailable:
        unavailable.setattr(catalog_module, "editing_resource_catalog", lambda: without_fixed)
        readback = state.client.get(ref_url).json()
        assert readback["status"] == "unavailable" and readback["selected_reference"] == fixed
        rejected = state.client.post(turn_path, json=request)
        assert rejected.status_code == 409, rejected.text
        assert state.client.get(original_url).json()["draft_text"] == message
    result = state.client.post(turn_path, json=request)
    assert result.status_code == 200, result.text
    receipt = state.client.get(f"{original_url}/requests/{request_id}").json()["request_context"]
    assert receipt["target_snapshot"]["selected_references"] == [fixed]
    assert receipt["selected_object_refs"] == []
    cleared = state.client.patch(ref_url, json={"selected_reference": None, "expected_reference_version": 1})
    assert cleared.status_code == 200 and cleared.json()["selected_reference"] is None
    history = state.client.get(original_url)
    assert history.json()["turns"][0]["catalog_references"] == [fixed]
    assert state.client.get(other_url).json()["turns"] == []
    assert state.repo.task_records.get_creation_task(workspace_id, state.task.id).current_timeline_version_id == state.base.id
    assert state.repo.get_creation_task_montage_plan(workspace_id, state.task.id) == original_montage
    assert state.repo.job_records.list_job_runs(workspace_id, state.task.id) == original_jobs


def test_legacy_narration_reference_uses_the_workbench_audio_graph(tmp_path, monkeypatch):
    from dataclasses import replace
    from fastapi.testclient import TestClient
    import app.main as main
    from test_metadata_edit_use_case import metadata_state

    state = metadata_state(tmp_path, workspace_id="local")
    conversations = ConversationRepository(state.repo.database_path)
    monkeypatch.setattr(main, "production_repo", state.repo)
    monkeypatch.setattr(main, "conversation_repo", conversations)
    monkeypatch.setattr(main, "local_members_service", state.members)
    monkeypatch.setattr(main, "current_workspace_id", lambda _: "local")

    client = TestClient(main.app, headers={"X-Local-Member-Token": state.token})
    path = f"/api/creation-tasks/{state.task.id}"
    workspace = client.get(path)
    assert workspace.status_code == 200, workspace.text
    track = next(track for track in workspace.json()["montage"]["audio_timeline"]["tracks"]
                 if track["role"] == "narration")
    clip = track["clips"][0]
    assert state.base.snapshot["montage"]["audio_timeline"] is None
    assert clip["gain_db"] == 0

    chat = client.post("/api/assistant/conversations/current", json={
        "scope_kind": "task", "scope_id": state.task.id,
    })
    assert chat.status_code == 200, chat.text
    chat_id = chat.json()["id"]
    ref_path = f"/api/assistant/conversations/{chat_id}/reference"
    selection = {"kind": "audio", "object_id": clip["id"], "task_id": state.task.id,
                 "version": state.base.id, "label": clip["name"], "start_ms": 0, "end_ms": 4000}
    for change in ({"object_id": "missing"}, {"object_id": "audio-original"}, {"end_ms": 4001}):
        rejected = client.patch(ref_path, json={"expected_reference_version": 0,
                                               "selected_reference": {**selection, **change}})
        assert rejected.status_code == 409, rejected.text

    saved = client.patch(ref_path, json={"expected_reference_version": 0,
                                         "selected_reference": {"kind": "selection", "items": [selection]}})
    assert saved.status_code == 200, saved.text
    assert saved.json()["selected_reference"]["items"] == [selection]

    _other, token = state.members.join(state.members.create_invite_code(), "其他成员")
    outsider = TestClient(main.app, headers={"X-Local-Member-Token": token})
    outsider_chat = outsider.post("/api/assistant/conversations/current", json={
        "scope_kind": "home", "scope_id": "home",
    })
    assert outsider_chat.status_code == 200, outsider_chat.text
    private = outsider.patch(f"/api/assistant/conversations/{outsider_chat.json()['id']}/reference",
                             json={"expected_reference_version": 0, "selected_reference": selection})
    assert private.status_code == 404, private.text

    next_version = replace(state.base, id="base-next", parent_version_id=state.base.id, sequence=2)
    state.repo.timeline_records.create_timeline_version(next_version)
    stale = client.patch(ref_path, json={"expected_reference_version": 1, "selected_reference": selection})
    assert stale.status_code == 409, stale.text
    current = client.get(ref_path)
    assert current.json()["reference_version"] == 1
    assert current.json()["selected_reference"]["items"] == [selection]
    assert state.repo.timeline_records.get_timeline_version("local", state.base.id).snapshot == state.base.snapshot
