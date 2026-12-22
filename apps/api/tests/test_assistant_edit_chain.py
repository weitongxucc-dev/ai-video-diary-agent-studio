"""Assistant edits through real isolated repositories; no model or production data."""
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

import app.main as main
from app.montage import creation_task_montage_plan_to_payload
from assistant_turn_control_fixtures import isolate_assistant_turn_control
from test_material_edit_qualification import material_edit_state as material_edit_state  # noqa: F401
from test_montage_pipeline import person_render_edit_state as person_render_edit_state  # noqa: F401
from test_linked_timeline_reorder import _build_linked_state, _cues, _plan


@pytest.fixture
def storyboard(person_render_edit_state):
    state = person_render_edit_state
    source = state.montage.clips[1]
    state.montage = replace(state.montage, status="ready", output_path=None, subtitle_path=None,
        clips=[replace(source, id=f"clip-{index + 1}", timeline_start_seconds=start,
            timeline_end_seconds=end, source_start_seconds=4, source_end_seconds=4 + end - start)
            for index, (start, end) in enumerate(((0, 2), (2, 5), (5, 8)))])
    state.production.montage_plan_adoption.save_creation_task_montage_plan(state.workspace_id, state.task.id, state.montage.id,
        creation_task_montage_plan_to_payload(state.montage))
    original = state.production.timeline_records.get_timeline_version(
        state.workspace_id, state.task.current_timeline_version_id)
    state.production.timeline_records.create_timeline_version(replace(original,
        id="storyboard-base", parent_version_id=original.id, sequence=original.sequence + 1,
        snapshot={**original.snapshot, "montage": creation_task_montage_plan_to_payload(state.montage)}))
    state.task = state.production.task_records.get_creation_task(state.workspace_id, state.task.id)
    state.base_url = f"/api/creation-tasks/{state.task.id}"
    return state


def preview(state, command, **kwargs):
    return state.client.post(state.base_url + "/edits/preview", json={
        "raw_command": command, "context_stage": "montage", "selected_object_refs": [], **kwargs})


def current(state):
    return state.client.get(state.base_url).json()


@pytest.mark.parametrize("command,order", [
    ("1↔2", ["clip-2", "clip-1", "clip-3"]),
    ("把第1个镜头和第3个镜头交换", ["clip-3", "clip-2", "clip-1"]),
    ("交换第一和第三个镜头，保持总时长不变", ["clip-3", "clip-2", "clip-1"]),
    ("把第1个镜头移到第3个位置", ["clip-2", "clip-3", "clip-1"]),
    ("镜头1和镜头2位置互换", ["clip-2", "clip-1", "clip-3"]),
    ("镜头1和镜头2位置互换，只生成修改提案", ["clip-2", "clip-1", "clip-3"]),
    ("那你把镜头1和镜头2的位置互换一下", ["clip-2", "clip-1", "clip-3"]),
    ("请把镜头1和镜头3的位置互换一下吧", ["clip-3", "clip-2", "clip-1"]),
])
def test_indexed_reorder_is_one_version_and_one_undo_without_render(storyboard, command, order):
    state = storyboard
    before = current(state)
    response = preview(state, command)
    assert response.status_code == 200, response.text
    proposal = response.json()["proposal"]
    assert proposal["operation"]["operation_type"] == "ReorderTimelineItems"
    assert proposal["operation"]["payload"]["new_order"] == order
    assert _plan(current(state)) == _plan(before)
    confirmed = state.client.post(state.base_url + f"/edits/{proposal['id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    after = current(state)
    assert [clip["id"] for clip in _plan(after)["clips"]] == order
    assert _plan(after)["duration_seconds"] == _plan(before)["duration_seconds"]
    assert _plan(after)["audio_timeline"] == _plan(before)["audio_timeline"]
    assert after["task"]["timeline_sequence"] == before["task"]["timeline_sequence"] + 1
    assert state.provider.output_cache_keys == []
    assert state.client.post(state.base_url + f"/edits/{proposal['id']}/confirm").status_code == 409
    assert state.client.post(state.base_url + "/timeline/undo", json={'request_id': 'test_indexed_reorder_is_one_version_and_one_undo_without_render:undo:67'}).status_code == 200
    assert _plan(current(state))["clips"] == _plan(before)["clips"]


def test_swap_rechecks_version_and_locks_without_partial_changes(storyboard):
    state = storyboard
    response = preview(state, "1↔3")
    assert response.status_code == 200, response.text
    other = state.client.post(state.base_url + "/edits/exact", json={
        "operation_type": "SetClipLock", "clip_id": "clip-2", "locked": True})
    assert other.status_code == 200, other.text
    before = current(state)
    rejected = state.client.post(state.base_url + f"/edits/{response.json()['proposal']['id']}/confirm")
    assert rejected.status_code == 409, rejected.text
    assert preview(state, "1↔3").status_code == 409
    assert _plan(current(state)) == _plan(before)


def test_person_swap_reports_and_applies_existing_narration_subtitle_linkage(person_render_edit_state):
    state = _build_linked_state(person_render_edit_state)
    state.base_url = f"/api/creation-tasks/{state.task.id}"
    before = current(state)
    response = preview(state, "1↔2")
    assert response.status_code == 200, response.text
    proposal = response.json()["proposal"]
    assert "配音和字幕按来源一并移动" in proposal["summary"]
    assert state.client.post(state.base_url + f"/edits/{proposal['id']}/confirm").status_code == 200
    after = current(state)
    assert _cues(after, "zh-CN")[0]["text"] == "第二句。"
    assert _plan(after)["audio_timeline"] != _plan(before)["audio_timeline"]
    assert state.client.post(state.base_url + "/timeline/undo", json={'request_id': 'test_person_swap_reports_and_applies_existing_narration_subtitle_linkage:undo:96'}).status_code == 200
    assert _cues(current(state), "zh-CN") == _cues(before, "zh-CN")
    assert _plan(current(state))["audio_timeline"] == _plan(before)["audio_timeline"]


@pytest.mark.parametrize("phase", ["preview", "confirm"])
def test_unequal_material_swap_cannot_move_incidental_presenter_without_explicit_linkage(person_render_edit_state, phase):
    state = person_render_edit_state
    material = state.montage.clips[1]
    person = state.montage.clips[0]
    middle = replace(person if phase == "preview" else material, id="clip-middle", source_start_seconds=0, source_end_seconds=3,
        timeline_start_seconds=2, timeline_end_seconds=5, person_render_id=person.person_render_id if phase == "preview" else None)
    plan = replace(state.montage, status="ready", output_path=None, subtitle_path=None, duration_seconds=9,
        clips=[replace(material, id="clip-first", source_start_seconds=4, source_end_seconds=6,
                    timeline_start_seconds=0, timeline_end_seconds=2),
               middle,
               replace(material, id="clip-last", source_start_seconds=4, source_end_seconds=8,
                    timeline_start_seconds=5, timeline_end_seconds=9)])
    state.production.montage_plan_adoption.save_creation_task_montage_plan(state.workspace_id, state.task.id, plan.id,
        creation_task_montage_plan_to_payload(plan))
    main._ensure_montage_base_version(state.workspace_id, state.task, plan)
    state.base_url = f"/api/creation-tasks/{state.task.id}"
    if phase == "confirm":
        response = preview(state, "1↔3")
        assert response.status_code == 200, response.text
        proposal_id = response.json()["proposal"]["id"]
        # Recheck fresh person facts as well as version/order: attachment facts
        # can change while the proposal still carries the same timeline pointer.
        middle.person_render_id = person.person_render_id
        middle.asset_id, middle.segment_id, middle.source_path = person.asset_id, person.segment_id, person.source_path
        state.production.montage_plan_adoption.save_creation_task_montage_plan(state.workspace_id, state.task.id, plan.id,
            creation_task_montage_plan_to_payload(plan))
    before = state.production.get_creation_task_montage_plan(state.workspace_id, state.task.id)
    versions = state.production.timeline_records.list_timeline_versions(state.workspace_id, state.task.id)
    response = (preview(state, "1↔3") if phase == "preview"
                else state.client.post(state.base_url + f"/edits/{proposal_id}/confirm"))
    assert response.status_code == 409, response.text
    assert "这次换位会移动人物口型镜头" in response.json()["detail"]
    assert "明确联动范围" in response.json()["detail"]
    assert state.production.get_creation_task_montage_plan(state.workspace_id, state.task.id) == before
    assert state.production.timeline_records.list_timeline_versions(state.workspace_id, state.task.id) == versions
    if phase == "preview":
        assert state.production.edit_records.list_edit_proposals(state.workspace_id, state.task.id) == []
    else:
        assert state.production.edit_records.get_edit_proposal(state.workspace_id, proposal_id).status == "proposed"


@pytest.mark.parametrize("command", ["把第0个镜头和第2个镜头交换", "1↔4", "1↔2，然后删除配音", "那你把镜头1和镜头2的位置互换一下，然后删除配音"])
def test_invalid_or_extra_reorder_does_not_create_partial_proposal(storyboard, command):
    state = storyboard
    before = current(state)
    assert preview(state, command).status_code == 422
    assert state.production.edit_records.list_edit_proposals(state.workspace_id, state.task.id) == []
    assert _plan(current(state)) == _plan(before)


@pytest.mark.parametrize("command", ["把这个镜头换成另一个镜头", "给当前选中的镜头换一段其他素材", "替换当前镜头", "把这个镜头换成另一个镜头，保留当前配音", "换一个更好的镜头吧", "你现在就任意帮我换一条"])
def test_generic_replacement_selects_real_candidate_in_unrendered_draft(material_edit_state, monkeypatch, command):
    state = material_edit_state
    monkeypatch.setattr(state.production.material_search, "search_material_segments", lambda *_a, **_kw: pytest.fail("typed candidate must not re-search the raw sentence"))
    montage = replace(state.montage, status="ready", output_path=None, subtitle_path=None)
    state.production.montage_plan_adoption.save_creation_task_montage_plan(state.workspace_id, state.task.id, montage.id,
        creation_task_montage_plan_to_payload(montage))
    before = current(state)
    response = preview(state, command, selected_object_refs=[f"clip:{state.clip.id}"],
        replacement_asset_id=state.asset.id, replacement_segment_id=state.asset.segments[0].id)
    assert response.status_code == 200, response.text
    proposal = response.json()["proposal"]
    assert proposal["operation"]["payload"]["asset_id"] == state.asset.id
    assert _plan(current(state))["clips"] == _plan(before)["clips"]
    confirmed = state.client.post(state.base_url + f"/edits/{proposal['id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    after = current(state)
    assert next(clip for clip in _plan(after)["clips"] if clip["id"] == state.clip.id)["asset_id"] == state.asset.id
    assert _plan(after)["duration_seconds"] == _plan(before)["duration_seconds"]
    persisted = state.production.get_creation_task_montage_plan(state.workspace_id, state.task.id)
    assert persisted["narration_audio_path"] == montage.narration_audio_path
    assert state.client.post(state.base_url + "/timeline/undo", json={'request_id': 'test_generic_replacement_selects_real_candidate_in_unrendered_draft:undo:172'}).status_code == 200
    assert _plan(current(state))["clips"] == _plan(before)["clips"]


@pytest.mark.parametrize("change", ["private", "changed_file", "not_for_automation"])
def test_replacement_candidate_requalified_at_confirmation(material_edit_state, change):
    state = material_edit_state
    response = preview(state, "把这个镜头换成另一个镜头", selected_object_refs=[f"clip:{state.clip.id}"],
        replacement_asset_id=state.asset.id, replacement_segment_id=state.asset.segments[0].id)
    assert response.status_code == 200, response.text
    before = current(state)
    if change == "private":
        member, _ = state.members.join(state.members.create_invite_code(), "另一成员")
        state.asset.owner_user_id = member.member_id
        state.production._save_asset(state.asset)
        state.production.set_asset_visibility(state.workspace_id, state.asset.id, "private")
    elif change == "changed_file":
        with Path(state.asset.path).open("ab") as stream:
            stream.write(b"changed-fixture")
    else:
        state.asset.use_state = "not_for_automation"
        state.production._save_asset(state.asset)
    rejected = state.client.post(state.base_url + f"/edits/{response.json()['proposal']['id']}/confirm")
    assert rejected.status_code == (403 if change == "private" else 409), rejected.text
    assert _plan(current(state))["clips"] == _plan(before)["clips"]


def test_task_clip_snapshot_binds_both_revisions_and_never_falls_back_from_person(material_edit_state, monkeypatch):
    state = material_edit_state
    monkeypatch.setattr(main, "settings", replace(main.settings, video_inbox_path=str(Path(state.asset.path).parent)))
    selection = main._assistant_task_clip_material_selection(state.request, state.task, [f"clip:{state.clip.id}"])
    asset = main._material_library_http_adapter().get_production_material(state.clip.asset_id, state.request)
    segment = next(item for item in asset.segments if item.id == state.clip.segment_id)
    assert selection == {"scope": "segment", "asset_id": asset.id, "segment_id": segment.id,
        "expected_updated_at": asset.updated_at.isoformat(), "expected_segment_updated_at": segment.updated_at.isoformat(),
        "start_seconds": segment.start_seconds, "end_seconds": segment.end_seconds}
    assert main._assistant_task_clip_material_selection(state.request, state.task, ["clip:clip-person-target"]) is None
    assert main._assistant_task_clip_material_selection(state.request, state.task, ["clip:missing"]) is None


def test_untyped_replacement_keeps_objective_description_search(material_edit_state, monkeypatch):
    state = material_edit_state
    queries = []
    def no_matching_description(_workspace, **kwargs):
        queries.append(kwargs["query"])
        return []
    monkeypatch.setattr(state.production.material_search, "search_material_segments", no_matching_description)
    before = current(state)
    response = preview(state, "把这个镜头换成完全不存在的景象", selected_object_refs=[f"clip:{state.clip.id}"])
    assert response.status_code == 409, response.text
    assert queries == ["完全不存在的景象"]
    assert state.production.edit_records.list_edit_proposals(state.workspace_id, state.task.id) == []
    assert _plan(current(state)) == _plan(before)


@pytest.mark.parametrize("command", ["将字幕字号改到40", "把这个镜头换成/tmp/forbidden.mp4"])
def test_typed_replacement_cannot_override_other_action_or_path(material_edit_state, command):
    state = material_edit_state
    before = current(state)
    response = preview(state, command, selected_object_refs=[f"clip:{state.clip.id}"],
        replacement_asset_id=state.asset.id, replacement_segment_id=state.asset.segments[0].id)
    assert response.status_code == 409, response.text
    assert state.production.edit_records.list_edit_proposals(state.workspace_id, state.task.id) == []
    assert _plan(current(state)) == _plan(before)


def test_automatic_candidate_qualification_precedes_twenty_four_item_cap(material_edit_state, monkeypatch):
    state = material_edit_state
    asset = state.asset
    blocked = [replace(asset, id=f"blocked-{index}", use_state="not_for_automation",
        segments=[replace(asset.segments[0], asset_id=f"blocked-{index}", id=f"blocked-segment-{index}")])
        for index in range(24)]
    # The final eligible source is deliberately behind 24 equally ranked
    # manual-only sources. Scope/qualification uses actual file metadata.
    legal = replace(asset, id="last-legal", segments=[replace(asset.segments[0], asset_id="last-legal", id="legal-segment")])
    monkeypatch.setattr(state.production, "list_assets", lambda *_a, **_kw: [*blocked, legal])
    route = state.base_url + f"/montage/clips/{state.clip.id}/candidates"
    manual = state.client.get(route)
    automatic = state.client.get(route + "?for_automation=true")
    assert manual.status_code == automatic.status_code == 200
    assert len(manual.json()) == 24
    assert {item["asset_id"] for item in manual.json()} == {item.id for item in blocked}
    assert [item["asset_id"] for item in automatic.json()] == [legal.id]


@pytest.mark.parametrize("usage_role,length,expected", [
    ("b_roll", 4, False), ("b_roll", 8, True), ("a_roll", 8, False),
])
def test_candidate_source_span_and_role_follow_existing_exact_speed_invariant(material_edit_state, monkeypatch, usage_role, length, expected):
    state = material_edit_state
    clip = next(item for item in state.montage.clips if item.id == state.clip.id)
    clip.source_start_seconds, clip.source_end_seconds = 0, 8
    original = state.production.get_asset(state.workspace_id, clip.asset_id)
    original.segments = [replace(item, start_seconds=0, end_seconds=8) if item.id == clip.segment_id else item for item in original.segments]
    state.production._save_asset(original)
    state.production.montage_plan_adoption.save_creation_task_montage_plan(state.workspace_id, state.task.id, state.montage.id,
        creation_task_montage_plan_to_payload(state.montage))
    asset = replace(state.asset, segments=[replace(state.asset.segments[0], usage_role=usage_role, start_seconds=0, end_seconds=length)])
    monkeypatch.setattr(state.production, "list_assets", lambda *_a, **_kw: [asset])
    response = state.client.get(state.base_url + f"/montage/clips/{state.clip.id}/candidates?for_automation=true")
    assert response.status_code == 200, response.text
    assert bool(response.json()) is expected


@pytest.mark.parametrize("submitted_list_saved", [False, True], ids=["no-original-list", "original-list-saved"])
def test_task_turn_captures_and_passes_service_material_snapshot(material_edit_state, monkeypatch, request, submitted_list_saved):
    state = material_edit_state
    isolate_assistant_turn_control(monkeypatch, request)
    monkeypatch.setattr(main, "settings", replace(main.settings, database_path=str(state.production.database_path)))
    monkeypatch.setattr(main, "_workspace_settings_for", lambda _: SimpleNamespace(
        effective_llm_provider="fixture", effective_llm_model="fixture", effective_llm_api_key=None))
    conversations, member = main.conversation_repo, state.member.member_id
    task = state.production.task_records.get_creation_task(state.workspace_id, state.task.id)
    timeline = state.production.timeline_records.get_timeline_version(state.workspace_id, task.current_timeline_version_id)
    asset = state.production.get_asset(state.workspace_id, state.clip.asset_id)
    author, _ = state.members.join(state.members.create_invite_code(), "共享素材所有者")
    state.production.material_assets.save_asset(replace(asset, owner_user_id=author.member_id))
    asset = state.production.set_asset_visibility(state.workspace_id, asset.id, "shared")
    segment = next(item for item in asset.segments if item.id == state.clip.segment_id)
    selection = {"scope": "segment", "asset_id": asset.id, "segment_id": segment.id,
        "expected_updated_at": asset.updated_at.isoformat(), "expected_segment_updated_at": segment.updated_at.isoformat(),
        "start_seconds": segment.start_seconds, "end_seconds": segment.end_seconds}
    conversation = conversations.create(state.workspace_id, member, "task", task.id)
    message = "核对所选镜头的原素材。"
    draft = conversations.save_draft(conversation["id"], state.workspace_id, member, message, 0)
    selected = state.client.patch(f"/api/assistant/conversations/{conversation['id']}/reference", json={
        "expected_reference_version": 0,
        "selected_reference": {"kind": "shot", "object_id": state.clip.id, "label": "当前镜头",
                               "task_id": task.id, "version": timeline.id},
    })
    assert selected.status_code == 200, selected.text
    selected_refs = [f"clip:{state.clip.id}"]
    payload = {
        "conversation_id": conversation["id"], "client_request_id": str(uuid4()), "message": message,
        "expected_draft_version": draft["draft_version"], "expected_reference_version": selected.json()["reference_version"],
        "context_stage": "montage", "selected_object_refs": selected_refs if submitted_list_saved else [],
        "expected_timeline_version_id": timeline.id, "expected_timeline_sequence": timeline.sequence,
    }
    calls = []

    def run(_settings, **kwargs):
        calls.append(kwargs)
        return "已核对原素材。", None

    monkeypatch.setattr(main, "run_task_turn", run)
    endpoint = state.base_url + "/assistant/turn"
    response = state.client.post(endpoint, json=payload)
    assert response.status_code == 200, response.text
    args = (payload["client_request_id"], conversation["id"], state.workspace_id, member)
    context = conversations.request_context(*args)
    assert context["target_snapshot"]["material_selection"] == calls[0]["material_selection"] == selection
    assert calls[0]["selected_refs"] == selected_refs
    assert context.get("submitted_object_refs") == (selected_refs if submitted_list_saved else None)

    updated = state.production.set_asset_visibility(state.workspace_id, asset.id, asset.visibility)
    assert updated.updated_at != asset.updated_at
    monkeypatch.setattr(main, "_assistant_task_clip_material_selection", lambda *_: pytest.fail("replay must not rebind material revisions"))
    replay = state.client.post(endpoint, json=payload)
    assert replay.status_code == 200, replay.text
    assert replay.json() == response.json()
    # A receipt without the raw list has the same stored shape as the old CLI's receipt.
    retry_payload = {**payload, "selected_object_refs": [] if submitted_list_saved else selected_refs}
    altered = state.client.post(endpoint, json=retry_payload)
    assert altered.status_code == 409, altered.text
    locator = f"/api/assistant/conversations/{conversation['id']}/requests/{payload['client_request_id']}"
    if submitted_list_saved:
        assert "此请求身份已用于其他内容或对话范围" in altered.text and locator not in altered.text
    else:
        assert f"GET {locator}" in altered.text
        stream = state.client.post(endpoint, headers={"Accept": "text/event-stream"}, json=retry_payload)
        assert stream.status_code == 200, stream.text
        events = [json.loads(line.removeprefix("data: ")) for line in stream.text.splitlines() if line.startswith("data: ")]
        assert [(event["type"], event["status"]) for event in events] == [("error", 409)]
        assert f"GET {locator}" in events[0]["message"]

        changed_message = state.client.post(endpoint, json={**retry_payload, "message": "核对另一条要求。"})
        assert changed_message.status_code == 409 and locator not in changed_message.text
        original = state.client.get(locator)
        assert original.status_code == 200 and original.json()["turn_id"] == response.json()["turn_id"]
        assert original.json()["request_context"] == context

        state.production.set_asset_visibility(state.workspace_id, asset.id, "private")
        denied = state.client.post(endpoint, json=retry_payload)
        assert denied.status_code == 404 and locator not in denied.text
    assert conversations.request_context(*args) == context
    assert len(conversations.list_turns(conversation["id"])) == 1
    assert len(calls) == 1


def test_current_editor_selection_stays_on_one_task_turn(material_edit_state, monkeypatch, request):
    state = material_edit_state
    isolate_assistant_turn_control(monkeypatch, request)
    monkeypatch.setattr(main, "settings", replace(main.settings, database_path=str(state.production.database_path)))
    monkeypatch.setattr(main, "_workspace_settings_for", lambda _: SimpleNamespace(
        effective_llm_provider="fixture", effective_llm_model="fixture", effective_llm_api_key=None))
    repo, member = main.conversation_repo, state.member.member_id
    task = state.production.task_records.get_creation_task(state.workspace_id, state.task.id)
    timeline = state.production.timeline_records.get_timeline_version(state.workspace_id, task.current_timeline_version_id)
    conversation = repo.create(state.workspace_id, member, "task", task.id)
    message = "核对当前镜头和播放头，只读。"
    draft = repo.save_draft(conversation["id"], state.workspace_id, member, message, 0)
    selected_refs = [f"clip:{state.clip.id}"]
    payload = {
        "conversation_id": conversation["id"], "client_request_id": str(uuid4()), "message": message,
        "expected_draft_version": draft["draft_version"], "expected_reference_version": 0,
        "expected_timeline_version_id": timeline.id, "expected_timeline_sequence": timeline.sequence,
        "context_stage": "montage", "selected_object_refs": selected_refs, "playhead_ms": 1000,
        "use_current_editor_selection": True,
    }
    calls = []

    def run(_settings, **kwargs):
        calls.append(kwargs)
        return "已核对当前镜头和播放头。", None

    monkeypatch.setattr(main, "run_task_turn", run)
    endpoint = state.base_url + "/assistant/turn"
    for changes, status in [
        ({"expected_timeline_version_id": "other-version"}, 409),
        ({"selected_object_refs": ["clip:not-an-object-in-this-task"]}, 422),
        ({"playhead_ms": 999_999}, 422),
    ]:
        refused = state.client.post(endpoint, json={**payload, **changes})
        assert refused.status_code == status, refused.text
    other_plan = replace(state.production.plan_records.get_creation_plan(state.workspace_id, task.plan_id),
        id="other-editor-plan", material_matches=[])
    other_task = replace(task, id="other-editor-task", plan_id=other_plan.id,
        current_timeline_version_id=None, montage_plan_id=None)
    with state.production._connect() as conn:
        state.production.plan_records.insert_confirmed_creation_plan(conn, other_plan, other_task)
    other = state.client.post("/api/assistant/conversations", json={
        "scope_kind": "task", "scope_id": other_task.id, "title": "另一份作品",
    })
    assert other.status_code == 200, other.text
    other_id = other.json()["id"]
    other_draft = repo.save_draft(other_id, state.workspace_id, member, message, 0)
    conversation_ids = (conversation["id"], other_id)
    before = [repo.get(id_, state.workspace_id, member) for id_ in conversation_ids]
    for editor_selection in (True, False):
        wrong_id = str(uuid4())
        refused = state.client.post(endpoint, json={
            **payload, "conversation_id": other_id, "client_request_id": wrong_id,
            "expected_draft_version": other_draft["draft_version"], "use_current_editor_selection": editor_selection,
        })
        assert refused.status_code == 409 and "当前作品" in refused.text, refused.text
        assert repo.request_context(wrong_id, other_id, state.workspace_id, member) is None
    assert [repo.get(id_, state.workspace_id, member) for id_ in conversation_ids] == before
    assert all(repo.list_turns(id_) == [] for id_ in conversation_ids)
    assert calls == []

    first = state.client.post(endpoint, json=payload)
    assert first.status_code == 200, first.text
    assert calls[0]["selected_refs"] == selected_refs
    assert calls[0]["playhead_ms"] == payload["playhead_ms"]
    assert calls[0]["task_version"] == {"timeline_version_id": timeline.id, "timeline_sequence": timeline.sequence}
    assert repo.get(conversation["id"], state.workspace_id, member)["selected_reference"] is None
    args = (payload["client_request_id"], conversation["id"], state.workspace_id, member)
    frozen = repo.request_context(*args)
    assert frozen["selected_object_refs"] == selected_refs
    assert frozen["target_snapshot"]["selected_references"] == []

    reference_path = f"/api/assistant/conversations/{conversation['id']}/reference"
    pinned = state.client.patch(reference_path, json={"expected_reference_version": 0,
        "selected_reference": {"kind": "shot", "object_id": state.clip.id, "label": "固定镜头",
                               "task_id": task.id, "version": timeline.id}})
    assert pinned.status_code == 200, pinned.text
    replay = state.client.post(endpoint, json=payload)
    assert replay.status_code == 200 and replay.json() == first.json()
    wrong_scope_replay = state.client.post(endpoint, json={**payload, "conversation_id": other_id})
    assert wrong_scope_replay.status_code == 409, wrong_scope_replay.text
    original = state.client.get(f"/api/assistant/conversations/{conversation['id']}/requests/{payload['client_request_id']}")
    assert original.status_code == 200 and original.json()["request_context"] == frozen
    wrong_scope_read = state.client.get(f"/api/assistant/conversations/{other_id}/requests/{payload['client_request_id']}")
    assert wrong_scope_read.status_code == 404
    assert repo.get(other_id, state.workspace_id, member) == before[1]
    assert repo.list_turns(other_id) == []
    altered = state.client.post(endpoint, json={**payload, "selected_object_refs": ["clip:new-editor-selection"]})
    assert altered.status_code == 409, altered.text
    assert repo.request_context(*args) == frozen
    assert len(calls) == 1

    cleared = state.client.patch(reference_path, json={
        "expected_reference_version": pinned.json()["reference_version"], "selected_reference": None})
    assert cleared.status_code == 200, cleared.text
    existing = repo.get(conversation["id"], state.workspace_id, member)
    after_clear = repo.save_draft(conversation["id"], state.workspace_id, member, message, existing["draft_version"])
    later = {**payload, "client_request_id": str(uuid4()), "expected_draft_version": after_clear["draft_version"],
             "expected_reference_version": cleared.json()["reference_version"]}
    refused = state.client.post(endpoint, json=later)
    assert refused.status_code == 422, refused.text
    legacy = state.client.post(endpoint, json={**later, "use_current_editor_selection": False})
    assert legacy.status_code == 200, legacy.text
    assert calls[1]["selected_refs"] == []
    assert len(calls) == 2


def test_task_uses_its_saved_connection_only_once_and_replays_without_a_live_key(
    material_edit_state, monkeypatch, request, workspace_secrets_tool_double,
):
    from fastapi.testclient import TestClient

    state = material_edit_state
    isolate_assistant_turn_control(monkeypatch, request)
    monkeypatch.setattr(main, "settings", replace(main.settings, database_path=str(state.production.database_path)))
    repo, member = main.conversation_repo, state.member.member_id
    workspace = state.workspace_id
    chat = repo.create(workspace, member, "task", state.task.id)
    text = "只核对当前画面。"
    draft = repo.save_draft(chat["id"], workspace, member, text, 0)
    client = TestClient(main.app, headers={"X-Local-Member-Token": state.member_token}, client=("127.0.0.1", 50000))
    connections = "/api/settings/llm-connections"
    endpoint = state.base_url + "/assistant/turn"
    assert client.get(connections).status_code == 403
    state.members.set_role(member, "owner")
    for provider in ("minimax", "deepseek"):
        saved = client.post(connections, json={"provider": provider, "action": "save",
            "expected_revision": None, "api_key": "synthetic-" + provider})
        assert saved.status_code == 200, saved.text
    items = {entry["provider"]: entry for entry in saved.json()["items"]}
    selected = {key: items["deepseek"][key] for key in ("connection_id", "revision", "model")}
    payload = {"conversation_id": chat["id"], "client_request_id": str(uuid4()), "message": text,
               "expected_draft_version": draft["draft_version"], "expected_reference_version": 0,
               "context_stage": "montage", "llm_connection": selected}
    calls = []

    def run(settings, **kwargs):
        calls.append((settings.effective_llm_provider, settings.effective_llm_model))
        assert settings.effective_llm_api_key == "synthetic-deepseek"
        assert client.post(connections, json={"provider": "deepseek", "action": "delete",
                           "expected_revision": selected["revision"]}).status_code == 200
        return "已核对画面。", None

    monkeypatch.setattr(main, "run_task_turn", run)
    monkeypatch.setattr(main, "_workspace_settings_for", lambda _: pytest.fail("unexpected default connection"))
    state.members.set_role(member, "member")
    assert client.post(endpoint, json=payload).status_code == 403
    state.members.set_role(member, "owner")
    other = repo.create(workspace, member, "home", "home")
    with monkeypatch.context() as patch:
        patch.setattr(main, "resolve_llm_connection", lambda *_: pytest.fail("wrong conversation read a key"))
        refused = client.post(endpoint, json={**payload, "conversation_id": other["id"]})
        assert refused.status_code == 409
    with monkeypatch.context() as patch:
        from app.llm_connections import LlmConnectionSelectionError

        def unavailable(*_args):
            raise LlmConnectionSelectionError(503, "llm_connection_unavailable", "文字服务暂时不可用。")

        patch.setattr(main, "resolve_llm_connection", unavailable)
        stream = client.post(endpoint, headers={"Accept": "text/event-stream"}, json=payload)
        events = [json.loads(line[5:]) for line in stream.text.splitlines() if line.startswith("data:")]
        assert all(event["type"] != "turn_started" for event in events)
        assert events[-1]["failure"] == {"code": "llm_connection_unavailable", "submission_effect": "not_submitted"}
    with monkeypatch.context() as patch:
        from fastapi import HTTPException

        def unverified(*_args):
            raise HTTPException(503, "INTERNAL_DEVICE_LOOKUP")

        patch.setattr(main, "_require_llm_connection_access", unverified)
        patch.setattr(main, "resolve_llm_connection", lambda *_: pytest.fail("read a key before access"))
        stream = client.post(endpoint, headers={"Accept": "text/event-stream"}, json=payload)
        events = [json.loads(line[5:]) for line in stream.text.splitlines() if line.startswith("data:")]
        assert all(event["type"] != "turn_started" for event in events)
        assert events[-1]["failure"] == {"code": "llm_device_access_unavailable", "submission_effect": "not_submitted"}
        assert "INTERNAL_DEVICE_LOOKUP" not in stream.text and not calls
    changed = {**payload, "llm_connection": {**selected, "model": "deepseek-v4-pro"}}
    assert client.post(endpoint, json=changed).status_code == 409
    assert repo.get(chat["id"], workspace, member)["draft_version"] == draft["draft_version"]
    response = client.post(endpoint, json=payload)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["provider"] == "deepseek" and result["model"] == "deepseek-flash"
    assert "synthetic-" not in response.text
    assert client.post(endpoint, json=payload).json() == result
    assert client.post(endpoint, json=changed).status_code == 409
    assert client.post(endpoint, json={**payload, "client_request_id": str(uuid4())}).status_code == 409
    assert calls == [("deepseek", "deepseek-flash")]
    assert client.get(connections).json()["items"] == [items["minimax"]]
    original = repo.consumed_turn_request_context(result["turn_id"], chat["id"], workspace, member, original=True)
    assert original["llm_connection"] == selected and "synthetic-" not in json.dumps(original)
    goal = {"original_turn_id": result["turn_id"], "conversation_id": chat["id"],
            "workspace_id": workspace, "member_id": member}
    adapter = main._task_turn_http_adapter()
    with pytest.raises(main.AssistantUnavailable, match="连接已变化"):
        adapter._goal_settings(goal)
    state.members.set_role(member, "member")
    monkeypatch.setattr(main, "resolve_llm_connection", lambda *_: pytest.fail("revoked member read a key"))
    with pytest.raises(main.AssistantUnavailable, match="当前成员"):
        adapter._goal_settings(goal)


def test_parallel_tasks_keep_their_own_selected_model_and_readback(
    material_edit_state, monkeypatch, request, workspace_secrets_tool_double,
):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from fastapi.testclient import TestClient

    state = material_edit_state
    isolate_assistant_turn_control(monkeypatch, request)
    monkeypatch.setattr(main, "settings", replace(main.settings, database_path=str(state.production.database_path)))
    member, workspace = state.member.member_id, state.workspace_id
    state.members.set_role(member, "owner")
    first = state.production.task_records.get_creation_task(workspace, state.task.id)
    plan = replace(state.production.plan_records.get_creation_plan(workspace, first.plan_id),
                   id="model-second-plan", material_matches=[])
    second = replace(first, id="model-second-task", plan_id=plan.id, current_timeline_version_id=None,
                     montage_plan_id=None)
    with state.production._connect() as conn:
        state.production.plan_records.insert_confirmed_creation_plan(conn, plan, second)
    providers = {first.id: "deepseek", second.id: "minimax"}
    barrier = Barrier(2, timeout=8)

    def model(settings, **kwargs):
        barrier.wait()
        provider = providers[kwargs["task_id"]]
        assert settings.effective_llm_provider == provider
        assert settings.llm_thinking_level == ("low" if provider == "deepseek" else None)
        assert settings.effective_llm_api_key == "synthetic-" + provider
        return "仅核对，未开始制作。", None

    monkeypatch.setattr(main, "run_task_turn", model)
    jobs = []
    for task_id, provider in providers.items():
        client = TestClient(main.app, headers={"X-Local-Member-Token": state.member_token}, client=("127.0.0.1", 50000))
        save = client.post("/api/settings/llm-connections", json={"provider": provider, "action": "save",
            "expected_revision": None, "api_key": "synthetic-" + provider})
        assert save.status_code == 200, save.text
        item = next(entry for entry in save.json()["items"] if entry["provider"] == provider)
        chat = main.conversation_repo.create(workspace, member, "task", task_id)
        message = "只核对作品状态。"
        draft = main.conversation_repo.save_draft(chat["id"], workspace, member, message, 0)
        payload = {"conversation_id": chat["id"], "client_request_id": str(uuid4()), "message": message,
                   "expected_draft_version": draft["draft_version"], "expected_reference_version": 0,
                   "context_stage": "montage",
                   "llm_connection": {key: item[key] for key in ("connection_id", "revision", "model")}}
        if provider == "deepseek":
            payload["llm_connection"]["thinking_level"] = "low"
        jobs.append((client, task_id, payload))

    def send(job):
        client, task_id, payload = job
        response = client.post(f"/api/creation-tasks/{task_id}/assistant/turn", json=payload)
        assert response.status_code == 200, response.text
        turn = main.conversation_repo.get_turn(response.json()["turn_id"])
        receipt = turn["result"]["response"]
        assert receipt["provider"] == providers[task_id]
        assert receipt["model"] == payload["llm_connection"]["model"]
        if providers[task_id] == "deepseek":
            changed = {**payload, "llm_connection": {**payload["llm_connection"], "thinking_level": "max"}}
            assert client.post(f"/api/creation-tasks/{task_id}/assistant/turn", json=changed).status_code == 409
        assert "synthetic-" not in json.dumps(turn)

    with ThreadPoolExecutor(max_workers=2) as workers:
        list(workers.map(send, jobs))


def test_move_by_ordinal_is_local_but_preview_and_swaps_stay_distinct(storyboard, monkeypatch, request):
    state = storyboard
    isolate_assistant_turn_control(monkeypatch, request)
    monkeypatch.setattr(main, 'settings', replace(main.settings, database_path=str(state.production.database_path)))
    monkeypatch.setattr(main, 'run_task_turn', lambda *a, **kw: pytest.fail('unexpected model call'))
    repo, member = main.conversation_repo, state.member.member_id
    chat = repo.create(state.workspace_id, member, 'task', state.task.id)
    before = current(state)
    url = state.base_url + '/assistant/turn'

    def submit(command, *, local_only=False):
        draft = repo.get(chat['id'], state.workspace_id, member)
        draft = repo.save_draft(chat['id'], state.workspace_id, member, command, draft['draft_version'])
        return state.client.post(url, json=dict(conversation_id=chat['id'], client_request_id=str(uuid4()),
            expected_draft_version=draft['draft_version'], expected_reference_version=0, message=command,
            context_stage='montage', local_only=local_only,
            expected_timeline_version_id=state.task.current_timeline_version_id,
            expected_timeline_sequence=before['task']['timeline_sequence']))

    for command in ('把第一个镜头移到第三位，只生成修改提案', '把第一个镜头和第三个镜头交换'):
        rejected = submit(command, local_only=True)
        assert rejected.status_code == 422 and rejected.json()['detail']['error'] == 'local_edit_not_resolved'
        assert _plan(current(state)) == _plan(before)
    moved = submit('把第一个镜头移到第三位')
    assert moved.status_code == 200, moved.text
    assert moved.json()['provider'] == 'local' and moved.json()['timeline_action'] == 'apply'
    after = current(state)
    assert [clip['id'] for clip in _plan(after)['clips']] == ['clip-2', 'clip-3', 'clip-1']
    assert _plan(after)['audio_timeline'] == _plan(before)['audio_timeline']
    assert after['task']['timeline_sequence'] == before['task']['timeline_sequence'] + 1
    assert repo.get_task_goal(moved.json()['turn_id']) is None
