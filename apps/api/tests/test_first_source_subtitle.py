from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
import json
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.artifact_store import ArtifactStore
from app.auth import SupabaseAuthContext
from app.config import Settings
from app.conversation_repository import ConversationRepository
from app.creation.editing.metadata_use_case import MetadataEditUseCase
from test_source_task_use_case import source_case as source_case  # noqa: F401


@pytest.fixture
def subtitle_http(source_case, tmp_path, monkeypatch):
    case = source_case
    settings = Settings(database_path=str(case.repo.database_path),
        video_inbox_path=str(case.path.parent), video_output_path=str(tmp_path / 'output'),
        temporary_root_path=str(tmp_path / 'temp'), supabase_url=None, supabase_publishable_key=None)
    store = ArtifactStore(tmp_path / 'output')
    monkeypatch.setattr(main, 'settings', settings)
    monkeypatch.setattr(main, 'production_repo', case.repo)
    monkeypatch.setattr(main, 'auth_context', SupabaseAuthContext(settings))
    monkeypatch.setattr(main, 'artifact_store', store)
    monkeypatch.setattr(main, 'local_members_service', case.members)
    monkeypatch.setattr(main, 'conversation_repo', ConversationRepository(case.repo.database_path))
    monkeypatch.setattr(main, '_creation_runtime',
        lambda: pytest.fail('manual subtitle metadata must not start device execution'))
    with case.repo._connect() as connection:
        token = connection.execute('SELECT token FROM local_members WHERE member_id=?',
            (case.actor.member_id,)).fetchone()[0]
    return case, TestClient(main.app, headers={'X-Local-Member-Token': token}), store


def create_source(case, client, *, preserve_audio=True):
    payload = {**asdict(case.command), 'request_id': str(uuid4()),
        'expected_asset_updated_at': case.command.expected_asset_updated_at.isoformat(),
        'preserve_audio': preserve_audio}
    response = client.post('/api/source-tasks', json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def binding(version_id, sequence):
    return {'request_id': str(uuid4()), 'expected_timeline_version_id': version_id,
        'expected_timeline_sequence': sequence}


def first_cue(version_id, sequence=1):
    return {**binding(version_id, sequence), 'operation_type': 'AddFirstSubtitleCue',
        'text': 'Original audio', 'start_seconds': .25, 'end_seconds': 1.25, 'language': 'en-US'}


@pytest.mark.parametrize('preserve_audio', [True, False])
def test_first_cue_http_concurrent_save_replay_undo_redo_and_add_again(subtitle_http, monkeypatch, preserve_audio):
    case, client, store = subtitle_http
    created = create_source(case, client, preserve_audio=preserve_audio)
    task_id, starting_id = created['task_id'], created['timeline_version_id']
    base = f'/api/creation-tasks/{task_id}'
    versions = case.repo.timeline_records
    subtitles = case.repo.subtitle_records
    original = versions.get_timeline_version('local', starting_id)
    assert original.snapshot['subtitle_track_ids'] == []
    command = first_cue(starting_id)

    persist = MetadataEditUseCase.persist_montage_edit
    adoption_ready = Barrier(2, timeout=10)

    def persist_after_both_validate(self, **kwargs):
        adoption_ready.wait()
        return persist(self, **kwargs)

    with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=2) as pool:
        patch.setattr(MetadataEditUseCase, 'persist_montage_edit', persist_after_both_validate)
        success, competing = sorted(pool.map(lambda payload: client.post(base + '/edits/exact', json=payload),
            [command, {**command, 'request_id': str(uuid4()), 'text': 'Competing cue'}]),
            key=lambda response: response.status_code)
    assert success.status_code == 200, success.text
    assert competing.status_code == 409, competing.text
    competing_detail = competing.json()['detail']
    assert competing_detail['error'] == 'first_subtitle_rejected'
    assert competing_detail['submission_effect'] == 'not_submitted'
    competing_id = json.loads(competing.request.content)['request_id']
    competing_receipt = client.get(f"{base}/assistant/edit-requests/{competing_id}?phase=apply")
    assert competing_receipt.json()['result'] == {'detail': competing_detail}
    operation = success.json()['operation']
    assert operation['operation_type'] == 'AddFirstSubtitleCue'
    saved = versions.get_timeline_version('local', operation['result_version_id'])
    assert (saved.sequence, saved.parent_version_id) == (2, starting_id)
    track, = subtitles.list_subtitle_tracks('local', task_id, timeline_version_id=saved.id)
    assert saved.snapshot['subtitle_track_ids'] == [track.id]
    assert track.language == 'en-US' and track.source_language is None
    cue, = track.cues
    assert cue.source_cue_id is None and (cue.start_seconds, cue.end_seconds) == (.25, 1.25)
    assert f'00:00:00,250 --> 00:00:01,250\n{cue.text}' in store.resolve_file(track.artifact_ref).read_text()
    for key in ('audio_timeline', 'cues', 'clips', 'duration_seconds', 'aspect_ratio'):
        assert saved.snapshot['montage'][key] == original.snapshot['montage'][key]
    winning_payload = json.loads(success.request.content)
    replay = client.post(base + '/edits/exact', json=winning_payload)
    assert replay.status_code == 200 and replay.json() == success.json()
    receipt = client.get(f"{base}/assistant/edit-requests/{winning_payload['request_id']}?phase=apply")
    assert receipt.json()['result'] == success.json()
    assert len(versions.list_timeline_versions('local', task_id)) == 2
    stale_payload = first_cue(starting_id)
    stale = client.post(base + '/edits/exact', json=stale_payload)
    assert stale.status_code == 409
    detail = stale.json()['detail']
    assert detail['error'] == 'first_subtitle_rejected' and detail['submission_effect'] == 'not_submitted'
    stale_receipt = client.get(f"{base}/assistant/edit-requests/{stale_payload['request_id']}?phase=apply")
    assert stale_receipt.json()['result'] == {'detail': detail}
    assert client.post(base + '/edits/exact', json=first_cue(saved.id, 2)).status_code == 409

    def restore(action, version, sequence):
        result = client.post(base + f'/timeline/{action}', json=binding(version, sequence))
        assert result.status_code == 200, result.text
        return versions.get_timeline_version('local', result.json()['operation']['result_version_id'])

    undone = restore('undo', saved.id, 2)
    assert undone.snapshot['subtitle_track_ids'] == []
    assert undone.snapshot['montage']['audio_timeline'] == original.snapshot['montage']['audio_timeline']
    redone = restore('redo', undone.id, 3)
    redone_track, = subtitles.list_subtitle_tracks('local', task_id, timeline_version_id=redone.id)
    assert redone_track.cues == track.cues
    empty_again = restore('undo', redone.id, 4)
    added_again = client.post(base + '/edits/exact', json=first_cue(empty_again.id, 5))
    assert added_again.status_code == 200, added_again.text
    assert versions.get_timeline_version('local', starting_id) == original
    assert versions.get_timeline_version('local', saved.id) == saved
    assert client.post(base + '/edits/exact', json=winning_payload).json() == success.json()


def test_first_cue_http_rejects_invalid_range_and_non_owner(subtitle_http):
    case, client, _store = subtitle_http
    created = create_source(case, client)
    task_id, starting_id = created['task_id'], created['timeline_version_id']
    url = f'/api/creation-tasks/{task_id}/edits/exact'
    for change in ({'end_seconds': 12}, {'end_seconds': .25}, {'text': ' '}, {'language': 'fr-FR'}):
        rejected = client.post(url, json={**first_cue(starting_id), **change})
        assert rejected.status_code == 422, rejected.text
    other = case.members.add_member('another editor')
    with case.repo._connect() as connection:
        token = connection.execute('SELECT token FROM local_members WHERE member_id=?',
            (other.member_id,)).fetchone()[0]
    rejected = client.post(url, json=first_cue(starting_id), headers={'X-Local-Member-Token': token})
    assert rejected.status_code in (403, 404), rejected.text
    muted = create_source(case, client, preserve_audio=False)
    rejected = client.post(f"/api/creation-tasks/{muted['task_id']}/edits/exact",
        json=first_cue(muted['timeline_version_id']), headers={'X-Local-Member-Token': token})
    assert rejected.status_code in (403, 404), rejected.text
    for task in (task_id, muted['task_id']):
        assert len(case.repo.timeline_records.list_timeline_versions('local', task)) == 1
        assert not case.repo.edit_records.list_edit_operations('local', task)
    with case.repo._connect() as connection:
        assert connection.execute('SELECT count(*) FROM subtitle_tracks').fetchone()[0] == 0
        assert connection.execute('SELECT count(*) FROM job_runs').fetchone()[0] == 0


def test_silent_subtitle_timing_preserves_prior_text_and_undoes_only_original_timing(subtitle_http):
    case, client, _store = subtitle_http
    asset = case.repo._save_asset(replace(case.asset, duration_seconds=20))
    case.command = replace(case.command, expected_asset_updated_at=asset.updated_at, source_end_seconds=20)
    created = create_source(case, client, preserve_audio=False)
    task_id = created['task_id']
    base = f'/api/creation-tasks/{task_id}'
    edit_url = base + '/edits/exact'

    def read():
        response = client.get(base)
        assert response.status_code == 200, response.text
        return response.json()

    def edit(operation, **fields):
        task = read()['task']
        return {**binding(task['current_timeline_version_id'], task['timeline_sequence']),
                'operation_type': operation, **fields}

    first = edit('AddFirstSubtitleCue', text='甲乙丙', start_seconds=.4, end_seconds=19.2, language='zh-CN')
    assert client.post(edit_url, json=first).status_code == 200
    for cue_index, split_time in [(0, 5.5), (1, 12)]:
        track, = read()['subtitle_tracks']
        split = edit('SplitSubtitleCue', track_id=track['id'], cue_id=track['cues'][cue_index]['id'],
                     split_offset=1, split_time_seconds=split_time)
        response = client.post(edit_url, json=split)
        assert response.status_code == 200, response.text

    before = read()
    (initial_track,) = before['subtitle_tracks']
    second_id = initial_track['cues'][1]['id']
    text_update = edit('UpdateSubtitleCue', cue_id=second_id, text='读取客户名单，为每位客户生成一份合同。')
    text_saved = client.post(edit_url, json=text_update)
    assert text_saved.status_code == 200, text_saved.text
    after_text = read()
    (text_track,) = after_text['subtitle_tracks']
    second, third = text_track['cues'][1:]
    assert second['text'] == text_update['text'] and second['end_seconds'] == 12
    assert third == initial_track['cues'][2]

    timing = edit('UpdateSubtitleCue', track_id=text_track['id'], cue_id=third['id'], end_seconds=19.6)
    for change, status in [({'track_id': initial_track['id']}, 404), ({'end_seconds': 20.2}, 422)]:
        refused = client.post(edit_url, json={**timing, **change, 'request_id': str(uuid4())})
        assert refused.status_code == status, refused.text
    no_track = {key: value for key, value in timing.items() if key != 'track_id'}
    refused = client.post(edit_url, json={**no_track, 'text': '误改文字', 'request_id': str(uuid4())})
    assert refused.status_code == 422, refused.text
    assert read()['task']['current_timeline_version_id'] == after_text['task']['current_timeline_version_id']

    saved = client.post(edit_url, json=timing)
    assert saved.status_code == 200, saved.text
    operation = saved.json()['operation']
    after_timing = read()
    (timing_track,) = after_timing['subtitle_tracks']
    assert timing_track['cues'] == [*text_track['cues'][:2], {**third, 'end_seconds': 19.6}]
    receipt = client.get(base + f"/assistant/edit-requests/{timing['request_id']}?phase=apply")
    assert receipt.status_code == 200 and receipt.json()['result']['operation'] == operation
    assert client.post(edit_url, json=timing).json()['operation'] == operation
    stale = client.post(edit_url, json={**timing, 'request_id': str(uuid4())})
    assert stale.status_code == 409, stale.text

    undo = {**binding(operation['result_version_id'], after_timing['task']['timeline_sequence']),
            'target_operation_id': operation['id']}
    undone = client.post(base + '/timeline/undo', json=undo)
    assert undone.status_code == 200, undone.text
    restored = read()
    (restored_track,) = restored['subtitle_tracks']
    assert restored_track['cues'] == text_track['cues']
    assert restored['task']['timeline_sequence'] == after_timing['task']['timeline_sequence'] + 1
    assert restored['montage']['audio_timeline'] == before['montage']['audio_timeline']


def test_move_caption_preserves_unspecified_style_and_describes_position(subtitle_http):
    case, client, _ = subtitle_http
    created = create_source(case, client)
    base = f"/api/creation-tasks/{created['task_id']}"
    first = {**first_cue(created['timeline_version_id']), 'language': 'zh-CN', 'text': '开场'}
    assert client.post(base + '/edits/exact', json=first).status_code == 200
    before = client.get(base).json()
    track, = before['subtitle_tracks']
    cue, = track['cues']
    command = {**binding(before['task']['current_timeline_version_id'], before['task']['timeline_sequence']),
               'operation_type': 'UpdateSubtitleCue', 'track_id': track['id'], 'cue_id': cue['id'],
               'style': {'position': 'top'}}
    saved = client.post(base + '/edits/exact', json=command)
    assert saved.status_code == 200, saved.text
    updated, = client.get(base).json()['subtitle_tracks']
    assert updated['style'] == {**track['style'], 'position': 'top'}
    assert updated['cues'] == [cue]
    proposal = case.repo.edit_records.get_edit_proposal('local', saved.json()['operation']['proposal_id'])
    assert '底部' in proposal.preview['before']['detail']
    assert '顶部' in proposal.preview['after']['detail']


def test_local_editor_binds_whole_commands_saves_and_replays_without_pi(subtitle_http, monkeypatch):
    case, client, _ = subtitle_http
    created = create_source(case, client, preserve_audio=True)
    task_id = created['task_id']
    scope = ('local', case.actor.member_id)
    repo = main.conversation_repo
    chat = repo.create(*scope, 'task', task_id)['id']
    url = f'/api/creation-tasks/{task_id}/assistant/turn'

    def prohibited(*args, **kwargs):
        pytest.fail("local editing must not invoke the model or create a continuation")

    monkeypatch.setattr(main, 'run_task_turn', prohibited)
    monkeypatch.setattr(main, '_workspace_settings_for', prohibited)
    monkeypatch.setattr(repo, 'register_task_goal', prohibited)

    def head():
        current = case.repo.task_records.get_creation_task('local', task_id)
        return case.repo.timeline_records.get_timeline_version('local', current.current_timeline_version_id)

    def send(message, *, local_only=False, rejected=False):
        base = head()
        draft = repo.get(chat, *scope)
        draft = repo.save_draft(chat, *scope, message, draft['draft_version'])
        payload = dict(message=message, conversation_id=chat, client_request_id=str(uuid4()),
            expected_draft_version=draft['draft_version'], expected_reference_version=0,
            expected_timeline_version_id=base.id, expected_timeline_sequence=base.sequence,
            context_stage='montage', local_only=local_only)
        response = client.post(url, json=payload)
        if rejected:
            assert response.status_code == 422, response.text[:400]
            assert repo.get(chat, *scope)['draft_text'] == message and head().id == base.id
            return
        assert response.status_code == 200, (message, response.text[:500])
        result = response.json()
        assert result['provider'] == 'local'
        assert client.post(url, json=payload).json() == result
        assert repo.get_task_goal(result['turn_id']) is None
        return result

    for message, operation in (
        ('在0.5秒到4秒添加首条中文字幕“今天的故事”', 'AddFirstSubtitleCue'),
        ('把全部中文字幕中的“今天”替换为“明天”', 'ReplaceSubtitleText'),
        ('第一条中文字幕在第2个字后，按2秒拆分', 'SplitSubtitleCue'),
        ('第1条中文字幕与下一条合并', 'MergeSubtitleCue'),
        ('在1秒到2秒添加文字标题“精彩回放”', 'EditGraphicOverlay'),
        ('第1个镜头在成片3秒分割', 'SplitClip'),
        ('锁定第1条视频轨', 'EditVideoTrack'),
        ('解锁第1条视频轨', 'EditVideoTrack'),
        ('第1个镜头曝光设为0.5EV', 'AdjustVisualEffects'),
    ):
        base = head()
        result = send(message)
        proof = ConversationRepository(case.repo.database_path).get_turn(result['turn_id'])['result']['completed_local_edit']
        assert proof['action']['operation_type'] == operation
        assert proof['base_version_id'] == base.id
        assert proof['result_version_id'] == head().id and head().parent_version_id == base.id

    for message in ('第99条字幕与下一条合并', '在3秒到1秒添加标题“倒序”', '把所有字幕中的“没有”替换为“新”'):
        send(message, rejected=True)
    for message in ('删除第1个镜头', '第1个镜头加速', '拆分第1条中文字幕', '从成片第1秒的画面生成封面'):
        send(message, rejected=True)
    send('第1个镜头曝光设为0.5EV并出片', local_only=True, rejected=True)
    for message in ('解锁第1条视频轨', '第1个镜头曝光设为0.5EV'):
        current = head()
        repeated = send(message)
        assert not repeated['edit_request'] and not repeated['timeline_action']
        assert current.id == head().id
    base = head()
    proposal = send('删除第1条中文字幕')
    assert proposal['edit_preview']['proposal']['status'] == 'proposed'
    assert head().id == base.id
    send('确认删除第1条中文字幕')
    assert head().parent_version_id == base.id
    # Subtitle metadata saves have their own receipts, never a video render.
    jobs = case.repo.job_records.list_job_runs('local', task_id)
    assert jobs and all(j.kind in {'subtitle_cue_add', 'subtitle_text_edit'} and j.status == 'succeeded' for j in jobs)
