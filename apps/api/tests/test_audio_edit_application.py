"""Two finite audio editor journeys on real isolated stores and synthetic original grants."""
from array import array
from dataclasses import asdict,replace
from datetime import datetime,timezone
import io
import json
import math
import subprocess
import wave
from uuid import uuid4


from app import main
from app.creation.contracts import SubtitleCue, SubtitleTrack
from app.montage import MontageClip, MontageRenderer, creation_task_montage_plan_from_payload
from app.production import MaterialAsset,MaterialSegment,ProductionRepository
from app.task_audio import TASK_MEDIA_CONTEXT
from test_audio_ingress_application import audio_state,seed_narration,settled


def edit_state(tmp_path,monkeypatch):
    repo,actor,media,runtime,client,errors,executions=audio_state(tmp_path,monkeypatch)
    monkeypatch.setattr(main,'creation_execution_mode','controlled')
    media.audio_edit=main._audio_edit_use_case()
    with repo._connect() as conn:
        for table in ('creation_tasks','creation_plans'):
            row=conn.execute('SELECT id,payload FROM '+table).fetchone()
            payload=json.loads(row['payload'])
            payload['owner_user_id']=actor.member_id
            conn.execute('UPDATE '+table+' SET payload=? WHERE id=?',(json.dumps(payload),row['id']))
    version,graph,path=seed_narration(repo,media,tmp_path)
    graph=graph.model_copy(update={'tracks':[track.model_copy(update={'locked':False,
        'clips':[clip.model_copy(update={'locked':False}) for clip in track.clips]}) for track in graph.tracks]})
    payload=repo.get_creation_task_montage_plan('local','task')
    payload['audio_timeline']=graph.model_dump()
    repo.montage_plan_adoption.save_creation_task_montage_plan('local','task','montage',payload)
    version=repo.timeline_records.create_timeline_version(replace(version,id='editable-base',parent_version_id=version.id,sequence=2,
        snapshot={**version.snapshot,'montage':payload}))
    calls=[]
    execute=media.audio_edit.execute
    def observed(job,event,who,context):
        assert TASK_MEDIA_CONTEXT.get() is None and who==actor and context.grant.owner_id==job.id
        calls.append((event['operation'],job.id,context.grant.request_id))
        return execute(job,event,who,context)
    monkeypatch.setattr(media.audio_edit,'execute',observed)
    return repo,actor,media,runtime,client,version,graph,path,calls


def test_direct_draft_native_preview_confirm_and_original_result(tmp_path,monkeypatch):
    repo,actor,media,runtime,client,base,graph,path,calls=edit_state(tmp_path,monkeypatch)
    url='/api/creation-tasks/task/audio/preview'
    edit={'base_version_id':base.id,'action':'update','target_id':graph.tracks[0].clips[0].id,'values':{'gain_db':-3}}
    before_jobs=repo.job_records.list_job_runs('local','task')
    before_artifacts=repo.execution_records.list_artifact_records('local','task')
    draft=client.post(url+'?draft=true',json=edit)
    assert draft.status_code==200,draft.text
    assert repo.job_records.list_job_runs('local','task')==before_jobs and repo.execution_records.list_artifact_records('local','task')==before_artifacts
    assert repo.task_records.get_creation_task('local','task').current_timeline_version_id==base.id
    submitted=client.post(url,json=edit)
    assert submitted.status_code==202,submitted.text
    receipt=submitted.json()
    result=settled(client,runtime,receipt)
    assert result['status']=='succeeded',result
    proposal=result['result']['proposal']
    intent=repo.edit_records.get_edit_intent('local',proposal['intent_id'])
    assert intent.constraints['audio_source_facts']
    for side in ('before','after'):
        audio=client.get(proposal['preview'][side]['audio_url'])
        assert audio.status_code==200
        with wave.open(io.BytesIO(audio.content)) as stream:
            assert stream.getframerate()==48000
    assert repo.task_records.get_creation_task('local','task').current_timeline_version_id==base.id
    confirms=[]
    original=repo.edit_adoption.confirm
    def observed_confirm(*args,**kwargs):
        if kwargs.get('operation').operation_type=='EditAudioTimeline':
            assert kwargs.get('verify_sources') is not None
            confirms.append(kwargs['operation'].id)
        return original(*args,**kwargs)
    monkeypatch.setattr(repo.edit_adoption, 'confirm',observed_confirm)
    request={'request_id':str(uuid4())}
    endpoint='/api/creation-tasks/task/edits/'+proposal['id']+'/confirm'
    applied=client.post(endpoint,json=request)
    assert applied.status_code==200,applied.text
    first=applied.json()
    assert len(confirms)==1
    current=repo.task_records.get_creation_task('local','task')
    assert current.current_timeline_version_id!=base.id
    replay=client.post(endpoint,json=request)
    assert replay.status_code==200 and replay.json()['operation']==first['operation']
    assert len(confirms)==1 and len(repo.edit_records.list_edit_operations('local','task'))==1
    fixed=client.get('/api/creation-tasks/task/edits/'+proposal['id']+'/result')
    assert fixed.status_code==200
    assert fixed.json()['result']['operation']==first['operation']
    assert len(calls)==1 and calls[0][0]=='audio_edit_preview' and calls[0][1]!=calls[0][2]
    assert TASK_MEDIA_CONTEXT.get() is None and runtime.stop(1)


def test_independent_audio_rate_survives_http_adoption_replay_and_undo(tmp_path, monkeypatch, granted_montage_renderer):
    repo, _, _, runtime, client, base, graph, _, _ = edit_state(tmp_path, monkeypatch)
    path = '/api/creation-tasks/task'
    fixture = io.BytesIO()
    with wave.open(fixture, 'wb') as tone:
        tone.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
        tone.writeframes(array('h', (round(8000 * math.sin(2 * math.pi * 440 * n / 16000))
            for n in range(3200))).tobytes())
    imported = client.post(path + '/audio/import', files={'audio': ('qa-tone.wav', fixture.getvalue(), 'audio/wav')})
    assert imported.status_code == 202, imported.text
    source = settled(client, runtime, imported.json())['result']['source_ref']
    music = next(track for track in graph.tracks if track.role == 'music')

    def exact(version, target, values, *, action='update', request_id=None):
        return client.post(path + '/edits/exact', json={
            'operation_type': 'EditAudioTimeline', 'request_id': request_id or str(uuid4()),
            'expected_timeline_version_id': version['id'], 'expected_timeline_sequence': version['sequence'],
            'audio_edit': {'action': action, 'target_id': target, 'values': values},
        })

    def workspace():
        result = client.get(path)
        assert result.status_code == 200, result.text
        return result.json()

    def track_of(state, role):
        return next(track for track in state['montage']['audio_timeline']['tracks'] if track['role'] == role)

    def current_version(state):
        result = client.get(path + '/timeline/versions/' + state['task']['current_timeline_version_id'])
        assert result.status_code == 200, result.text
        return result.json()['version']

    added = exact({'id': base.id, 'sequence': base.sequence}, music.id, {
        'source_ref': source, 'name': 'QA tone', 'source_start_ms': 25, 'source_end_ms': 125,
        'timeline_start_ms': 20,
    }, action='add')
    assert added.status_code == 200, added.text
    initial = repo.task_records.get_creation_task('local', 'task')
    previous_version = repo.timeline_records.get_timeline_version('local', initial.current_timeline_version_id)
    captioned = replace(previous_version, id='captioned-audio-fixture', parent_version_id=previous_version.id,
        sequence=previous_version.sequence + 1, created_by_operation_id=None,
        snapshot={**previous_version.snapshot, 'subtitle_track_ids': ['qa-caption']})
    repo.timeline_records.create_timeline_version(captioned)
    caption = SubtitleCue('qa-cue', None, '字幕仍在原时间', .04, .16)
    srt_ref, transform = main._metadata_edit_use_case().publish_subtitle_text(
        workspace_id='local', task_id='task', proposal_id='qa-caption-fixture', kind='fixture_audio_caption',
        input_refs=[], content='1\n00:00:00,040 --> 00:00:00,160\n字幕仍在原时间\n',
        engine='synthetic-fixture-input/v1', parameters={'language': 'zh-CN'})
    repo.subtitle_records.create_subtitle_track(SubtitleTrack('qa-caption', 'local', 'task', captioned.id,
        'zh-CN', None, {'enabled': True}, [caption], 'timeline', None, srt_ref, transform, 'valid'))
    before = workspace()
    before_version = current_version(before)
    before_cues = [cue for track in before['subtitle_tracks'] for cue in track['cues']]
    assert [cue['text'] for cue in before_cues] == [caption.text]
    clip, = track_of(before, 'music')['clips']
    clip_id = clip['id']
    waveform_path = path + '/audio/waveform/' + clip_id
    original_wave = settled(client, runtime, client.get(waveform_path).json())['result']
    assert original_wave['duration_seconds'] == .2 and max(original_wave['peaks']) > .1
    request_id = str(uuid4())
    updated = exact(before_version, clip_id, {'playback_rate': 2}, request_id=request_id)
    assert updated.status_code == 200, updated.text
    update_operation = updated.json()['operation']
    changed = workspace()
    changed_version = current_version(changed)
    changed_clip, = track_of(changed, 'music')['clips']
    assert changed_clip == {**clip, 'playback_rate': 2}
    assert track_of(changed, 'narration') == track_of(before, 'narration')
    assert [cue for track in changed['subtitle_tracks'] for cue in track['cues']] == before_cues
    replay = exact(before_version, clip_id, {'playback_rate': 2}, request_id=request_id)
    assert replay.status_code == 200 and replay.json()['operation'] == update_operation
    stale = exact(before_version, clip_id, {'playback_rate': 1})
    assert stale.status_code == 409, stale.text
    assert exact(changed_version, clip_id, {'playback_rate': True}).status_code == 422
    linked_voice_id = track_of(changed, 'narration')['clips'][0]['id']
    linked = exact(changed_version, linked_voice_id, {'playback_rate': 2})
    assert linked.status_code == 422 and '关联变速' in linked.text
    new_wave = settled(client, runtime, client.get(waveform_path).json())['result']
    assert new_wave == original_wave
    listened = client.post(path + '/audio/listen', json={'base_version_id': changed_version['id'],
        'start_seconds': .02, 'end_seconds': .16, 'solo_track_ids': [music.id]})
    assert listened.status_code == 202, listened.text
    audio_url = settled(client, runtime, listened.json())['result']['audio_url']
    with wave.open(io.BytesIO(client.get(audio_url).content)) as played:
        assert played.getframerate() == 48000 and played.getnframes() == 6720
        data = array('h', played.readframes(played.getnframes()))
    assert max(map(abs, data[480:2880])) > 1000
    assert max(map(abs, data[5000:])) == 0

    complete_mix = client.post(path + '/audio/listen', json={'base_version_id': changed_version['id'],
        'start_seconds': 0, 'end_seconds': .2, 'solo_track_ids': []})
    assert complete_mix.status_code == 202, complete_mix.text
    mixed = client.get(settled(client, runtime, complete_mix.json())['result']['audio_url'])
    assert mixed.status_code == 200, mixed.text
    mix_file = tmp_path / 'current-version-mix.wav'
    mix_file.write_bytes(mixed.content)
    picture = tmp_path / 'synthetic-picture.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=navy:s=320x180:r=30:d=0.2',
        '-pix_fmt', 'yuv420p', '-threads', '1', str(picture)], check=True)
    version = repo.timeline_records.get_timeline_version('local', changed_version['id'])
    plan = creation_task_montage_plan_from_payload(version.snapshot['montage'])
    plan.clips = [MontageClip(id='qa-picture', cue_id=None, asset_id='qa-picture', segment_id=None,
        source_path=str(picture), source_start_seconds=0, source_end_seconds=.2, timeline_start_seconds=0,
        timeline_end_seconds=.2, match_score=1, match_reasons=[], needs_confirmation=False)]
    staged = tmp_path / 'delivery'
    subtitles = repo.subtitle_records.list_subtitle_tracks('local', 'task', timeline_version_id=version.id)
    rendered = MontageRenderer(tmp_path / 'legacy').render(plan, mix_file, job_staging_path=staged, subtitle_tracks=subtitles)
    assert rendered.status == 'rendered'
    decoded = array('h')
    decoded.frombytes(subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(staged / 'preview.mp4'),
        '-vn', '-ac', '1', '-ar', '48000', '-f', 's16le', '-']))
    assert max(map(abs, decoded[1200:3000])) > 1000
    assert max(map(abs, decoded[5300:7000])) < 40
    assert '00:00:00,040 --> 00:00:00,160' in (staged / 'subtitles.srt').read_text()

    lock = exact(changed_version, clip_id, {'locked': True})
    assert lock.status_code == 200, lock.text
    locked_version = current_version(workspace())
    denied = exact(locked_version, clip_id, {'playback_rate': 1})
    assert denied.status_code == 422 and '已锁定' in denied.text
    for _ in range(2):
        undone = client.post(path + '/timeline/undo', json={'request_id': str(uuid4())})
        assert undone.status_code == 200, undone.text
    restored = workspace()
    assert track_of(restored, 'music') == track_of(before, 'music')
    assert [cue for track in restored['subtitle_tracks'] for cue in track['cues']] == before_cues
    previous = client.get(path + '/timeline/versions/' + changed_version['id'])
    assert previous.status_code == 200 and previous.json()['version']['id'] == changed_version['id']
    assert runtime.stop(1)
    reopened = ProductionRepository(repo.database_path, repo.video_library_path)
    task = reopened.task_records.get_creation_task('local', 'task')
    montage = reopened.timeline_records.get_timeline_version('local', task.current_timeline_version_id).snapshot['montage']
    saved_music = next(track for track in montage['audio_timeline']['tracks'] if track['id'] == music.id)
    assert saved_music['clips'][0]['playback_rate'] == clip['playback_rate']


def test_exact_command_and_original_audio_share_original_job_and_reject_unchanged_narration(tmp_path,monkeypatch,granted_media):
    repo,actor,media,runtime,client,base,graph,path,calls=edit_state(tmp_path,monkeypatch)
    payload={'operation_type':'EditAudioTimeline','audio_edit':{'action':'update','target_id':graph.tracks[0].clips[0].id,
        'values':{'gain_db':-2}},'request_id':str(uuid4()),'expected_timeline_version_id':base.id,'expected_timeline_sequence':base.sequence}
    exact=client.post('/api/creation-tasks/task/edits/exact/preview',json=payload)
    assert exact.status_code==202,exact.text
    exact_result=settled(client,runtime,exact.json())
    assert exact_result['status']=='succeeded',exact_result
    command={'raw_command':'音量降低3分贝','context_stage':'montage',
        'selected_object_refs':['audio:'+graph.tracks[0].clips[0].id],'playhead_ms':0}
    audio=client.post('/api/creation-tasks/task/edits/preview',json=command)
    assert audio.status_code==202,audio.text
    audio_result=settled(client,runtime,audio.json())
    assert audio_result['status']=='succeeded',audio_result
    repo.video_library_path.mkdir(parents=True,exist_ok=True)
    video=repo.video_library_path/'owned-original.mp4'
    with granted_media([path]) as context:
        encoded=context.run(['ffmpeg','-v','error','-filter_threads','1','-threads','1','-f','lavfi','-i','color=s=32x32:r=10:d=0.2',
            '-i',str(path),'-c:v','mpeg4','-threads:v','1','-c:a','aac','-threads:a','1','-shortest',str(video)],output_paths=(video,))
        assert encoded.returncode==0,encoded.stderr
    stat=video.stat()
    asset=MaterialAsset(id='original-video',workspace_id='local',file_name=video.name,path=str(video),
        size_bytes=stat.st_size,modified_at=datetime.fromtimestamp(stat.st_mtime,timezone.utc),duration_seconds=.2,
        owner_user_id=actor.member_id,visibility='private',analysis_status='ready',usage_role='b_roll',
        segments=[MaterialSegment('source-segment','original-video',0,.2,usage_role='b_roll')])
    repo._save_asset(asset)
    ref=repo.workspace_media_reference_for_asset('local',asset.id)
    with repo._connect() as conn:
        repo._claim_workspace_media_reference(conn,workspace_id='local',reference=ref)
    plan=repo.get_creation_task_montage_plan('local','task')
    assert len([track for track in graph.tracks if track.role=='original'])==1
    plan['audio_timeline']=graph.model_dump()
    plan['clips']=[asdict(MontageClip('video-clip','cue',asset.id,'source-segment',ref,
        0,.2,0,.2,1,[],False))]
    repo.montage_plan_adoption.save_creation_task_montage_plan('local','task','montage',plan)
    next_base=repo.timeline_records.create_timeline_version(replace(base,id='original-base',parent_version_id=base.id,sequence=3,
        snapshot={**base.snapshot,'montage':plan}))
    raw=client.post('/api/creation-tasks/task/edits/preview',json={'raw_command':'提取原声','context_stage':'montage',
        'selected_object_refs':['clip:video-clip'],'playhead_ms':0})
    assert raw.status_code==202,raw.text
    raw_result=settled(client,runtime,raw.json())
    assert raw_result['status']=='succeeded',raw_result
    proposal=raw_result['result']['proposal']
    new_ref=proposal['operation']['payload']['edit']['values']['source_ref']
    published=[row for row in repo.execution_records.list_artifact_records('local','task') if row.producer_job_id==raw.json()['job_id']]
    assert len(published)==3 and next(row for row in published if row.logical_ref==new_ref).kind=='audio_source'
    assert calls[-1][1]==raw.json()['job_id'] and len(calls)==3
    assert repo.task_records.get_creation_task('local','task').current_timeline_version_id==next_base.id
    monkeypatch.setattr(main,'creation_execution_mode','scheduled')
    blocked=client.post('/api/creation-tasks/task/audio/preview',json={'base_version_id':next_base.id,'action':'replace_narration',
        'target_id':graph.tracks[0].clips[0].id,'values':{'source_ref':graph.tracks[0].clips[0].source_ref}})
    assert blocked.status_code == 422, blocked.text
    assert '整条旁白' in blocked.json()['detail']
    assert repo.task_records.get_creation_task('local', 'task').current_timeline_version_id == next_base.id
    assert TASK_MEDIA_CONTEXT.get() is None and runtime.stop(1)
