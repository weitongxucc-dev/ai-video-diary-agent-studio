"""One typed picture preview with real audio/captions and its durable request journal."""
from dataclasses import asdict, replace
import json
import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
from uuid import uuid4

from PIL import Image
import pytest

import app.main as main
import app.montage as montage
from app.task_audio import TASK_MEDIA_CONTEXT, media_digest
from app.production import EXACT_EDIT_SOURCE
from app.creation_execution import CreationExecutionActor
from app.creation.editing.exact_preview_use_case import ExactPreviewUseCase
from app.creation.editing.metadata_use_case import EditPreviewRejected
from app.media.template_frames import frame_manifest
from app.schemas import CreationTaskExactEditRequest
from test_visual_preview_application import visual_application as visual_application, _inspect
from test_montage_pipeline import person_render_edit_state as person_render_edit_state, permitted_media_state as permitted_media_state
from test_timeline_restore_application import restore_http_state


def test_typed_graphic_action_keeps_validated_id_and_defaults_out_of_request_digest():
    payload = CreationTaskExactEditRequest.model_validate({
        'operation_type': 'EditGraphicOverlay', 'overlay_action': 'add',
        'graphic_overlay': {'kind': 'text', 'text': '公开素材演示', 'start_seconds': 0, 'end_seconds': 3},
        'request_id': str(uuid4()), 'expected_timeline_version_id': 'version', 'expected_timeline_sequence': 1,
    })
    original = payload.model_dump(mode='json', exclude_unset=True)
    layer = payload.graphic_overlay.model_dump(mode='json')
    assert 'id' not in original['graphic_overlay'] and 'x' not in original['graphic_overlay']
    case = ExactPreviewUseCase(None, None, None, None, None, None, None, None, None)
    clean, source = case.complete_typed(None, payload, 'member', None, {}, None)
    assert clean.graphic_overlay.id == payload.graphic_overlay.id
    assert source['action'] == clean.action_values() == {
        'operation_type': 'EditGraphicOverlay', 'overlay_action': 'add', 'graphic_overlay': layer,
    }
    assert payload.model_dump(mode='json', exclude_unset=True) == original


@pytest.mark.parametrize('action', [
    {'operation_type': 'AdjustVisualEffects', 'clip_ids': ['clip'], 'effects': {'contrast': 1.2, 'exposure': 0}},
    {'operation_type': 'EditAudioTimeline', 'audio_edit': {'action': 'track', 'target_id': 'track',
        'values': {'gain_db': -4.5, 'muted': False}}},
])
def test_typed_action_normalization_preserves_nested_patch_field_presence(action):
    payload = CreationTaskExactEditRequest.model_validate({**action, 'request_id': str(uuid4()),
        'expected_timeline_version_id': 'version', 'expected_timeline_sequence': 1})
    case = ExactPreviewUseCase(None, None, None, None, None, None, None, None, None)
    clean, source = case.complete_typed(None, payload, 'member', None, {}, None)
    assert source['action'] == clean.action_values() == action
    assert clean.model_dump(mode='json', exclude_unset=True) == action


@pytest.mark.parametrize('failure,status,detail', [
    (KeyError('当前任务镜头不存在'), 404, '目标镜头不存在，请重新读取当前任务后选择实际镜头。'),
    (KeyError('private-source-key'), 409, '镜头来源或使用状态已失效'),
    (ValueError('private-source-state'), 409, '镜头来源或使用状态已失效'),
    (OSError('/private/source-path.mp4'), 409, '镜头来源或使用状态已失效'),
    (PermissionError('当前成员不可使用镜头来源'), 403, '当前成员不可使用镜头来源'),
])
def test_source_facts_distinguishes_missing_target_from_source_failures(failure, status, detail):
    calls = []
    def read_source(workspace_id, task_id, **kwargs):
        calls.append((workspace_id, task_id, kwargs))
        raise failure
    use_case = ExactPreviewUseCase(
        repository=SimpleNamespace(clip_sources=SimpleNamespace(facts=read_source)), metadata=None,
        subtitles=None, linked=None, audio_edit=None, visual=None, clip_preview=None,
        conversations=None, translation_provider=None,
    )
    payload = SimpleNamespace(operation_type='InsertClip', clip_id='missing-target',
        asset_id='existing-asset', segment_id='existing-segment')
    with pytest.raises(EditPreviewRejected) as rejected:
        use_case.source_facts(SimpleNamespace(workspace_id='workspace', id='task'), payload,
            {'member_id': 'member', 'local_diagnostic': False}, None)
    assert rejected.value.status_code == status and rejected.value.detail == detail
    assert calls == [('workspace', 'task', {'clip_ids': ['missing-target'],
        'replacement': ('existing-asset', 'existing-segment'),
        'user_id': 'member', 'local_diagnostic': False, 'automatic_replacement': False,
        'expected_replacement_version': None})]


@pytest.mark.parametrize('stored_scope', ['sealed', 'legacy', 'wrong', 'null', 'stale', 'changed'])
def test_typed_graphic_confirmation_checks_sealed_source_scope(tmp_path, monkeypatch, stored_scope):
    state = restore_http_state(tmp_path, monkeypatch)
    monkeypatch.setattr(main, '_wake_assistant_continuations', lambda: None)
    records = state.repo.edit_records
    save_intent = records.create_edit_intent
    empty_scope = {'clip_ids': [], 'input_source_facts': None, 'source_facts': [], 'clip_facts': []}

    def seed_scope(intent, **kwargs):
        constraints = dict(intent.constraints)
        if stored_scope in {'legacy', 'stale', 'changed'}:
            constraints.pop('affected_source_scope', None)
        elif stored_scope == 'wrong':
            constraints['affected_source_scope'] = {**empty_scope, 'clip_ids': ['clip']}
        elif stored_scope == 'null':
            constraints['affected_source_scope'] = None
        return save_intent(replace(intent, constraints=constraints), **kwargs)

    montage_before = state.repo.get_creation_task_montage_plan('ws', state.task.id)
    layer = {'kind': 'text', 'id': 'new-title', 'text': '姓名', 'start_seconds': .2, 'end_seconds': 1}
    payload = {'operation_type': 'EditGraphicOverlay', 'overlay_action': 'add', 'graphic_overlay': layer,
        'request_id': str(uuid4()), 'expected_timeline_version_id': state.base.id,
        'expected_timeline_sequence': state.base.sequence}
    preview_url = state.base_url + '/edits/exact/preview?draft=true'
    with monkeypatch.context() as fixture:
        fixture.setattr(records, 'create_edit_intent', seed_scope)
        preview = state.client.post(preview_url, json=payload)
    assert preview.status_code == 200, preview.text
    proposal = preview.json()['proposal']
    intent = records.get_edit_intent('ws', proposal['intent_id'])
    assert intent.constraints['request_source']['request_id'] == payload['request_id']
    if stored_scope == 'sealed':
        assert intent.constraints['affected_source_scope'] == empty_scope
    if stored_scope == 'stale':
        advanced = state.client.post(preview_url, json={**payload, 'request_id': str(uuid4())})
        assert advanced.status_code == 200, advanced.text
        other_id = advanced.json()['proposal']['id']
        applied = state.client.post(state.base_url + f'/edits/{other_id}/confirm', json={'request_id': str(uuid4())})
        assert applied.status_code == 200, applied.text
    if stored_scope == 'changed':
        # The mutable montage must not replace the proposal's original baseline.
        different = montage.creation_task_montage_plan_from_payload(montage_before)
        different.clips[0].source_start_seconds += .1
        state.repo.montage_plan_adoption.save_creation_task_montage_plan('ws', state.task.id,
            different.id, montage.creation_task_montage_plan_to_payload(different))

    task_before = state.repo.task_records.get_creation_task('ws', state.task.id)
    confirm_url = state.base_url + f"/edits/{proposal['id']}/confirm"
    confirmation = {'request_id': str(uuid4())}
    response = state.client.post(confirm_url, json=confirmation)
    if stored_scope in {'wrong', 'null', 'stale', 'changed'}:
        assert response.status_code == 409, response.text
        detail = {'wrong': '封存来源范围与本次实际影响的镜头不一致',
            'null': '封存来源范围无效', 'stale': '时间线',
            'changed': '原图文提案未封存实际影响的来源范围'}[stored_scope]
        assert detail in response.text, response.text
        assert state.repo.task_records.get_creation_task('ws', state.task.id) == task_before
        return

    assert response.status_code == 200, response.text
    operation = response.json()['operation']
    assert operation['base_version_id'] == state.base.id
    saved = state.repo.timeline_records.get_timeline_version('ws', operation['result_version_id'])
    assert saved.snapshot['montage']['graphic_overlays'][-1]['id'] == layer['id']
    for key in ('clips', 'audio_timeline'):
        assert saved.snapshot['montage'][key] == montage_before[key]
    replay = state.client.post(confirm_url, json=confirmation)
    assert replay.status_code == 200 and replay.json() == response.json(), replay.text
    assert records.get_edit_intent('ws', intent.id).constraints == intent.constraints


@pytest.mark.skipif(shutil.which('ffmpeg') is None, reason='native media tools unavailable')
def test_picture_preview_composites_template_frames_on_their_own_clock(tmp_path, monkeypatch):
    size = (96, 54)
    monkeypatch.setattr(montage, 'canvas_size', lambda _: size)
    picture = tmp_path / 'picture.mp4'
    audio = tmp_path / 'voice.wav'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=black:s=96x54:r=30:d=4',
                    '-f', 'lavfi', '-i', 'sine=duration=4', '-map', '0:v', '-threads', '1', str(picture),
                    '-map', '1:a', str(audio)], check=True, capture_output=True, timeout=15)
    clip = montage.MontageClip('clip', None, 'asset', None, str(picture), 0, 4, 0, 4, 1, [], False)
    plan = montage.CreationTaskMontagePlan('plan', 'workspace', 'task', None, 'Preview', 'ready', [], [clip], 4, 0)
    # Model the content of an offline template sequence, including its transparent lead and tail.
    template_dir = tmp_path / 'template'
    template_dir.mkdir()
    transparent = Image.new('RGBA', size)
    active = transparent.copy()
    active.paste('white', (8, 8, 24, 24))
    names = [f'frame-{frame:07d}.png' for frame in range(120)]
    for frame, name in enumerate(names):
        (active if 20 <= frame < 100 else transparent).save(template_dir / name)
    (template_dir / 'frames.json').write_text(json.dumps({'frames': names}))
    sequence = frame_manifest(template_dir, len(names))
    static = tmp_path / 'static.png'
    Image.new('RGBA', (16, 16), 'white').save(static)

    output = tmp_path / 'preview.mp4'
    command = montage.MontageRenderer(tmp_path).build_command(plan, audio, output, [sequence, static],
        subtitle_intervals=[(20 / 30, 100 / 30), (1, 2)], overlay_positions=[(0, 0), (48, 8)])
    subprocess.run([command[0], '-v', 'error', '-filter_complex_threads', '1', *command[1:]],
                   check=True, capture_output=True, timeout=30)
    frames = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(output), '-an', '-pix_fmt', 'gray',
                             '-f', 'rawvideo', '-'], check=True, capture_output=True, timeout=15).stdout
    frame_bytes = size[0] * size[1]
    assert len(frames) == frame_bytes * 120

    def visible_at(x, y):
        return [frame for frame in range(120) if frames[frame * frame_bytes + y * size[0] + x] > 200]

    assert visible_at(16, 16) == list(range(20, 100))
    assert visible_at(56, 16) == list(range(30, 60))


@pytest.mark.skipif(shutil.which('ffmpeg') is None or shutil.which('ffprobe') is None, reason='native media tools unavailable')
def test_typed_picture_exact_preview_preserves_source_and_request_journal(visual_application, granted_media, tmp_path):
    state = visual_application
    state.media.exact_preview = main._exact_preview_use_case(state.production)
    case = state.media.exact_preview
    assert case.metadata is case.subtitles.montage_edits is case.linked.montage_edits
    assert case.metadata.audio_service is case.audio_edit.audio is case.visual.audio
    assert case.metadata.picture_renderer is case.visual.renderer
    task_before = state.production.task_records.get_creation_task(state.workspace_id, state.task.id)
    montage_before = state.production.get_creation_task_montage_plan(state.workspace_id, state.task.id)
    request_id = str(uuid4())
    graphic = {**state.visual_plan.graphic_overlays[0], 'x': .25}
    payload = {'request_id': request_id, 'expected_timeline_version_id': state.visual_base.id,
        'expected_timeline_sequence': state.visual_base.sequence, 'operation_type': 'EditGraphicOverlay',
        'overlay_action': 'update', 'overlay_id': graphic['id'], 'graphic_overlay': graphic}
    url = state.base_url + '/edits/exact/preview'
    queued = state.client.post(url, json=payload)
    assert queued.status_code == 202 and queued.json()['result'] is None, queued.text
    job_id = queued.json()['job_id']
    assert state.runtime.run_once()
    completed = state.client.get(queued.json()['result_url'])
    assert completed.status_code == 200 and completed.json()['status'] == 'succeeded', completed.text
    job, start = state.media.read(state.workspace_id, job_id)
    assert start['operation'] == 'exact_edit_preview'
    assert job.input_digest == start['input_digest'] == media_digest({k:v for k,v in start.items() if k != 'input_digest'})
    source = start['arguments']['_typed_source']
    assert (source['workspace_id'], source['task_id'], source['member_id'], source['request_id'],
        source['expected_timeline_version_id'], source['expected_timeline_sequence']) == (
        state.workspace_id, state.task.id, task_before.owner_user_id, request_id, state.visual_base.id, state.visual_base.sequence)
    assert source['source_facts'] == []
    assert source['action'] == CreationTaskExactEditRequest.model_validate(payload).action_values()
    result = completed.json()['result']
    saved_source = result['intent']['constraints']['request_source']
    expected_actor = CreationExecutionActor.from_event(state.workspace_id,start).identity_payload()
    assert saved_source == {**source, 'media_job_id': job_id, 'actor_identity': expected_actor}
    assert saved_source['request_id'] == request_id and saved_source['action'] == source['action']
    records = [r for r in state.production.execution_records.list_artifact_records(state.workspace_id, state.task.id) if r.producer_job_id == job_id]
    assert len(records) == 2 and {r.kind for r in records} == {'graphic_preview'}
    sides = {case.metadata.audio_service._transform_for(state.workspace_id,state.task.id,r).parameters['graphic_overlays'][0]['x']: r for r in records}
    assert set(sides) == {.5, .25}
    files = {side:main.artifact_store.resolve_file(sides[x].logical_ref) for side,x in [('before',.5),('after',.25)]}
    directory = tmp_path / 'frames'
    directory.mkdir()
    with granted_media(files.values(),kind='creation_render') as context:
        visuals = {side:_inspect(context,path,directory,side) for side,path in files.items()}
    for side,visual in visuals.items():
        assert (visual['video']['width'],visual['video']['height']) == (1080,1920)
        assert abs(float(visual['probe']['format']['duration']) - 7) < .1
        assert any(s['codec_type'] == 'audio' for s in visual['probe']['streams'])
        assert visual['frames']['middle']['white_pixels'] > 5
        with Image.open(visual['frames']['middle']['path']) as image:
            positions = [i % image.width for i,(r,g,b) in enumerate(image.convert('RGB').getdata()) if r > 190 and g < 80 and b < 80]
        assert positions
        visual['red_centroid_x'] = sum(positions) / len(positions)
    assert visuals['before']['red_centroid_x'] - visuals['after']['red_centroid_x'] > 80
    journal_url = state.base_url + '/assistant/edit-requests/' + request_id + '?phase=preview'
    journal = state.client.get(journal_url)
    assert journal.status_code == 200, journal.text
    assert journal.json()['status'] == 'recorded' and journal.json()['result_status_code'] == 202
    assert journal.json()['result']['job_id'] == job_id
    assert journal.json()['submitted_input'] == payload
    replay = state.client.post(url,json=payload)
    assert replay.status_code == 202 and replay.json() == queued.json(), replay.text
    assert not state.runtime.run_once()
    assert state.client.get(queued.json()['result_url']).json() == completed.json()
    assert state.production.task_records.get_creation_task(state.workspace_id,state.task.id).current_timeline_version_id == task_before.current_timeline_version_id
    assert state.production.get_creation_task_montage_plan(state.workspace_id,state.task.id) == montage_before
    assert not hasattr(main,'_TASK_MEDIA_HANDLERS')
    assert not hasattr(next(route.endpoint for route in main.app.routes if route.name == 'preview_creation_task_exact_edit'),'__wrapped__')
    assert TASK_MEDIA_CONTEXT.get() is None and EXACT_EDIT_SOURCE.get() is None
    with state.production._connect() as conn:
        permit = dict(conn.execute('SELECT state,children_json FROM device_permit WHERE id=1').fetchone())
    assert permit['state'] == 'free'
    flow = {'payload':payload,'queued':queued.json(),'completed':completed.json(),'journal':journal.json(),'replay':replay.json(),
        'start_event':start,'records':[asdict(r) for r in records],'visuals':visuals,'task_before':asdict(task_before),
        'montage_before':montage_before,'database_path':str(state.production.database_path),'permit':permit,
        'factory':'main._exact_preview_use_case','resource_budget':asdict(state.runtime.scheduler.resources.budget),
        'fixture_domain':'existing permitted_media_state and visual_application; actual product bodies/native restored',
        'fixture_OS_inputs':{'swap_used_bytes':0,'global_cpu_percent':0,'disk_io_counter':state.fixture_disk_io_baseline._asdict(),
            'actual_swap_before':state.actual_swap_before_fixture},
        'production_auth_host_profile_GUI_full_inflight_PGID':'UNVERIFIED'}
    destination = os.environ.get('EXACT_PREVIEW_EVIDENCE_DIR')
    if destination:
        (Path(destination)/'NORMAL_FLOW.json').write_text(json.dumps(flow,ensure_ascii=False,indent=2,default=str)+'\n')
