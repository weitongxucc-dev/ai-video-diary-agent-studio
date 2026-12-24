"""Assistant edits through real isolated repositories; no model or production data."""
import json
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest

import app.main as main
from app import workspace_settings as storage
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
    model_settings = replace(main.settings, llm_provider="custom", llm_model="fixture",
        llm_base_url="https://example.invalid/v1", llm_api_key=None)
    monkeypatch.setattr(main, "_workspace_settings_for", lambda _: model_settings)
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
    revision = storage.workspace_connection_revision(state.workspace_id)
    assert revision
    assert context["implicit_llm_connection"] == {
        "connection_id": "default", "provider": "custom", "model": "fixture", "revision": revision,
    }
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
        public_context = original.json()["request_context"]
        assert "implicit_llm_connection" not in public_context
        assert public_context == {key: value for key, value in context.items() if key != "implicit_llm_connection"}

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
    model_settings = replace(main.settings, llm_provider="custom", llm_model="fixture",
        llm_base_url="https://example.invalid/v1", llm_api_key=None)
    monkeypatch.setattr(main, "_workspace_settings_for", lambda _: model_settings)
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
    revision = storage.workspace_connection_revision(state.workspace_id)
    assert revision
    assert frozen["implicit_llm_connection"] == {
        "connection_id": "default", "provider": "custom", "model": "fixture", "revision": revision,
    }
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
    assert original.status_code == 200, original.text
    public_context = original.json()["request_context"]
    assert "implicit_llm_connection" not in public_context
    assert public_context == {key: value for key, value in frozen.items() if key != "implicit_llm_connection"}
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


@pytest.mark.parametrize(("provider", "base_url", "requires_key"), [
    ("deepseek", "https://api.deepseek.com", True),
    ("ollama", "https://example.invalid/v1", True),
    ("ollama", "http://127.0.0.1:11434/v1", False),
    ("custom", "https://example.invalid/v1", False),
], ids=["cloud", "remote-local-provider", "anonymous-local", "custom"])
def test_ordinary_task_model_checks_required_key_before_consuming_draft(
    material_edit_state, monkeypatch, request, workspace_secrets_tool_double, provider, base_url, requires_key,
):
    from app.assistant.runtime_configuration import _configured_model

    state = material_edit_state
    isolate_assistant_turn_control(monkeypatch, request)
    monkeypatch.setattr(main, "settings", replace(main.settings, database_path=str(state.production.database_path)))
    repo, member, workspace = main.conversation_repo, state.member.member_id, state.workspace_id
    storage.save_workspace_config(workspace, {
        "llm_provider": provider, "llm_model": "fixture-model", "llm_base_url": base_url,
    })
    chat = repo.create(workspace, member, "task", state.task.id)
    path = f"/api/assistant/conversations/{chat['id']}"
    text = "核对所选镜头的原素材。"
    draft = repo.save_draft(chat["id"], workspace, member, text, 0)
    pinned = state.client.patch(f"{path}/reference", json={
        "expected_reference_version": 0,
        "selected_reference": {"kind": "shot", "object_id": state.clip.id, "label": "当前镜头",
                               "task_id": state.task.id, "version": state.task.current_timeline_version_id},
    })
    assert pinned.status_code == 200, pinned.text
    before = repo.get(chat["id"], workspace, member)
    calls = []

    def run(settings, **_kwargs):
        calls.append(settings)
        assert _configured_model(settings) == (base_url, "fixture-model", "")
        return "已核对作品。", None

    monkeypatch.setattr(main, "run_task_turn", run)
    request_id = str(uuid4())
    response = state.client.post(state.base_url + "/assistant/turn", json={
        "conversation_id": chat["id"], "client_request_id": request_id, "message": text,
        "expected_draft_version": draft["draft_version"], "expected_reference_version": pinned.json()["reference_version"],
        "context_stage": "montage",
    })
    if requires_key:
        assert repo.get(chat["id"], workspace, member) == before, response.text
        assert repo.list_turns(chat["id"]) == []
        assert repo.request_context(request_id, chat["id"], workspace, member) is None
        assert calls == []
        assert response.status_code == 409, response.text
        detail = response.json()["detail"]
        assert detail["error"] == "llm_connection_unavailable"
        assert detail["submission_effect"] == "not_submitted"
    else:
        assert response.status_code == 200, response.text
        assert len(calls) == 1
        assert calls[0].effective_llm_provider == provider
        assert repo.request_context(request_id, chat["id"], workspace, member)["implicit_llm_connection"] == {
            "connection_id": "default", "provider": provider, "model": "fixture-model",
            "revision": storage.workspace_connection_revision(workspace),
        }


@pytest.mark.parametrize("selection_kind", ["default-override", "default-without-level", "ordinary-default"])
def test_running_replay_uses_original_model_evidence_without_resolving_live_settings(
    material_edit_state, monkeypatch, request, workspace_secrets_tool_double, selection_kind,
):
    from fastapi.testclient import TestClient

    state = material_edit_state
    isolate_assistant_turn_control(monkeypatch, request)
    monkeypatch.setattr(main, "settings", replace(main.settings, database_path=str(state.production.database_path)))
    repo, member, workspace = main.conversation_repo, state.member.member_id, state.workspace_id
    storage.save_workspace_config(workspace, {
        "llm_provider": "deepseek", "llm_model": "deepseek-flash", "llm_base_url": "https://api.deepseek.com",
    })
    storage.save_workspace_secret(workspace, "llm_api_key", "synthetic-workspace-key")
    explicit = selection_kind != "ordinary-default"
    default_binding = {"connection_id": "default", "provider": "deepseek", "model": "deepseek-flash",
                       "revision": storage.workspace_connection_revision(workspace)}
    selected = {**default_binding, "thinking_level": "low"} if selection_kind == "default-override" else default_binding
    chat = repo.create(workspace, member, "task", state.task.id)
    message = "请概括作品当前状态。"
    draft = repo.save_draft(chat["id"], workspace, member, message, 0)
    payload = {"conversation_id": chat["id"], "client_request_id": str(uuid4()), "message": message,
               "expected_draft_version": draft["draft_version"], "expected_reference_version": 0,
               "context_stage": "montage"}
    if explicit:
        payload["llm_connection"] = selected
    endpoint = state.base_url + "/assistant/turn"
    client = TestClient(main.app, headers={"X-Local-Member-Token": state.member_token}, client=("127.0.0.1", 50000))
    if explicit:
        assert client.post(endpoint, json=payload).status_code == 403
        assert repo.get(chat["id"], workspace, member)["draft_version"] == draft["draft_version"]
        state.members.set_role(member, "owner")
    calls = []

    def run(settings, **kwargs):
        turn_id = kwargs["turn_id"]
        calls.append(turn_id)
        assert len(calls) == 1
        assert settings.llm_connection_origin == "default"
        expected_level = "low" if selection_kind == "default-override" else main.settings.llm_thinking_level
        assert settings.llm_thinking_level == expected_level
        assert settings.effective_llm_api_key == "synthetic-workspace-key"
        assert selected["revision"] == storage.workspace_connection_revision(workspace)
        goal = {"original_turn_id": turn_id, "conversation_id": chat["id"],
                "workspace_id": workspace, "member_id": member}
        if explicit:
            followup_text = "补充核对这一段。"
            followup = repo.save_draft(chat["id"], workspace, member, followup_text, draft["draft_version"] + 1)
            original = repo.consumed_turn_request_context(turn_id, chat["id"], workspace, member, original=True)
            followup_context = {key: original[key] for key in ("kind", "task_id", "selected_reference", "target_snapshot")}
            item, created = repo.enqueue_input(chat["id"], workspace, member,
                target_turn_id=turn_id, client_request_id=str(uuid4()), message=followup_text, mode="steer",
                expected_draft_version=followup["draft_version"], expected_reference_version=0,
                request_context=followup_context)
            assert created
            # Seed a synthetic running goal so the real consumer updates the receipt.
            with repo._connect() as db:
                repo._write_goal(db, {"id": turn_id}, {**goal, "task_id": state.task.id,
                    "current_turn_id": turn_id, "status": "running", "revision": 0,
                    "original_instruction": message, "request_context": original,
                    "target_snapshot": original["target_snapshot"], "handled_event_ids": []})
            repo.consume_task_goal_input(chat["id"], workspace, member, item["input_id"],
                expected_binding={"turn_id": turn_id, "goal_revision": "0"},
                validate=lambda _db, current, _goal: current["request_context"],
                seal=lambda _db, _prior, _goal, context: context)
            active = repo.consumed_turn_request_context(turn_id, chat["id"], workspace, member)
            assert "llm_connection" not in active
        assert main._task_turn_http_adapter()._goal_settings(goal).llm_thinking_level == expected_level
        storage.save_workspace_config(workspace, {"llm_provider": "minimax", "llm_model": "different-model"})
        with monkeypatch.context() as patch:
            def forbid_key(*_args, **_kwargs):
                pytest.fail("replay or stale continuation read a live credential")

            patch.setattr(storage, "_run_security", forbid_key)
            with storage._lock:
                storage._secret_cache.clear()
            response = client.post(endpoint, json=payload)
            assert response.status_code == 200, response.text
            running = response.json()
            assert running["turn_id"] == turn_id and running["turn_status"] == "running"
            assert (running["provider"], running["model"]) == (("deepseek", "deepseek-flash") if explicit else ("", ""))
            with pytest.raises(main.AssistantUnavailable, match="连接已变化"):
                main._task_turn_http_adapter()._goal_settings(goal)
            with pytest.raises(main.AssistantUnavailable, match="连接已变化"):
                main._task_turn_http_adapter()._goal_settings(goal, require_original=False)
            if explicit:
                changed = {**payload, "llm_connection": {**selected, "thinking_level": "high"}}
                assert client.post(endpoint, json=changed).status_code == 409
                state.members.set_role(member, "member")
                with pytest.raises(main.AssistantUnavailable, match="当前成员"):
                    main._task_turn_http_adapter()._goal_settings(goal)
                state.members.set_role(member, "owner")
            else:
                conversation_path = f"/api/assistant/conversations/{chat['id']}"
                receipt_path = f"{conversation_path}/requests/{payload['client_request_id']}"
                original_receipt = client.get(receipt_path)
                assert original_receipt.status_code == 200, original_receipt.text
                assert original_receipt.json()["turn_id"] == turn_id
                assert "implicit_llm_connection" not in original_receipt.json()["request_context"]
                original_context = repo.consumed_turn_request_context(turn_id, chat["id"], workspace, member, original=True)
                followup_text = "补充核对所选镜头的原素材。"
                current = repo.get(chat["id"], workspace, member)
                repo.save_draft(chat["id"], workspace, member, followup_text, current["draft_version"])
                pinned = client.patch(f"{conversation_path}/reference", json={
                    "expected_reference_version": current["reference_version"],
                    "selected_reference": {"kind": "shot", "object_id": state.clip.id, "label": "补充镜头",
                                           "task_id": state.task.id, "version": original_context["target_snapshot"]["timeline_version_id"]},
                })
                assert pinned.status_code == 200, pinned.text
                before_input = repo.get(chat["id"], workspace, member)
                assert before_input["draft_text"] == followup_text
                assert before_input["selected_reference"]["object_id"] == state.clip.id
                before_turns = repo.list_turns(chat["id"])
                assert repo.list_inputs(chat["id"], workspace, member) == []
                input_id = str(uuid4())
                refused = client.post(f"{conversation_path}/inputs", json={
                    "client_request_id": input_id, "target_turn_id": turn_id, "mode": "steer",
                    "message": followup_text, "expected_draft_version": before_input["draft_version"],
                    "expected_reference_version": before_input["reference_version"],
                })
                assert refused.status_code == 409, refused.text
                detail = refused.json()["detail"]
                assert detail["error"] == "llm_connection_unavailable" and detail["submission_effect"] == "not_submitted"
                assert repo.get(chat["id"], workspace, member) == before_input
                assert repo.list_inputs(chat["id"], workspace, member) == []
                assert repo.list_turns(chat["id"]) == before_turns
                assert repo.request_context(input_id, chat["id"], workspace, member) is None
                saved = client.get(receipt_path)
                assert saved.status_code == 200 and saved.json() == original_receipt.json()
                assert repo.consumed_turn_request_context(turn_id, chat["id"], workspace, member, original=True) == original_context
                assert calls == [turn_id]
                repo.record_model_attempt(workspace, member, chat["id"], turn_id,
                    {"id": f"{uuid4()}:1", "provider": "deepseek", "model": "deepseek-flash", "status": "unknown"})
                running = client.post(endpoint, json=payload).json()
                assert running["turn_status"] == "running"
                assert (running["provider"], running["model"]) == ("deepseek", "deepseek-flash")
                repo.record_model_attempt(workspace, member, chat["id"], turn_id,
                    {"id": f"{uuid4()}:1", "provider": "minimax", "model": "other-model", "status": "unknown"})
                ambiguous = client.post(endpoint, json=payload).json()
                assert ambiguous["turn_status"] == "running"
                assert (ambiguous["provider"], ambiguous["model"]) == ("", "")
        return "已核对作品。", None

    monkeypatch.setattr(main, "run_task_turn", run)
    response = client.post(endpoint, json=payload)
    assert response.status_code == 200, response.text
    receipt = response.json()
    assert (receipt["provider"], receipt["model"]) == ("deepseek", "deepseek-flash")
    assert client.post(endpoint, json=payload).json() == receipt
    assert calls == [receipt["turn_id"]]
    original = repo.consumed_turn_request_context(receipt["turn_id"], chat["id"], workspace, member, original=True)
    assert original.get("llm_connection") == (selected if explicit else None)
    assert original.get("implicit_llm_connection") == (None if explicit else default_binding)
    assert "synthetic-workspace-key" not in json.dumps(original)
    saved = client.get(f"/api/assistant/conversations/{chat['id']}/requests/{payload['client_request_id']}")
    assert saved.status_code == 200, saved.text
    context = saved.json()["request_context"]
    assert context.get("llm_connection") == (selected if explicit else None)
    assert "implicit_llm_connection" not in context
    if not explicit:
        legacy_chat = repo.create(workspace, member, "task", state.task.id)
        legacy_draft = repo.save_draft(legacy_chat["id"], workspace, member, message, 0)
        legacy_payload = {**payload, "conversation_id": legacy_chat["id"], "client_request_id": str(uuid4()),
                          "expected_draft_version": legacy_draft["draft_version"]}
        legacy, created = repo.create_turn_idempotent(
            legacy_chat["id"], workspace, member, message, legacy_payload["client_request_id"],
            legacy_draft["draft_version"], context, expected_reference_version=0,
        )
        assert created
        legacy_result = {"kind": "failure", "message": "原请求失败。", "status_code": 503}
        repo.finish_turn(legacy["id"], "failed", result=legacy_result)
        legacy_goal = {"original_turn_id": legacy["id"], "conversation_id": legacy_chat["id"],
                       "workspace_id": workspace, "member_id": member}
        adapter = main._task_turn_http_adapter()
        with pytest.raises(main.AssistantUnavailable, match="无法核实原对话"):
            adapter._goal_settings(legacy_goal)
        assert adapter._goal_settings(legacy_goal, require_original=False).effective_llm_model == "different-model"
        streamed = client.post(endpoint, headers={"Accept": "text/event-stream"}, json=legacy_payload)
        events = [json.loads(line[5:]) for line in streamed.text.splitlines() if line.startswith("data:")]
        assert events[-1]["type"] == "error" and events[-1]["status"] == 503
        assert not any(event["type"] == "turn_started" for event in events)
        assert repo.get_turn(legacy["id"])["result"] == legacy_result
        assert calls == [receipt["turn_id"]]


@pytest.fixture
def queued_model_followup(material_edit_state, monkeypatch, request, workspace_secrets_tool_double):
    state = material_edit_state
    isolate_assistant_turn_control(monkeypatch, request)
    monkeypatch.setattr(main, "settings", replace(main.settings, database_path=str(state.production.database_path)))
    ws, member, task_id = state.workspace_id, state.member.member_id, state.task.id
    storage.save_workspace_config(ws, {
        "llm_provider": "deepseek", "llm_model": "deepseek-flash", "llm_base_url": "https://api.deepseek.com",
    })
    storage.save_workspace_secret(ws, "llm_api_key", "synthetic-turn-key")
    repo = main.conversation_repo
    chat = repo.current_or_create(ws, member, "task", task_id)
    version = state.production.timeline_records.get_timeline_version(ws, state.task.current_timeline_version_id)
    context = {"kind": "task", "task_id": task_id, "stage": "montage", "selected_reference": None,
               "selected_object_refs": [], "target_snapshot": {"timeline_version_id": version.id,
                                                              "timeline_sequence": version.sequence}}
    binding = {"connection_id": "default", "provider": "deepseek", "model": "deepseek-flash",
               "revision": storage.workspace_connection_revision(ws)}
    return state, repo, chat, version, context, binding


def register_model_followup(state, repo, chat, context):
    owner = (chat["id"], state.workspace_id, state.member.member_id)
    text = "先准备预览，再根据结果精简。"
    draft = repo.save_draft(*owner, text, 0)
    request_id = str(uuid4())
    turn, created = repo.create_turn_idempotent(*owner, text, request_id, draft["draft_version"], context)
    assert created
    followup = "把原口播再精简一些。"
    draft = repo.save_draft(*owner, followup, draft["draft_version"] + 1)
    # Keep only the selected target on the queued input, as the HTTP freeze step does for a private default.
    input_context = {key: value for key, value in context.items()
                     if key not in {"implicit_llm_connection", "llm_connection"}}
    item, created = repo.enqueue_input(*owner, target_turn_id=turn["id"], client_request_id=str(uuid4()),
        message=followup, mode="follow_up", expected_draft_version=draft["draft_version"],
        expected_reference_version=0, request_context=input_context)
    assert created and item["status"] == "accepted"
    repo.finish_turn(turn["id"], "completed", "已准备预览。", result={"kind": "task_turn",
        "response": {"edit_preview": {"proposal": {"id": "synthetic-preview"}}}})
    assert repo.register_task_goal(turn["id"])["request_context"] == context
    return owner, turn["id"], request_id


@pytest.mark.parametrize("binding_kind", ["implicit", "explicit", "legacy", "malformed", "wrong_task", "wrong_member", "root_self_reference"])
def test_queued_followup_uses_root_model_at_trim_http_boundary(queued_model_followup, monkeypatch, binding_kind):
    from app.creation.skills import routes as trim_routes

    state, repo, chat, version, context, binding = queued_model_followup
    if binding_kind == "explicit":
        state.members.set_role(state.member.member_id, "owner")
        context["llm_connection"] = binding
    elif binding_kind == "implicit":
        context["implicit_llm_connection"] = binding
    elif binding_kind == "malformed":
        context["implicit_llm_connection"] = None
    owner, root_id, _ = register_model_followup(state, repo, chat, context)
    candidate, = repo.pending_input_candidates()
    # The real repository owns claim and receipts. Editing authorization and media execution are outside this fixture.
    claim = repo.claim_pending_goal_input(candidate, validate=lambda _db, item, _goal: item["request_context"],
                                         seal=lambda *_: None)
    child_id = claim["turn_id"]
    child_context = repo.consumed_turn_request_context(child_id, *owner, original=True)
    assert child_context["original_turn_id"] == root_id
    assert "implicit_llm_connection" not in child_context and "llm_connection" not in child_context
    calls = []

    def read_model(settings, _document, *_args, scope, **_kwargs):
        assert scope == (owner[1], owner[2], owner[0], child_id)
        calls.append((settings.effective_llm_provider, settings.effective_llm_model))
        return {"fixture_received_model": settings.effective_llm_model}

    monkeypatch.setattr(trim_routes, "run_semantic_trim", lambda *_args, select, **_kwargs: select(None))
    monkeypatch.setattr(trim_routes, "select_deletions", read_model)
    path = state.base_url + "/skills/semantic-trim"
    payload = {"assistant_turn_id": child_id, "target_duration_ms": 1500,
               "expected_timeline_version_id": version.id, "expected_timeline_sequence": version.sequence}

    def send():
        return state.client.post(path, json={**payload, "request_id": str(uuid4())})

    if binding_kind in {"wrong_task", "wrong_member", "root_self_reference"}:
        # Simulate persisted corruption after a valid claim. The live repository still reads the child.
        with repo._connect() as db:
            if binding_kind == "wrong_member":
                db.execute("UPDATE assistant_conversation_request_receipts SET member_id=? WHERE turn_id=?",
                           (str(uuid4()), root_id))
            else:
                root_context = ({**context, "task_id": str(uuid4())} if binding_kind == "wrong_task"
                                else {**context, "source_kind": "business_event", "original_turn_id": root_id})
                db.execute("UPDATE assistant_conversation_request_receipts SET request_context_json=? WHERE turn_id=?",
                           (json.dumps(root_context), root_id))
    if binding_kind in {"malformed", "wrong_task", "wrong_member", "root_self_reference"}:
        rejected = send()
        assert rejected.status_code == 409, rejected.text
        assert calls == []
        return
    first = send()
    assert first.status_code == 200, first.text
    assert calls == [("deepseek", "deepseek-flash")]
    if binding_kind == "explicit":
        state.members.set_role(state.member.member_id, "member")
    else:
        storage.save_workspace_config(state.workspace_id, {"llm_provider": "minimax", "llm_model": "MiniMax-M3"})
    second = send()
    if binding_kind == "legacy":
        assert second.status_code == 200, second.text
        assert calls == [("deepseek", "deepseek-flash"), ("minimax", "MiniMax-M3")]
    else:
        assert second.status_code == 409, second.text
        assert calls == [("deepseek", "deepseek-flash")]


def test_public_conversation_history_preserves_goal_without_private_binding(queued_model_followup):
    state, repo, chat, _version, context, binding = queued_model_followup
    context["implicit_llm_connection"] = binding
    owner, root_id, request_id = register_model_followup(state, repo, chat, context)
    stored_turn = repo.get_turn(root_id)
    stored_goal = stored_turn["result"]["goal_continuation"]
    assert stored_goal["request_context"]["implicit_llm_connection"] == binding
    public_context = {key: value for key, value in context.items() if key != "implicit_llm_connection"}
    path = f"/api/assistant/conversations/{chat['id']}"
    receipt = state.client.get(f"{path}/requests/{request_id}")
    assert receipt.status_code == 200, receipt.text
    assert receipt.json()["request_context"] == public_context
    for history in (state.client.get(path), state.client.post("/api/assistant/conversations/current",
                    json={"scope_kind": "task", "scope_id": state.task.id})):
        assert history.status_code == 200, history.text
        assert history.json()["id"] == chat["id"]
        turn, = history.json()["turns"]
        assert turn["id"] == root_id
        assert turn["result"]["goal_continuation"] == {**stored_goal, "request_context": public_context}
        assert binding["revision"] not in history.text
    assert repo.get_turn(root_id) == stored_turn
    assert repo.request_context(request_id, *owner) == context


def test_running_local_turn_does_not_report_an_unused_default_model(storyboard, monkeypatch, request):
    from app.assistant import task_turn_routes

    state = storyboard
    isolate_assistant_turn_control(monkeypatch, request)
    monkeypatch.setattr(main, "settings", replace(main.settings, database_path=str(state.production.database_path)))
    repo, member, workspace = main.conversation_repo, state.member.member_id, state.workspace_id
    chat = repo.create(workspace, member, "task", state.task.id)
    message = "把第一个镜头移到第三位"
    draft = repo.save_draft(chat["id"], workspace, member, message, 0)
    payload = {"conversation_id": chat["id"], "client_request_id": str(uuid4()), "message": message,
               "expected_draft_version": draft["draft_version"], "expected_reference_version": 0,
               "context_stage": "montage", "expected_timeline_version_id": state.task.current_timeline_version_id,
               "expected_timeline_sequence": current(state)["task"]["timeline_sequence"],
               "llm_connection": {"connection_id": "default", "provider": "deepseek", "model": "deepseek-flash",
                                  "revision": "0" * 64, "thinking_level": "low"}}
    endpoint = state.base_url + "/assistant/turn"
    run_local = task_turn_routes.apply_local_edit

    def replay_before_local_edit(**kwargs):
        response = state.client.post(endpoint, json=payload)
        assert response.status_code == 200, response.text
        running = response.json()
        assert running["turn_id"] == kwargs["turn_id"] and running["turn_status"] == "running"
        assert (running["provider"], running["model"]) == ("", "")
        return run_local(**kwargs)

    monkeypatch.setattr(task_turn_routes, "apply_local_edit", replay_before_local_edit)
    response = state.client.post(endpoint, json=payload)
    assert response.status_code == 200, response.text
    assert response.json()["provider"] == "local"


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


@pytest.mark.parametrize("local_only", [False, True])
def test_move_by_ordinal_is_local_but_preview_and_swaps_stay_distinct(
    storyboard, monkeypatch, request, workspace_secrets_tool_double, local_only,
):
    state = storyboard
    isolate_assistant_turn_control(monkeypatch, request)
    monkeypatch.setattr(main, 'settings', replace(main.settings, database_path=str(state.production.database_path)))
    storage.save_workspace_config(state.workspace_id, {"llm_provider": "deepseek", "llm_model": "deepseek-flash"})
    assert main._workspace_settings_for(state.workspace_id).effective_llm_api_key is None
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
    moved = submit('把第一个镜头移到第三位', local_only=local_only)
    assert moved.status_code == 200, moved.text
    assert moved.json()['provider'] == 'local' and moved.json()['timeline_action'] == 'apply'
    after = current(state)
    assert [clip['id'] for clip in _plan(after)['clips']] == ['clip-2', 'clip-3', 'clip-1']
    assert _plan(after)['audio_timeline'] == _plan(before)['audio_timeline']
    assert after['task']['timeline_sequence'] == before['task']['timeline_sequence'] + 1
    assert repo.get_task_goal(moved.json()['turn_id']) is None
