"""Shared fine-edit HTTP/version contracts; no live model or media executor."""
from copy import deepcopy
from dataclasses import replace
from uuid import uuid4

import pytest

import app.main as main
from app.audio_timeline import TimelineAudioTrack
from app.creation.transactions import clone_subtitle_track
from app.montage import creation_task_montage_plan_from_payload, creation_task_montage_plan_to_payload
from app.schemas import CreationTaskExactEditRequest
from app.visual_effects import VisualEffects
from _media_preview_test_fixtures import configure_synthetic_media_budgets
from test_material_edit_qualification import material_edit_state as material_edit_state  # noqa: F401
from test_montage_pipeline import person_render_edit_state as person_render_edit_state  # noqa: F401
from test_montage_pipeline import _granted_domain_preview_adapter
from test_typed_assistant_edits_api import linked_speed_http_state as linked_speed_http_state  # noqa: F401


@pytest.fixture
def fine_state(material_edit_state, monkeypatch):
    state = material_edit_state
    monkeypatch.setattr(main, "settings", replace(main.settings, video_inbox_path=str(state.production.video_library_path)))
    monkeypatch.setattr(main, "LEGACY_WORKSPACE_ID", state.workspace_id)
    plan = creation_task_montage_plan_from_payload(state.production.get_creation_task_montage_plan(state.workspace_id, state.task.id))
    graph = main._creation_task_response_adapter().effective_audio_timeline(plan)
    voice = graph.tracks[0].clips[0]
    duration = main._task_audio().source_metadata(state.workspace_id, state.task.id, voice.source_ref)["duration_seconds"]
    voice.source_end_ms = min(voice.source_end_ms, round(duration * 1000))
    music = voice.model_copy(update={"id": "fine-music-clip", "name": "合成音乐", "gain_db": -2,
        "fade_in_ms": 100, "loudness_target_lufs": -20})
    graph.tracks = [track for track in graph.tracks if track.role != 'music' or track.clips]
    graph.tracks.append(TimelineAudioTrack(id="fine-music", name="音乐", role="music", gain_db=-3, clips=[music]))
    plan.audio_timeline = graph
    plan.clips[0].visual_effects = VisualEffects(zoom=1.2, exposure=.4, fade_out_seconds=.2).model_dump()
    plan.clips[1].visual_effects = VisualEffects(zoom=1.4, exposure=.6, fade_out_seconds=.3).model_dump()
    state.production.montage_plan_adoption.save_creation_task_montage_plan(state.workspace_id, state.task.id, plan.id,
        creation_task_montage_plan_to_payload(plan))
    task = state.production.task_records.get_creation_task(state.workspace_id, state.task.id)
    original = state.production.timeline_records.get_timeline_version(state.workspace_id, task.current_timeline_version_id)
    state.production.timeline_records.create_timeline_version(replace(original, id="fine-original-version", parent_version_id=original.id,
        sequence=original.sequence + 1, snapshot={**original.snapshot, "montage": creation_task_montage_plan_to_payload(plan)}))
    state.before = deepcopy(state.client.get(state.base_url).json())
    state.plan = plan
    state.initial_jobs = state.production.job_records.list_job_runs(state.workspace_id, state.task.id)
    return state


def bound(state, **action):
    task = state.production.task_records.get_creation_task(state.workspace_id, state.task.id)
    version = state.production.timeline_records.get_timeline_version(state.workspace_id, task.current_timeline_version_id)
    return {"request_id": str(uuid4()), "expected_timeline_version_id": version.id,
        "expected_timeline_sequence": version.sequence, **action}


def audio_action(*, action="update", target="fine-music-clip", values=None):
    return {"operation_type": "EditAudioTimeline", "audio_edit": {"action": action, "target_id": target,
        "values": values if values is not None else {"gain_db": -8, "fade_out_ms": 300}}}


def preview_and_apply(state, payload):
    url = state.base_url + "/edits/exact/preview?draft=true"
    preview = state.client.post(url, json=payload)
    assert preview.status_code == 200, preview.text
    assert state.client.post(url, json=payload).json() == preview.json()
    assert state.client.get(state.base_url).json()["task"]["current_timeline_version_id"] == payload["expected_timeline_version_id"]
    proposal = preview.json()["proposal"]
    adopted = state.client.post(state.base_url + f"/edits/{proposal['id']}/confirm", json={"request_id": str(uuid4())})
    assert adopted.status_code == 200, adopted.text
    return proposal, state.client.get(state.base_url).json()


def test_catalog_exposes_shared_schema_units_and_true_nested_targets(fine_state):
    state = fine_state
    cap = state.client.get(state.base_url + "/assistant/edit-capabilities").json()
    assert cap["schema"] == CreationTaskExactEditRequest.model_json_schema()
    actions = {item["operation_type"]: item for item in cap["operations"]}
    assert actions["EditAudioTimeline"]["required_fields"] == ["audio_edit"]
    assert actions["AdjustVisualEffects"]["required_fields"] == ["clip_ids", "effects"]
    direct = {item['operation_type']: item for item in cap['direct_apply']['operations']}
    assert direct['InsertClip']['required_fields'] == ['asset_id', 'clip_id', 'segment_id']
    assert direct['ChangeLinkedSpeed']['required_fields'] == ['clip_id', 'playback_rate']
    assert actions["EditAudioTimeline"]["available"] and actions["AdjustVisualEffects"]["available"]
    assert "毫秒" in cap["units"]["audio_edit.values.fade_out_ms"]
    assert "仅music" in cap["units"]["audio_edit.values.duck_under_voice"]
    assert "保持" in cap["units"]["patch"]
    assert "受许可" in cap["units"]["effects.beauty_strength"]
    limits = cap["schema"]["$defs"]["AudioClipPatch"]["properties"]
    assert limits["gain_db"]["minimum"] == -60 and limits["gain_db"]["maximum"] == 12
    assert "gain_points" in limits
    assert limits["playback_rate"]["minimum"] == .25 and limits["playback_rate"]["maximum"] == 4
    assert "playback_rate" not in cap["schema"]["$defs"]["AudioAddValues"]["properties"]
    assert "绝对倍速" in cap["units"]["audio_edit.values.playback_rate"]


@pytest.mark.parametrize("action,target,values", [("update", "fine-music-clip", {"gain_db": -8, "fade_out_ms": 300}),
    ("track", "fine-music", {"gain_db": -9, "duck_under_voice": True}),
    ("update", "fine-music-clip", {"loudness_target_lufs": None, "denoise_db": 3, "muted": True})])
def test_audio_mix_patch_adoption_preserves_other_parameters_and_undo(fine_state, action, target, values):
    state = fine_state
    proposal, after = preview_and_apply(state, bound(state, **audio_action(action=action, target=target, values=values)))
    assert proposal["target_refs"] == [f"audio:{target}"]
    assert proposal["operation"]["payload"]["edit"]["values"] == values
    before_tracks = state.before["montage"]["audio_timeline"]["tracks"]
    tracks = after["montage"]["audio_timeline"]["tracks"]
    assert tracks[0] == before_tracks[0]
    music = tracks[-1] if action == "track" else tracks[-1]["clips"][0]
    previous = before_tracks[-1] if action == "track" else before_tracks[-1]["clips"][0]
    assert music == {**previous, **values}
    assert after["montage"]["clips"] == state.before["montage"]["clips"]
    assert after["montage"]["cues"] == state.before["montage"]["cues"]
    assert after["task"]["timeline_sequence"] == state.before["task"]["timeline_sequence"] + 1
    assert state.client.post(state.base_url + "/timeline/undo", json={'request_id': 'test_audio_mix_patch_adoption_preserves_other_parameters_and_undo:undo:104'}).status_code == 200
    assert state.client.get(state.base_url).json()["montage"]["audio_timeline"] == state.before["montage"]["audio_timeline"]


def test_visual_patch_applies_per_clip_without_resetting_other_effects_or_audio(fine_state):
    state = fine_state
    targets = [clip.id for clip in state.plan.clips]
    proposal, after = preview_and_apply(state, bound(state, operation_type="AdjustVisualEffects", clip_ids=targets,
        effects={"saturation": .7}))
    assert proposal["target_refs"] == [f"clip:{ref}" for ref in targets]
    assert proposal["operation"]["payload"]["effects"] == {"saturation": .7}
    for previous, current in zip(state.before["montage"]["clips"], after["montage"]["clips"]):
        assert current == {**previous, "visual_effects": {**previous["visual_effects"], "saturation": .7}}
    assert after["montage"]["audio_timeline"] == state.before["montage"]["audio_timeline"]
    assert state.client.post(state.base_url + "/timeline/undo", json={'request_id': 'test_visual_patch_applies_per_clip_without_resetting_other_effects_or_audio:undo:118'}).status_code == 200
    assert state.client.get(state.base_url).json()["montage"]["clips"] == state.before["montage"]["clips"]


@pytest.mark.parametrize("failure", ["missing", "empty", "wrong_control", "foreign", "old_version", "locked", "range", "unknown"])
def test_fine_edits_reject_invalid_request_without_version_or_media_effect(fine_state, failure):
    state = fine_state
    payload = bound(state, **audio_action())
    if failure == "missing":
        del payload["audio_edit"]
    elif failure == "empty":
        payload["audio_edit"]["values"] = {}
    elif failure == "wrong_control":
        payload["audio_edit"]["values"] = {"duck_under_voice": True}
    elif failure == "foreign":
        payload["audio_edit"]["target_id"] = "foreign-track"
    elif failure == "old_version":
        payload["expected_timeline_version_id"] = "old-version"
    elif failure == "range":
        payload["audio_edit"]["values"] = {"gain_db": -61}
    elif failure == "unknown":
        payload["audio_edit"]["values"] = {"relative_playback_rate": 2}
    else:
        state.plan.audio_timeline.tracks[-1].locked = True
        state.production.montage_plan_adoption.save_creation_task_montage_plan(state.workspace_id, state.task.id, state.plan.id,
            creation_task_montage_plan_to_payload(state.plan))
    response = state.client.post(state.base_url + "/edits/exact/preview?draft=true", json=payload)
    assert response.status_code in {409, 422}, response.text
    task = state.production.task_records.get_creation_task(state.workspace_id, state.task.id)
    assert task.current_timeline_version_id == payload["expected_timeline_version_id"] or failure == "old_version"
    assert state.production.edit_records.list_edit_operations(state.workspace_id, task.id) == []
    assert state.production.job_records.list_job_runs(state.workspace_id, task.id) == state.initial_jobs


def test_visual_lock_and_full_default_omission_boundaries(fine_state):
    state = fine_state
    selected = state.plan.clips[1]
    selected.locked = True
    state.production.montage_plan_adoption.save_creation_task_montage_plan(state.workspace_id, state.task.id, state.plan.id,
        creation_task_montage_plan_to_payload(state.plan))
    payload = bound(state, operation_type="AdjustVisualEffects", clip_ids=[selected.id], effects={"exposure": .8})
    response = state.client.post(state.base_url + "/edits/exact/preview?draft=true", json=payload)
    assert response.status_code == 409, response.text
    assert CreationTaskExactEditRequest.model_validate(payload).model_dump(exclude_unset=True)["effects"] == {"exposure": .8}
    assert state.production.edit_records.list_edit_operations(state.workspace_id, state.task.id) == []


@pytest.mark.parametrize("audio", [True, False])
def test_queued_fine_edit_keeps_sparse_dto_and_real_target_refs(fine_state, monkeypatch, audio):
    state = fine_state
    post = state.client.post
    runtime = _granted_domain_preview_adapter(state, monkeypatch)
    action = audio_action() if audio else {"operation_type": "AdjustVisualEffects", "clip_ids": [state.clip.id], "effects": {"exposure": .8}}
    try:
        response = post(state.base_url + "/edits/exact/preview", json=bound(state, **action))
        assert response.status_code == 202, response.text
        receipt = response.json()
        assert receipt["target_refs"] == ["audio:fine-music-clip" if audio else f"clip:{state.clip.id}"]
        saved = state.production.execution_records.get_task_event(state.workspace_id, f"event_{receipt['job_id']}_start").payload
        prepared_action = action if audio else {**action,
            "base_version_id": "fine-original-version", "clip_id": state.clip.id}
        assert saved["arguments"]["payload"] == prepared_action
        assert saved["arguments"]["_typed_source"]["action"] == action
        jobs = state.production.job_records.list_job_runs(state.workspace_id, state.task.id)
        assert [job for job in jobs if job.id != receipt["job_id"]] == state.initial_jobs
        assert [job.id for job in jobs if job.id == receipt["job_id"]] == [receipt["job_id"]]
    finally:
        runtime.scheduler.close()


def test_exact_mix_resources_use_existing_audio_class_and_fixed_sources(fine_state, monkeypatch):
    state = fine_state
    configure_synthetic_media_budgets(monkeypatch, main)
    payload, source = main._prepare_exact_edit_request(state.task.id, state.request,
        CreationTaskExactEditRequest.model_validate(bound(state, **audio_action())))
    actor = main._require_permit_actor(state.request, state.workspace_id)
    facts, resources = main._task_media_facts(state.workspace_id, state.task.id, "exact_edit_preview",
        {"payload": payload.model_dump(mode="json", exclude_unset=True), "_typed_source": source, "_media_kind": "audio_probe"}, actor)
    assert resources["kind"] == "task_audio" and resources["execution_mode"] == "cpu_ffmpeg"
    assert resources["input_count"] == 2 and resources["inputs"][0]["uses"] == 2
    assert resources["output_duration_limit_seconds"] == state.plan.duration_seconds
    assert facts["base_version_id"] == source["expected_timeline_version_id"] and facts["files"]


def test_color_patch_preserves_existing_cut_effect_clock_until_fade_is_changed(fine_state):
    clip = replace(fine_state.plan.clips[1], fade_envelope_duration_frames=240,
        fade_envelope_offset_frames=6, fade_envelope_rate=2)
    changed = main.with_visual_effects(clip, {"saturation": .5})
    assert (changed.fade_envelope_duration_frames, changed.fade_envelope_offset_frames, changed.fade_envelope_rate) == (240, 6, 2)
    assert changed.visual_effects["fade_out_seconds"] == clip.visual_effects["fade_out_seconds"]
    fade = main.with_visual_effects(clip, {"fade_out_seconds": .1})
    assert (fade.fade_envelope_duration_frames, fade.fade_envelope_offset_frames, fade.fade_envelope_rate) == (None, 0, 1)


def test_nonzero_face_effect_is_explicitly_unavailable_before_media_submission(fine_state):
    state = fine_state
    jobs = state.production.job_records.list_job_runs(state.workspace_id, state.task.id)
    response = state.client.post(state.base_url + "/edits/exact/preview", json=bound(state,
        operation_type="AdjustVisualEffects", clip_ids=[state.clip.id], effects={"beauty_strength": .2}))
    assert response.status_code == 422 and "受许可执行路径" in response.text
    assert state.production.job_records.list_job_runs(state.workspace_id, state.task.id) == jobs


def test_local_gain_command_only_updates_music_track(fine_state, monkeypatch):
    from app.conversation_repository import ConversationRepository

    state = fine_state
    repo = ConversationRepository(state.production.database_path)
    monkeypatch.setattr(main, "conversation_repo", repo)
    monkeypatch.setattr(main, "_goal_continuation_service", None)
    monkeypatch.setattr(main, "_wake_assistant_continuations", lambda: None)
    monkeypatch.setattr(main, "run_task_turn", lambda *a, **kw: pytest.fail("unexpected model invocation"))
    chat = repo.create(state.workspace_id, state.member.member_id, 'task', state.task.id)
    msg = '把背景音乐音量降低 3 分贝，原声不变。'
    draft = repo.save_draft(chat['id'], state.workspace_id, state.member.member_id, msg, 0)
    request = bound(state)
    payload = dict(conversation_id=chat['id'], message=msg, expected_draft_version=draft['draft_version'],
        expected_reference_version=0, client_request_id=request.pop('request_id'), **request, context_stage='montage')
    response = state.client.post(state.base_url + '/assistant/turn', json=payload)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['provider'] == 'local'
    saved = repo.get_turn(result['turn_id'])['result']['completed_local_edit']
    assert saved['target_id'] == 'fine-music' and saved['gain_before_db'] == -3 and saved['gain_after_db'] == -6
    assert repo.get_task_goal(result['turn_id']) is None
    assert state.production.job_records.list_job_runs(state.workspace_id, state.task.id) == state.initial_jobs


@pytest.fixture
def fine_audio_turn(fine_state, monkeypatch):
    from app.conversation_repository import ConversationRepository

    state = fine_state
    repo = ConversationRepository(state.production.database_path)
    monkeypatch.setattr(main, 'conversation_repo', repo)
    monkeypatch.setattr(main, '_goal_continuation_service', None)
    monkeypatch.setattr(main, '_wake_assistant_continuations', lambda: None)

    def unexpected_model(*args, **kwargs):
        pytest.fail('A fixed track edit must not resolve or invoke a model')

    monkeypatch.setattr(main, 'resolve_llm_connection', unexpected_model)
    monkeypatch.setattr(main, 'run_task_turn', unexpected_model)
    chat_id = repo.create(state.workspace_id, state.member.member_id, 'task', state.task.id)['id']
    url = state.base_url + '/assistant/turn'

    def submit(message, *, local_only=False):
        current = repo.get(chat_id, state.workspace_id, state.member.member_id)
        draft = repo.save_draft(chat_id, state.workspace_id, state.member.member_id, message, current['draft_version'])
        request = bound(state)
        payload = dict(conversation_id=chat_id, message=message, expected_draft_version=draft['draft_version'],
            expected_reference_version=0, client_request_id=request.pop('request_id'), **request,
            context_stage='montage', local_only=local_only)
        return state.client.post(url, json=payload), payload

    return state, repo, chat_id, submit


def test_fixed_audio_turn_preserves_other_edits_and_replays(fine_audio_turn):
    state, repo, _, submit = fine_audio_turn
    task_key = state.workspace_id, state.task.id
    store = state.production.agent_run_records
    operations_before = state.production.edit_records.list_edit_operations(*task_key)
    versions_before = state.production.timeline_records.list_timeline_versions(*task_key)
    timeline = deepcopy(state.before['montage']['audio_timeline'])
    original = next(track for track in timeline['tracks'] if track['role'] == 'original')
    for index, (message, track_id, patch) in enumerate([
        ('把背景音乐音轨的音量降到 −8 dB。', 'fine-music', {'gain_db': -8}),
        ('静音原声音轨', original['id'], {'muted': True}),
        ('取消原声静音', original['id'], {'muted': False}),
        ('请锁定音乐音轨', 'fine-music', {'locked': True}),
        ('把音乐音轨解锁', 'fine-music', {'locked': False}),
    ], start=1):
        response, payload = submit(message)
        assert response.status_code == 200, response.text
        result = response.json()
        assert result['provider'] == 'local' and result['timeline_action'] == 'apply'
        turn_id = result['turn_id']
        saved = repo.get_turn(turn_id)['result']['completed_local_edit']
        assert saved['action'] == audio_action(action='track', target=track_id, values=patch)
        assert repo.get_task_goal(turn_id) is None
        run = store.find_agent_run_by_idempotency_key(f'assistant-turn:{turn_id}')
        assert run.state == 'succeeded'
        assert not any(event.event_type.startswith('model.') for event in store.list_events(state.workspace_id, run.id))
        assert state.client.post(state.base_url + '/assistant/turn', json=payload).json() == result

        next(track for track in timeline['tracks'] if track['id'] == track_id).update(patch)
        after = state.client.get(state.base_url).json()
        assert after['montage']['audio_timeline'] == timeline
        assert after['montage']['clips'] == state.before['montage']['clips']
        assert after['task']['current_timeline_version_id'] == saved['result_version_id']
        assert len(state.production.edit_records.list_edit_operations(*task_key)) == len(operations_before) + index
        assert len(state.production.timeline_records.list_timeline_versions(*task_key)) == len(versions_before) + index

    response, _ = submit('把背景音乐音量设为 -8 dB')
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['provider'] == 'local'
    assert repo.get_turn(result['turn_id'])['result']['local_unchanged']['timeline_version_id'] == saved['result_version_id']
    assert len(state.production.edit_records.list_edit_operations(*task_key)) == len(operations_before) + index
    assert len(state.production.timeline_records.list_timeline_versions(*task_key)) == len(versions_before) + index
    assert state.production.job_records.list_job_runs(*task_key) == state.initial_jobs


def test_fixed_audio_turn_keeps_draft_on_invalid_or_compound_input(fine_audio_turn):
    state, repo, chat_id, submit = fine_audio_turn
    task_key = state.workspace_id, state.task.id
    operations = state.production.edit_records.list_edit_operations(*task_key)
    versions = state.production.timeline_records.list_timeline_versions(*task_key)
    for message, error in [
        ('把音乐音量设为 +13dB', 'local_edit_invalid_parameters'),
        ('把音乐音量降低到 0 分贝', 'local_edit_invalid_parameters'),
        ('把音乐音量提高到 -8 分贝', 'local_edit_invalid_parameters'),
        ('把音乐静音，再把原声静音', 'local_edit_not_resolved'),
        ('把音轨静音', 'local_edit_not_resolved'),
    ]:
        response, payload = submit(message, local_only=True)
        assert response.status_code == 422, response.text
        detail = response.json()['detail']
        assert detail['error'] == error and detail['submission_effect'] == 'not_submitted'
        draft = repo.get(chat_id, state.workspace_id, state.member.member_id)
        assert draft['draft_text'] == message and draft['draft_version'] == payload['expected_draft_version']

    assert repo.list_turns(chat_id) == []
    assert state.production.timeline_records.list_timeline_versions(*task_key) == versions
    assert state.production.edit_records.list_edit_operations(*task_key) == operations
    assert state.production.job_records.list_job_runs(*task_key) == state.initial_jobs


def test_fixed_audio_compiler_distinguishes_duplicate_and_missing_roles(fine_state):
    from app.creation.editing.fixed_audio import compile_fixed_audio
    from app.creation.editing.picture import EditConflict

    montage = creation_task_montage_plan_to_payload(fine_state.plan)
    assert compile_fixed_audio('把背景音乐降低6分贝', montage) is None
    tracks = montage['audio_timeline']['tracks']
    music = next(track for track in tracks if track['id'] == 'fine-music')
    tracks.append({**music, 'id': 'another-music', 'clips': []})
    assert compile_fixed_audio('把音乐音轨静音', montage) is None

    plan = replace(fine_state.plan, script_id='script', audio_timeline=fine_state.plan.audio_timeline.model_copy(
        update={'tracks': [t for t in fine_state.plan.audio_timeline.tracks if t.role != 'music']}))
    with pytest.raises(EditConflict):
        compile_fixed_audio('把音乐音轨静音', creation_task_montage_plan_to_payload(plan))


def test_exact_picture_speed_and_linked_multiplier_have_distinct_clock_effects(linked_speed_http_state, monkeypatch):
    state = linked_speed_http_state
    scope = state.task.workspace_id, state.task.id
    repo = state.repo
    exact = state.url + '/edits/exact'
    initial = repo.get_creation_task_montage_plan(*scope)
    initial_jobs = repo.job_records.list_job_runs(*scope)

    def forbidden(*args, **kwargs):
        pytest.fail('exact draft speed changes cannot start a media runtime or a model turn')

    monkeypatch.setattr(main, '_creation_runtime', forbidden)
    monkeypatch.setattr(main, 'run_task_turn', forbidden)

    def request(operation, rate, version):
        return {'operation_type': operation, 'clip_id': 'clip', 'playback_rate': rate,
                'request_id': str(uuid4()), 'expected_timeline_version_id': version.id,
                'expected_timeline_sequence': version.sequence}

    picture = state.client.post(exact, json=request('ChangeClipSpeed', .5, state.base))
    assert picture.status_code == 200, picture.text
    picture_id = picture.json()['operation']['result_version_id']
    picture_version = repo.timeline_records.get_timeline_version(scope[0], picture_id)
    slowed = picture_version.snapshot['montage']
    assert (slowed['clips'][0]['source_end_seconds'], slowed['clips'][0]['timeline_end_seconds']) == (1, 2)
    assert slowed['clips'][1:] == initial['clips'][1:]
    assert slowed['duration_seconds'] == initial['duration_seconds']
    assert slowed['audio_timeline'] == initial['audio_timeline']
    assert repo.job_records.list_job_runs(*scope) == initial_jobs

    payload = request('ChangeLinkedSpeed', 2, picture_version)
    linked = state.client.post(exact, json=payload)
    assert linked.status_code == 200, linked.text
    linked_id = linked.json()['operation']['result_version_id']
    linked_version = repo.timeline_records.get_timeline_version(scope[0], linked_id)
    assert linked_version.parent_version_id == picture_id
    montage = linked_version.snapshot['montage']
    assert (montage['clips'][0]['source_end_seconds'], montage['clips'][0]['timeline_end_seconds']) == (1, 1)
    assert (montage['clips'][1]['timeline_start_seconds'], montage['duration_seconds']) == (1, 3)
    track, = repo.subtitle_records.list_subtitle_tracks(*scope, timeline_version_id=linked_id)
    assert [(cue.start_seconds, cue.end_seconds) for cue in track.cues] == [(0, 1), (1, 3)]
    assert montage['audio_timeline']['tracks'][0]['clips'][0]['playback_rate'] == 2
    saved_jobs = repo.job_records.list_job_runs(*scope)
    subtitle_job, = [job for job in saved_jobs if job not in initial_jobs]
    assert (subtitle_job.kind, subtitle_job.status) == ('subtitle_retime', 'succeeded')
    assert subtitle_job.output_refs and all(ref.endswith('.srt') for ref in subtitle_job.output_refs)
    assert state.client.post(exact, json=payload).json()['operation'] == linked.json()['operation']
    assert len(repo.edit_records.list_edit_operations(*scope)) == 2
    assert repo.task_records.get_creation_task(*scope).current_timeline_version_id == linked_id
    assert repo.job_records.list_job_runs(*scope) == saved_jobs


@pytest.mark.parametrize(('operation', 'bounds', 'subtitle_times'), [
    ('InsertClipAtPlayhead', {}, [(0, 1), (2, 3), (3, 5)]),
    ('OverwriteClipAtPlayhead', {'overwrite_end_seconds': 2}, [(0, 1), (2, 4)]),
])
def test_exact_playhead_save_keeps_a_valid_retimed_subtitle_track(linked_speed_http_state, operation, bounds, subtitle_times):
    state = linked_speed_http_state
    scope = state.task.workspace_id, state.task.id
    # The original audio here is an adopted workspace track, with no generated narration to restore.
    snapshot = {key: value for key, value in state.base.snapshot.items() if key != 'narration_cache_key'}
    original = clone_subtitle_track(state.track, timeline_version_id='playhead-base')
    assert original.status == 'valid' and original.artifact_ref and original.transform_id
    waiting_track = replace(original, id='waiting-en', language='en-US', source_language='zh-CN',
                            generation_method='translation', status='unavailable', artifact_ref=None, transform_id=None,
                            failure_reason='配音已修改', impact='旧翻译尚未复核', repair_action='请检查英文字幕')
    baseline = replace(state.base, id=original.timeline_version_id, parent_version_id=state.base.id,
        sequence=state.base.sequence + 1, snapshot={**snapshot, 'subtitle_track_ids': [original.id, waiting_track.id]})
    state.repo.timeline_records.create_timeline_version(baseline)
    state.repo.subtitle_records.create_subtitle_track(original)
    state.repo.subtitle_records.create_subtitle_track(waiting_track)
    exact = state.url + '/edits/exact'
    payload = {
        'operation_type': operation, 'request_id': str(uuid4()),
        'expected_timeline_version_id': baseline.id, 'expected_timeline_sequence': baseline.sequence,
        'asset_id': state.asset.id, 'segment_id': state.asset.segments[0].id,
        'source_start_seconds': 2, 'source_end_seconds': 3, 'playhead_seconds': 1, **bounds,
    }
    response = state.client.post(exact, json=payload)
    current = state.repo.task_records.get_creation_task(*scope).current_timeline_version_id
    assert response.status_code == 200, (response.text, current, baseline.id)
    saved = response.json()['operation']
    version_id = saved['result_version_id']
    assert current == version_id
    tracks = {track.language: track for track in state.repo.subtitle_records.list_subtitle_tracks(*scope, timeline_version_id=version_id)}
    track = tracks['zh-CN']
    unavailable = tracks['en-US']
    assert track.status == 'valid' and track.artifact_ref and track.transform_id
    assert (unavailable.status, unavailable.artifact_ref, unavailable.transform_id) == ('unavailable', None, None)
    assert track.artifact_ref != original.artifact_ref
    assert [(cue.start_seconds, cue.end_seconds) for cue in track.cues] == subtitle_times
    transform = state.repo.lineage_records.get_transform_run(scope[0], track.transform_id)
    assert transform.transform_type == 'subtitle_retime' and transform.status == 'succeeded'
    assert transform.parameters == {'language': track.language, 'operation': operation}
    assert transform.output_refs == [track.artifact_ref]
    srt = state.store.resolve_file(track.artifact_ref).read_text(encoding='utf-8')
    assert [line for line in srt.splitlines() if ' --> ' in line] == [
        f'00:00:{start:02d},000 --> 00:00:{end:02d},000' for start, end in subtitle_times
    ]

    undo = state.client.post(state.url + '/timeline/undo', json={'request_id': str(uuid4())})
    assert undo.status_code == 200, undo.text
    undo_id = undo.json()['operation']['result_version_id']
    restored = next(track for track in state.repo.subtitle_records.list_subtitle_tracks(*scope, timeline_version_id=undo_id)
                    if track.language == 'zh-CN')
    assert restored.cues == original.cues
    assert (restored.artifact_ref, restored.transform_id) == (original.artifact_ref, original.transform_id)

    jobs = state.repo.job_records.list_job_runs(*scope)
    replay = state.client.post(exact, json=payload)
    assert replay.status_code == 200 and replay.json()['operation'] == saved
    assert state.repo.task_records.get_creation_task(*scope).current_timeline_version_id == undo_id
    assert state.repo.job_records.list_job_runs(*scope) == jobs


@pytest.fixture
def timeline_assistant_turn(linked_speed_http_state, monkeypatch):
    from dataclasses import asdict
    import json

    from app.creation.script_contracts import CreationTaskScript, CreationTaskScriptSection
    from app.conversation_repository import ConversationRepository
    from script_seed_fixtures import script_seed_payload

    state = linked_speed_http_state
    member = state.member.member_id
    workspace = state.task.workspace_id
    script = CreationTaskScript(state.plan.script_id, workspace, state.task.id, 'fixture-run', 'fixture-topic',
        '既有文案', 'zh-CN', [CreationTaskScriptSection('section', '开头', '原字幕', '既有画面', ['fixture-evidence'])],
        selection_status='confirmed')
    with state.repo._connect() as connection:
        connection.execute('BEGIN')
        connection.execute('INSERT INTO creation_task_scripts(id,workspace_id,task_id,run_id,payload,updated_at) VALUES(?,?,?,?,?,?)',
            (script.id, workspace, state.task.id, script.run_id, script_seed_payload(state.repo, connection, script),
             script.updated_at.isoformat()))
        connection.execute('UPDATE creation_tasks SET payload=? WHERE id=?',
            (json.dumps(asdict(replace(state.task, confirmed_script_id=script.id)), default=str), state.task.id))
    conversations = ConversationRepository(state.repo.database_path)
    monkeypatch.setattr(main, 'conversation_repo', conversations)
    monkeypatch.setattr(main, '_goal_continuation_service', None)
    monkeypatch.setattr(main, '_wake_assistant_continuations', lambda: None)

    def forbidden(*args, **kwargs):
        pytest.fail('a complete timeline edit must not start a model turn or a media runtime')

    monkeypatch.setattr(main, 'resolve_llm_connection', forbidden)
    monkeypatch.setattr(main, 'run_task_turn', forbidden)
    monkeypatch.setattr(main, '_creation_runtime', forbidden)
    chat = conversations.create(workspace, member, 'task', state.task.id)

    def submit(message):
        draft = conversations.get(chat['id'], workspace, member)
        draft = conversations.save_draft(chat['id'], workspace, member, message, draft['draft_version'])
        version_id = state.repo.task_records.get_creation_task(workspace, state.task.id).current_timeline_version_id
        version = state.repo.timeline_records.get_timeline_version(workspace, version_id)
        payload = {'conversation_id': chat['id'], 'client_request_id': str(uuid4()), 'message': message,
                   'expected_draft_version': draft['draft_version'], 'expected_reference_version': 0,
                   'expected_timeline_version_id': version.id, 'expected_timeline_sequence': version.sequence,
                   'context_stage': 'montage', 'local_only': True}
        return state.client.post(state.url + '/assistant/turn', json=payload), payload

    return state, conversations, submit


@pytest.mark.parametrize(('operation', 'message', 'duration', 'shot_count'), [
    ('EditVideoTrack', '锁定第2条视频轨', 4, 2),
    ('RemoveTimelineRanges', '联动删除成片从1秒到1.5秒', 3.5, 3),
    ('AdjustVisualEffects', '第1个镜头的曝光设为-0.5 EV', 4, 2),
    ('ReplaceClip', '用第2个镜头已采用的素材替换第1个镜头', 4, 2),
    ('SplitClip', '第1个镜头在成片第1秒切开', 4, 3),
    ('DeleteClip', '确认删除第1个镜头及该时段的声音和字幕', 2, 1),
    ('DuplicateClip', '复制第1个镜头及该时段的声音和字幕', 6, 3),
    ('InsertClip', '在第1个镜头后插入第2个镜头已采用的素材', 6, 3),
    ('InsertClipAtPlayhead', '在成片第1秒插入第2个镜头已采用的素材', 6, 4),
    ('OverwriteClipAtPlayhead', '用第2个镜头已采用的素材覆盖成片第1秒到第3秒', 4, 3),
    ('ChangeLinkedSpeed', '第1个镜头连同声音和字幕按当前速度再变速2倍', 3, 2),
])
def test_timeline_assistant_turn_commits_one_version_and_replays(timeline_assistant_turn, operation, message, duration, shot_count):
    state, conversations, submit = timeline_assistant_turn
    scope = state.task.workspace_id, state.task.id
    if operation == 'InsertClip':
        # Anchor insertion takes the complete remainder of the registered segment.
        segment, = state.neighbour.segments
        state.repo._save_asset(replace(state.neighbour, segments=[replace(segment, end_seconds=2)]))

    response, payload = submit(message)
    assert response.status_code == 200, (operation, response.text)
    result = response.json()
    assert result['provider'] == 'local' and result['timeline_action'] == 'apply'
    proof = conversations.get_turn(result['turn_id'])['result']['completed_local_edit']
    assert proof['action']['operation_type'] == operation
    assert proof['base_version_id'] == state.base.id
    assert conversations.get_task_goal(result['turn_id']) is None
    head = state.repo.task_records.get_creation_task(*scope).current_timeline_version_id
    version = state.repo.timeline_records.get_timeline_version(scope[0], head)
    assert (version.id, version.parent_version_id, version.sequence) == (
        proof['result_version_id'], state.base.id, state.base.sequence + 1)
    montage = version.snapshot['montage']
    assert (montage['duration_seconds'], len(montage['clips'])) == (duration, shot_count)
    if operation in {'ReplaceClip', 'InsertClip', 'InsertClipAtPlayhead', 'OverwriteClipAtPlayhead'}:
        expected_start = {'ReplaceClip': 0, 'InsertClip': 2, 'InsertClipAtPlayhead': 1, 'OverwriteClipAtPlayhead': 1}[operation]
        assert any(clip['asset_id'] == state.neighbour.id and clip['timeline_start_seconds'] == expected_start
                   and clip['source_start_seconds'] == 0 and clip['source_end_seconds'] == 2 for clip in montage['clips'])
    if operation == 'SplitClip':
        assert montage['clips'][0]['timeline_end_seconds'] == montage['clips'][1]['timeline_start_seconds'] == 1
    if operation == 'ChangeLinkedSpeed':
        assert montage['audio_timeline']['tracks'][0]['clips'][0]['playback_rate'] == 2
    if operation == 'EditVideoTrack':
        assert montage['video_tracks'][1]['locked'] is True
    if operation == 'AdjustVisualEffects':
        assert montage['clips'][0]['visual_effects']['exposure'] == -.5
    if operation == 'DeleteClip':
        assert [clip['id'] for clip in montage['clips']] == ['neighbour-clip']

    jobs = state.repo.job_records.list_job_runs(*scope)
    operations = state.repo.edit_records.list_edit_operations(*scope)
    assert len(operations) == 1 and operations[0].id == proof['operation_id']
    if operation == 'ReplaceClip':
        state.repo.material_assets.update_segment(scope[0], state.neighbour.id, state.neighbour.segments[0].id,
                                                  transcript='修改保存后的素材说明')
    assert state.client.post(state.url + '/assistant/turn', json=payload).json() == result
    assert state.repo.job_records.list_job_runs(*scope) == jobs
    assert state.repo.edit_records.list_edit_operations(*scope) == operations


def test_timeline_assistant_turn_keeps_linked_deletion_pending_without_confirmation(timeline_assistant_turn):
    state, _, submit = timeline_assistant_turn
    scope = state.task.workspace_id, state.task.id
    response, payload = submit('删除第1个镜头及该时段的声音和字幕')
    assert response.status_code == 200, response.text
    value = response.json()
    proposal = value['edit_preview']['proposal']
    assert value['provider'] == 'local' and proposal['status'] == 'proposed'
    assert proposal['operation']['operation_type'] == 'DeleteClip'
    assert state.client.post(state.url + '/assistant/turn', json=payload).json() == value
    assert state.repo.task_records.get_creation_task(*scope).current_timeline_version_id == state.base.id
    assert state.repo.edit_records.list_edit_operations(*scope) == []
    run = state.repo.agent_run_records.find_agent_run_by_idempotency_key(f"assistant-turn:{value['turn_id']}")
    assert run.state == 'needs_confirmation' and run.finished_at is None
    assert run.current_timeline_version_id == state.base.id


def test_completed_render_job_cannot_finish_run_without_a_verified_output(timeline_assistant_turn):
    from app.agent_runs.runtime import AgentRunRuntimeBridge
    from app.creation.contracts import JobRun

    state, conversations, _ = timeline_assistant_turn
    workspace, task_id, member = state.task.workspace_id, state.task.id, state.member.member_id
    chat = conversations.create(workspace, member, 'task', task_id)
    message = '请生成成片'
    conversations.save_draft(chat['id'], workspace, member, message, 0)
    turn, _ = conversations.create_turn_idempotent(chat['id'], workspace, member, message, str(uuid4()), 1,
        request_context={'kind':'task', 'task_id':task_id, 'target_snapshot':{'timeline_version_id':state.base.id}})
    bridge = AgentRunRuntimeBridge(state.repo.agent_run_records, workspace_id=workspace, turn_id=turn['id'],
        message=message, kind='creation', conversation_id=chat['id'], creation_task_id=task_id, caller_user_id=member,
        initial_timeline_version_id=state.base.id)
    bridge.ensure_started()
    jobs = state.repo.job_records
    job = jobs.create_job_run(JobRun('job-output-check', workspace, task_id, 'creation_task_execution',
                                    'job-output-check', 'output-check-input'))
    jobs.claim_job_run(workspace, job.id)
    jobs.finish_job_run(workspace, job.id, status='succeeded')
    conversations.append_event(turn['id'], {'type':'business_result','task_id':task_id,'phase':'execution',
        'status':'succeeded','job_id':job.id,'result_version_id':state.base.id,'video_ready':True})
    conversations.finish_turn(turn['id'], 'completed', result={'kind':'task_turn',
        'goal_business_actions':[{'kind':'execution_status','id':job.id}],
        'response':{'execution_status':{'job':{'id':job.id},'video_ready':True}}})
    finalized = main._finalize_agent_run_for_turn(turn['id'])
    assert finalized.state == 'running' and finalized.sub_reason == 'verifying_output'
    assert finalized.output_refs == [] and finalized.finished_at is None
    assert not any(event.event_type == 'run.succeeded' for event in state.repo.agent_run_records.list_events(workspace, finalized.id))


def test_timeline_assistant_turn_refuses_unadopted_segment_tail(timeline_assistant_turn):
    state, conversations, submit = timeline_assistant_turn
    scope = state.task.workspace_id, state.task.id
    message = '在第1个镜头后插入第2个镜头已采用的素材'
    response, payload = submit(message)
    assert response.status_code == 422, response.text
    detail = response.json()['detail']
    assert detail['error'] == 'local_edit_invalid_parameters' and detail['submission_effect'] == 'not_submitted'
    assert conversations.get(payload['conversation_id'], scope[0], state.member.member_id)['draft_text'] == message
    assert state.repo.task_records.get_creation_task(*scope).current_timeline_version_id == state.base.id
    assert state.repo.edit_records.list_edit_operations(*scope) == []
