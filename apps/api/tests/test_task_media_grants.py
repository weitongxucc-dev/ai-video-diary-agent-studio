"""Persistent task-media work uses the sole device grant and isolated stores."""
from app.content_identity_http import ContentIdentityHttpAdapter
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from tests.host_memory_boundary import IsolatedMemoryMonitor
from test_host_resource_probes import _render_budget

import pytest

from app.creation_execution import CreationExecutionActor, CreationJobOwnerVerifier, CreationJobUnitExecutor
from app.device_runtime import OwnerRegistration, build_device_runtime
from app.device_scheduler import RecoveryBlocked
from app.host_resource_probes import HostResourceDecision, HostResourceRefusal
from app.local_members import LocalMemberService
from app.member_permits import MemberDeviceAccess
from app.production import ProductionRepository
from app.creation.plan_contracts import CreationPlan
from app.creation.contracts import CreationTask
from app.task_audio import TASK_MEDIA_CONTEXT, TaskMediaJobs, TaskMediaRequired
from test_device_runtime import Resources, Processes


def case(tmp_path, action=None, validate=None, resources=None):
    """Synthetic audio owner for grant mechanics; application tests inject their actual use case."""
    repo = ProductionRepository(tmp_path / 'media.sqlite', tmp_path / 'library')
    plan = CreationPlan(id='plan', workspace_id='local', goal='test', name='test', target_count=1,
        language='zh-CN', aspect_ratio='9:16', duration_target_seconds=120,
        knowledge_references=[], source_references=[], selected_voice=None,
        pronunciation_references=[], approved_asset_count=0, approved_clip_count=0,
        material_rule_summary='', model_snapshot=[], confirmation_points=[], blockers=[], preflight_fingerprint='test')
    repo.plan_confirmation.confirm_creation_plan(plan, CreationTask(id='task', workspace_id='local', plan_id='plan', name='test', scenario='knowledge_explanation'))
    members = LocalMemberService(repo.database_path)
    actor = CreationExecutionActor('local', members.whoami(None)[0].member_id)
    access = MemberDeviceAccess(members)
    state = {'revision': 1, 'calls': 0, 'checks': 0}
    def execute(job, event, actor, context):
        assert TASK_MEDIA_CONTEXT.get() is None and context.grant.owner_id == job.id
        state['calls'] += 1
        if action:
            return action(state)
        return {'audio_url': '/saved-output'}
    def check_output(job, event, result, context):
        state['checks'] += 1
        if validate:
            validate(state)
    def factory():
        return TaskMediaJobs(repo, facts=lambda *args: ({'base_version_id': None, 'revision': state['revision']},
            {'kind': 'task_audio', 'execution_mode': 'cpu_ffmpeg', 'timeout_seconds': 30, 'max_output_bytes': 65536, 'threads': 1, 'input_policy': 'probe_then_bounded_decode',
             'source_duration_limit_seconds':120, 'source_sample_rate_limit':48000, 'source_channels_limit':8,
             'output_duration_limit_seconds':120, 'output_sample_rate_limit':48000, 'output_channels_limit':8, 'inputs': []}),
            audio_ingress=SimpleNamespace(execute=execute,validate_result=check_output), verify_identity=access.verify_identity)
    def runtime(media):
        fixture_resources = resources or Resources()
        fixture_resources.memory_monitor = IsolatedMemoryMonitor()
        return build_device_runtime(database_path=repo.database_path, device_lock_path=tmp_path/'device.lock',
            device_access=access, registrations={'creation_job': OwnerRegistration(
                CreationJobOwnerVerifier(repo, verify_identity=access.verify_identity, task_media=media),
                CreationJobUnitExecutor(repo, render_action=None, render_is_valid=None, task_media=media))},
            resources=fixture_resources, processes=Processes(), admission_recorder=media.record_admission)
    media = factory()
    return repo, actor, state, factory, runtime, media


def test_submission_replay_is_persistent_and_does_not_start_work(tmp_path):
    repo, actor, state, factory, build, media = case(tmp_path)
    runtime = build(media)
    job = media.submit(runtime, actor, 'task', 'audio_listen', {'payload': {'start': 0}}, 'audio_listen')
    again = factory().submit(runtime, actor, 'task', 'audio_listen', {'payload': {'start': 0}}, 'audio_listen')
    assert again.id == job.id
    assert state['calls'] == 0 and repo.job_records.get_job_run('local', job.id).status == 'queued'
    with repo._connect() as conn:
        assert conn.execute('SELECT count(*) FROM device_work_requests').fetchone()[0] == 1
    runtime.stop(0)
    rebuilt = build(factory())
    assert rebuilt.run_once()
    assert repo.job_records.get_job_run('local', job.id).status == 'succeeded'
    assert state['calls'] == 1
    assert media.read('local', job.id)[1]['arguments'] == {'payload': {'start': 0}}
    assert repo.execution_records.get_task_event('local', f'event_{job.id}_result').payload['result']['audio_url'] == '/saved-output'
    rebuilt.stop(0)


@pytest.mark.parametrize('change', ['input', 'identity', 'budget'])
def test_waiting_units_do_not_run_after_input_identity_or_resource_rejection(tmp_path, change):
    resources = Resources(admit=change != 'budget')
    repo, actor, state, factory, build, media = case(tmp_path, resources=resources)
    runtime = build(media)
    job = media.submit(runtime, actor, 'task', 'audio_listen', {}, 'audio_listen')
    if change == 'input':
        state['revision'] = 2
    elif change == 'identity':
        media.verify_identity = lambda actor: 'unauthorized'
    assert not runtime.run_once()
    assert state['calls'] == 0 and repo.job_records.get_job_run('local', job.id).status == 'queued'
    runtime.stop(0)


def test_cross_member_replay_is_not_authorized(tmp_path):
    repo, actor, state, factory, build, media = case(tmp_path)
    runtime = build(media)
    job = media.submit(runtime, actor, 'task', 'audio_listen', {}, 'audio_listen')
    assert media.check(*media.read('local', job.id), replace(actor, member_id='some-other-member')) == 'unauthorized'
    runtime.stop(0)


def test_captured_media_running_check_rejects_removed_original_member(tmp_path):
    repo, _owner, state, _factory, build, media = case(tmp_path)
    members = LocalMemberService(repo.database_path)
    joined, _token = members.join(members.create_invite_code(), '原媒体成员')
    actor = CreationExecutionActor('local', joined.member_id)
    runtime = build(media)
    grant = None
    try:
        job = media.submit(runtime, actor, 'task', 'audio_listen', {}, 'audio_listen')
        grant = runtime.scheduler.pick_and_grant()
        assert grant is not None and grant.owner_id == job.id
        check = runtime.scheduler.capture_running_check(grant)
        check()
        members.remove_member(joined.member_id)
        with pytest.raises(PermissionError):
            check()
        assert state['calls'] == 0
    finally:
        if grant is not None:
            runtime.scheduler.fail_unit(grant, reason='fixture_finished',
                failure_write=lambda conn, current: 'fixture_finished')
            runtime.scheduler.assert_released(grant)
        runtime.stop(0)


def test_cancel_before_grant_never_calls_media(tmp_path):
    repo, actor, state, factory, build, media = case(tmp_path)
    runtime = build(media)
    job = media.submit(runtime, actor, 'task', 'audio_listen', {}, 'audio_listen')
    with repo._connect() as conn:
        request_id = conn.execute('SELECT id FROM device_work_requests').fetchone()[0]
    runtime.scheduler.cancel(request_id, actor)
    repo.job_records.finish_job_run('local', job.id, status='cancelled', failure_reason='user_cancelled', impact='unchanged', repair_action='resubmit')
    assert not runtime.run_once()
    assert state['calls'] == 0
    runtime.stop(0)


def test_post_receipt_pressure_revalidates_without_reexecuting(tmp_path):
    def pressure(state):
        if state['checks'] == 1:
            raise HostResourceRefusal(HostResourceDecision(False, {},
                {'disk_io_bytes_per_second': {'actual': 200, 'maximum': 100, 'passed': False}}, None))
    repo, actor, state, factory, build, media = case(tmp_path, validate=pressure)
    runtime = build(media)
    job = media.submit(runtime, actor, 'task', 'audio_listen', {}, 'audio_listen')
    assert runtime.run_once()
    assert repo.job_records.get_job_run('local', job.id).status == 'interrupted'
    with repo._connect() as conn:
        conn.execute("UPDATE device_work_requests SET retry_not_before_utc=?", ((datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat(),))
    assert runtime.run_once()
    assert state['calls'] == 1 and state['checks'] == 2
    assert repo.job_records.get_job_run('local', job.id).status == 'succeeded'
    runtime.stop(0)


def test_unknown_release_blocks_and_retains_permit(tmp_path):
    resources = Resources()
    resources.released = lambda grant: None
    repo, actor, state, factory, build, media = case(tmp_path, resources=resources)
    runtime = build(media)
    media.submit(runtime, actor, 'task', 'audio_listen', {}, 'audio_listen')
    with pytest.raises(RecoveryBlocked):
        runtime.run_once()
    with repo._connect() as conn:
        assert conn.execute('SELECT state FROM device_permit').fetchone()[0] != 'free'


def _resource_admission_case(tmp_path, monkeypatch):
    from itertools import count
    from types import SimpleNamespace
    import app.host_resource_probes as probes
    from test_host_resource_probes import _render_budget, _render_resources
    repo, actor, state, factory, build, media = case(tmp_path)
    resources = {**_render_resources(), 'private_payload':'PRIVATE_INPUT', 'secret':'PRIVATE_KEY'}
    media.facts = lambda *args: ({'base_version_id':None, 'revision':state['revision']}, resources)
    values = {'unknown':False, 'available':2801418240, 'swap':17957978112}
    ticks, io = count(10, .1), count(0, 4096)
    monkeypatch.setattr(probes.time, 'monotonic', lambda: next(ticks))
    monkeypatch.setattr(probes.psutil, 'cpu_percent', lambda **kwargs:21.4)
    def memory():
        if values['unknown']:
            raise OSError('PRIVATE_SOURCE_PATH')
        return SimpleNamespace(available=values['available'])
    monkeypatch.setattr(probes.psutil, 'virtual_memory', memory)
    monkeypatch.setattr(probes.psutil, 'swap_memory', lambda:SimpleNamespace(used=values['swap']))
    monkeypatch.setattr(probes.psutil, 'disk_io_counters', lambda **kwargs:SimpleNamespace(read_bytes=next(io), write_bytes=0))
    monkeypatch.setattr(probes.psutil, 'disk_usage', lambda path:SimpleNamespace(free=2**50))
    runtime = build(media)
    # Real admission implementation, synthetic envelope and platform observations in TMP only.
    monitor = IsolatedMemoryMonitor()
    sample_memory = monitor.check
    def measured_memory(**kwargs):
        decision = sample_memory(**kwargs)
        decision.sample.facts['swap_used_bytes'] = {'value':values['swap'],'unit':'bytes','source':'synthetic'}
        return decision
    monkeypatch.setattr(monitor,'check',measured_memory)
    runtime.scheduler.resources = probes.HostResourceProbe(repo.database_path, disk_paths=(tmp_path,),
        budget=probes.HostBudget(91, 1024**3, 16342122496, 1, 10**12, 10**12,
            cpu_render=replace(_render_budget(), additional_memory_bytes=2*1024**3)),memory_monitor=monitor)
    return repo, actor, state, factory, build, media, runtime, values


def test_resource_unknown_then_refused_is_scoped_bounded_and_not_resampled_on_read(tmp_path, monkeypatch):
    import json
    repo, actor, state, _, _, media, runtime, values = _resource_admission_case(tmp_path, monkeypatch)
    try:
        job = media.submit(runtime, actor, 'task', 'visual_edit_preview', {}, 'edit_preview')
        job, start = media.read('local', job.id)
        values['unknown'] = True
        assert not runtime.run_once()
        with repo._connect() as conn:
            request_id = conn.execute('SELECT id FROM device_work_requests WHERE owner_id=?',(job.id,)).fetchone()[0]
        request = runtime.scheduler._get(request_id)
        unknown = media.resource_admission_receipt(job, start, actor, request, 'queued')
        assert unknown['observation_kind'] == 'first_unknown' and unknown['admitted'] is None
        assert unknown['context'] == 'pending_request' and unknown['last_grant_generation'] is None
        memory = next(item for item in unknown['checks'] if item['metric'] == 'available_memory_bytes')
        assert memory['actual'] is None and memory['minimum'] == 3*1024**3 and memory['passed'] is None
        values['unknown'] = False
        assert not runtime.run_once()
        request = runtime.scheduler._get(request.id)
        refused = media.resource_admission_receipt(job, start, actor, request, 'queued')
        assert refused['observation_kind'] == 'first_refused' and refused['admitted'] is False
        assert refused['device_request_id'] == request.id and refused['job_id'] == job.id
        assert refused['input_digest'] == job.input_digest and refused['base_version_id'] is None
        checks = {item['metric']:item for item in refused['checks']}
        assert checks['available_memory_bytes']['actual'] == 2801418240
        assert {'cpu_percent','available_memory_bytes','disk_io_bytes_per_second','disk_free_bytes'} <= checks.keys()
        assert state['calls'] == 0
        values['available'] = 1
        for _ in range(3):
            assert not runtime.run_once()
        repeated = media.resource_admission_receipt(job, start, actor, runtime.scheduler._get(request.id), 'queued')
        assert repeated == refused
        assert len([item for item in repo.execution_records.list_task_events('local','task')
                    if item.event_type == 'task_media_resource_admission']) == 2
        for receipt in (unknown, refused):
            assert 'PRIVATE' not in json.dumps(receipt) and str(tmp_path) not in json.dumps(receipt)
        assert media.resource_admission_receipt(job, start, replace(actor, member_id='other'), request, 'queued') is None
        values['unknown'] = True
        assert not runtime.run_once()
        queue_view = runtime.scheduler.view_for(request.id, actor)
        assert queue_view['wait_reason'] == 'resource_unknown'
        assert queue_view['resource_wait'] == unknown
        run_view = runtime.scheduler.resource_wait_for_creation_job('local', 'task', job.id, request.id)
        assert run_view['resource_wait'] == unknown
        values['unknown'] = False
        values['available'] = 4*1024**3
        assert values['swap'] > runtime.scheduler.resources.budget.max_swap_used_bytes
        grant = runtime.scheduler.pick_and_grant()
        assert grant is not None
        history = media.resource_admission_receipt(job, start, actor, runtime.scheduler._get(request.id), 'queued')
        assert history['context'] == 'history' and history['last_grant_generation'] is None
        assert history['checked_at'] == refused['checked_at']
        runtime.scheduler.complete_unit(grant, checkpoint_database_path=repo.database_path,
                                       checkpoint_write=lambda conn, current:None)
    finally:
        runtime.stop(0)


def test_resource_receipt_write_failure_rolls_back_without_grant(tmp_path, monkeypatch):
    repo, actor, state, _, _, media, runtime, _ = _resource_admission_case(tmp_path, monkeypatch)
    job = media.submit(runtime, actor, 'task', 'visual_edit_preview', {}, 'edit_preview')
    original = repo.execution_records.append_task_event
    def fail(event, *, connection=None):
        if event.event_type == 'task_media_resource_admission':
            assert connection is not None and connection.in_transaction
            original(event, connection=connection)
            raise RuntimeError('fixture persistence failure')
        return original(event, connection=connection)
    monkeypatch.setattr(repo.execution_records, 'append_task_event', fail)
    try:
        with pytest.raises(RuntimeError, match='fixture persistence failure'):
            runtime.run_once()
        assert not [item for item in repo.execution_records.list_task_events('local','task')
                    if item.event_type == 'task_media_resource_admission']
        with repo._connect() as conn:
            row = conn.execute('SELECT state,wait_reason FROM device_work_requests WHERE owner_id=?',(job.id,)).fetchone()
            assert tuple(row) == ('waiting',None)
            assert conn.execute('SELECT state FROM device_permit').fetchone()[0] == 'free'
        assert state['calls'] == 0
    finally:
        runtime.stop(0)


def test_resource_receipt_history_survives_cancel_retry_and_restart(tmp_path, monkeypatch):
    repo, actor, _, _, build, media, runtime, _ = _resource_admission_case(tmp_path, monkeypatch)
    try:
        job = media.submit(runtime, actor, 'task', 'visual_edit_preview', {}, 'edit_preview')
        job, start = media.read('local', job.id)
        assert not runtime.run_once()
        with repo._connect() as conn:
            request_id = conn.execute('SELECT id FROM device_work_requests WHERE owner_id=?',(job.id,)).fetchone()[0]
        first = media.resource_admission_receipt(job, start, actor, runtime.scheduler._get(request_id), 'queued')
        runtime.scheduler.cancel(request_id, actor)
        repo.job_records.finish_job_run('local', job.id, status='cancelled', failure_reason='user_cancelled',
                            impact='unchanged', repair_action='resubmit')
        cancelled = media.resource_admission_receipt(repo.job_records.get_job_run('local',job.id), start, actor,
                                                    runtime.scheduler._get(request_id), 'cancelled')
        assert cancelled['context'] == 'history' and cancelled['observation_id'] == first['observation_id']
        runtime.scheduler.retry_existing(request_id, actor, reason='cancelled')
        assert not runtime.run_once()
        second = media.resource_admission_receipt(repo.job_records.get_job_run('local',job.id), start, actor,
                                                 runtime.scheduler._get(request_id), 'interrupted')
        assert second['attempt_number'] == 2 and second['last_grant_generation'] is None
        assert second['observation_id'] != first['observation_id']
        runtime.stop(0)
        rebuilt = build(media)
        try:
            monkeypatch.setattr(media, 'facts', lambda *args: (_ for _ in ()).throw(AssertionError('no fact resample on history read')))
            history = media.resource_admission_receipt(repo.job_records.get_job_run('local',job.id), start, actor,
                                                      rebuilt.scheduler._get(request_id), 'stale')
            assert history['context'] == 'history' and history['checked_at'] == second['checked_at']
        finally:
            rebuilt.stop(0)
    finally:
        runtime.stop(0)


def test_resource_projection_keeps_unknown_disk_and_rejects_invalid_units():
    from app.schemas import ResourceAdmissionCheck
    from pydantic import ValidationError
    projected = TaskMediaJobs._admission_checks({
        'disk_free_bytes:/PRIVATE/A':{'actual':100,'minimum':50,'passed':True},
        'disk_free_bytes:/PRIVATE/B':{'minimum':50},
        'cpu_percent':{'actual':float('nan'),'maximum':91,'passed':False}})
    assert next(item for item in projected if item['metric']=='disk_free_bytes')['actual'] is None
    assert next(item for item in projected if item['metric']=='cpu_percent')['passed'] is None
    with pytest.raises(ValidationError, match='单位与指标'):
        ResourceAdmissionCheck(metric='swap_used_bytes',unit='percent',actual=1)


def test_real_short_audio_is_published_and_recovered_under_registered_grant(tmp_path, monkeypatch):
    import wave
    import shutil
    from app.artifact_store import ArtifactStore
    from app.host_resource_probes import HostProcessProbe
    from app.task_audio import TaskAudio
    if not shutil.which('ffprobe'):
        pytest.skip('FFprobe is required for this narrow synthetic media verification')
    source = tmp_path/'temporary'/'uploaded.wav'
    source.parent.mkdir()
    with wave.open(str(source), 'wb') as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(48000)
        wav.writeframes(b'\0\0'*4800)
    repo, actor, state, factory, build, media = case(tmp_path)
    store = ArtifactStore(tmp_path/'output')
    audio = TaskAudio(repo, store, source.parent)
    def produce(job, event, actor, context):
        record = audio.publish('local', 'task', kind='audio_source', parameters={'name': 'synthetic'}, input_refs=[],
            operation='upload', media_input={'staged_input':'uploaded.wav'},execution=(context,job,event,actor))
        return {'source_ref':record.logical_ref, 'artifact_id':record.id}
    media.audio_ingress.execute = produce
    original_facts = media.facts
    def upload_facts(*args):
        facts, resources = original_facts(*args)
        resources["inputs"] = [{"path":str(source), "duration_seconds":None, "sample_rate":None, "channels":None}]
        return facts, resources
    media.facts = upload_facts
    runtime = build(media)
    runtime.scheduler.processes = HostProcessProbe()
    job = media.submit(runtime, actor, 'task', 'audio_import', {}, 'audio_source')
    assert runtime.run_once()
    saved = repo.job_records.get_job_run('local', job.id)
    assert saved.status == 'succeeded' and len(saved.output_refs) == 1
    record = repo.execution_records.list_artifact_records('local','task')[0]
    with wave.open(str(store.resolve_file(record.logical_ref))) as wav:
        assert wav.getnframes() == 4800
    with repo._connect() as conn:
        permit = conn.execute('SELECT children_json,state FROM device_permit').fetchone()
        assert permit['state'] == 'free' and permit['children_json'] == '[]'
    assert repo.lineage_records.list_transform_runs('local','task')[0].parameters['duration_ms'] == 100
    runtime.stop(0)


def test_all_media_helpers_refuse_missing_grant_before_starting_subprocess(tmp_path):
    from app.audio_timeline import render_audio_mix, render_stretched_audio, probe_audio_source
    from app.audio_waveform import audio_waveform
    from app.silence_edits import detect_silence_cuts
    from app.subtitle_alignment import recognize_subtitle_timing
    from app.task_audio import TaskAudio
    from app.artifact_store import ArtifactStore
    repo, actor, state, factory, build, media = case(tmp_path)
    with pytest.raises(TaskMediaRequired):
        TaskAudio(repo, ArtifactStore(tmp_path/'out'), tmp_path/'temp').publish('local','task',kind='audio_preview',
            parameters={},input_refs=[],operation='audio_mix',media_input={})
    with pytest.raises(PermissionError):
        render_audio_mix(None, 1, None, tmp_path/'out.wav')
    with pytest.raises(PermissionError):
        render_stretched_audio(tmp_path/'none',0,1000,1,1000,tmp_path/'out.wav')
    with pytest.raises(TaskMediaRequired):
        probe_audio_source(tmp_path/'none')
    with pytest.raises(PermissionError):
        audio_waveform(tmp_path/'none',tmp_path/'cache')
    with pytest.raises(PermissionError):
        detect_silence_cuts(tmp_path/'none',1)
    with pytest.raises(PermissionError):
        recognize_subtitle_timing(None,tmp_path/'none','zh-CN',tmp_path)


@pytest.mark.parametrize('dimension', ['sample_rate', 'channels', 'duration_seconds', 'saved_metadata'])
def test_unknown_and_known_source_probe_rejects_before_dsp(tmp_path, monkeypatch, dimension):
    import wave
    import shutil
    import app.audio_timeline as timeline
    from app.host_resource_probes import HostProcessProbe
    if not shutil.which('ffprobe'):
        pytest.skip('FFprobe required for synthetic bounded probe')
    source=tmp_path/'source.wav'
    with wave.open(str(source),'wb') as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(48000)
        wav.writeframes(b'\0\0'*2*4800)
    repo, actor, state, factory, build, media = case(tmp_path)
    original_facts=media.facts
    def facts(*args):
        data, resources=original_facts(*args)
        spec={'path':str(source),'duration_seconds':None,'sample_rate':None,'channels':None}
        if dimension == 'saved_metadata':
            spec['sample_rate']=24000
        else:
            key={'sample_rate':'source_sample_rate_limit','channels':'source_channels_limit','duration_seconds':'source_duration_limit_seconds'}[dimension]
            resources[key]={'sample_rate':16000,'channels':1,'duration_seconds':.05}[dimension]
        resources['inputs']=[spec]
        return data,resources
    media.facts=facts
    dsp=[]
    original_command=timeline._run_granted_audio_command
    def command(*args,**kwargs):
        dsp.append(args[2][0])
        return original_command(*args,**kwargs)
    monkeypatch.setattr(timeline,'_run_granted_audio_command',command)
    def operation(job,event,actor,context):
        graph=timeline.narration_audio_timeline('workspace://source.wav',.1)
        timeline.render_audio_mix(graph,.1,lambda ref:source,tmp_path/'mixed.wav',
            scheduler=context.scheduler,grant=context.grant,cancel_event=context.cancel_event,
            deadline_monotonic=context.deadline_monotonic,max_output_bytes=context.max_output_bytes,threads=context.threads)
        return {}
    media.audio_ingress.execute=operation
    runtime=build(media)
    runtime.scheduler.processes=HostProcessProbe()
    job=media.submit(runtime,actor,'task','audio_listen',{},'audio_listen')
    assert runtime.run_once()
    assert repo.job_records.get_job_run('local',job.id).status == 'failed'
    assert dsp == ['ffprobe']
    assert not (tmp_path/'mixed.wav').exists()
    runtime.stop(0)


def test_picture_preview_uses_parent_grant_and_real_media_renderer(tmp_path, monkeypatch):
    import app.main as main
    import subprocess
    import wave
    import shutil
    from app.artifact_store import ArtifactStore
    from app.host_resource_probes import HostBudget, HostProcessProbe, HostResourceProbe, HostCapacity
    from app.montage import MontageRenderer, CreationTaskMontagePlan, MontageClip, NarrationCue, creation_task_montage_plan_to_payload
    from app.task_audio import TaskAudio
    from _media_preview_test_fixtures import configure_synthetic_media_budgets
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        pytest.skip('FFmpeg required for synthetic picture verification')
    source=tmp_path/'source.mp4'
    subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i','color=c=blue:s=64x64:r=25:d=1','-pix_fmt','yuv420p',str(source)],
                   capture_output=True,check=True,timeout=5)
    voice=tmp_path/'voice.wav'
    with wave.open(str(voice),'wb') as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(24000)
        wav.writeframes(b'\0\0'*24000)
    plan=CreationTaskMontagePlan(id='montage',workspace_id='local',task_id='task',script_id='script',script_title='fixture',
        status='ready',cues=[NarrationCue('cue','section','',1)],
        clips=[MontageClip('clip','cue','asset','segment',str(source),0,1,0,1,1,[],False)],
        duration_seconds=1,low_confidence_clip_count=0,aspect_ratio='1:1')
    renderer=MontageRenderer(tmp_path/'render-output')
    with pytest.raises(PermissionError):
        renderer.render(plan,voice,job_staging_path=tmp_path/'ungranted')
    monkeypatch.setattr('app.montage.sample_host_capacity',lambda:HostCapacity(8,7,8*1024**3,0))
    repo,actor,state,factory,build,media=case(tmp_path)
    store=ArtifactStore(tmp_path/'output')
    def render(workspace,task_id,inputs,output,context):
        state['picture_calls']=state.get('picture_calls',0)+1
        renderer.render(plan,voice,job_staging_path=output.parent,subtitle_tracks=[],scheduler=context.scheduler,
            grant=context.grant,cancel_event=context.cancel_event,deadline_monotonic=context.deadline_monotonic,
            threads=context.threads,max_output_bytes=context.max_output_bytes)
        (output.parent/'preview.mp4').replace(output)
    audio=TaskAudio(repo,store,tmp_path/'temp',picture_renderer=render)
    original_facts=media.facts
    def facts(*args):
        current,resources=original_facts(*args)
        return current,{'kind':'creation_render','execution_mode':'cpu_ffmpeg','duration_seconds':1,
            'width_px':1080,'height_px':1080,'input_bytes':source.stat().st_size+voice.stat().st_size,
            'clip_count':1,'overlay_count':0,'max_output_bytes':2000000,'threads':1,'timeout_seconds':30}
    media.facts=facts
    def operation(job,event,actor,context):
        record=audio.publish('local','task',kind='color_preview',parameters={'side':'after'},input_refs=[],suffix='.mp4',
            operation='picture_preview',media_input={'plan':creation_task_montage_plan_to_payload(plan),'subtitle_tracks':[]},execution=(context,job,event,actor))
        return {'video_url':'/synthetic-preview','artifact_id':record.id}
    media.visual_preview=SimpleNamespace(execute=operation,validate_result=media.audio_ingress.validate_result)
    configure_synthetic_media_budgets(monkeypatch, main)
    runtime=build(media)
    runtime.scheduler.processes=HostProcessProbe()
    runtime.scheduler.resources=HostResourceProbe(repo.database_path, disk_paths=(tmp_path,), budget=HostBudget(
        100, 1, 2**63, 0, 2**63, 32*1024**2, sample_seconds=.01,
        cpu_render=replace(main._device_operation_budget("cpu_render"),running_cpu_policy=_render_budget().running_cpu_policy)),
        memory_monitor=IsolatedMemoryMonitor())
    job=media.submit(runtime,actor,'task','visual_edit_preview',{},'edit_preview')
    assert runtime.run_once()
    saved=repo.job_records.get_job_run('local',job.id)
    assert saved.status == 'succeeded', saved.failure_reason
    assert state['picture_calls'] == 1
    assert store.resolve_file(saved.output_refs[0]).stat().st_size > 0
    assert repo.lineage_records.list_transform_runs('local','task')[0].parameters['duration_ms'] == 1000
    runtime.stop(0)


def _visual_scope_case(tmp_path, monkeypatch, *, fade_out=0, lock_first=True,
                       source_filter="color=blue:s=64x64:r=30:d=6", short_candidate=False, aspect_ratio='1:1'):
    import json
    import subprocess
    from dataclasses import asdict
    from fastapi.testclient import TestClient
    import app.main as main
    from app.artifact_store import ArtifactStore
    from app.audio_timeline import AudioTimeline, TimelineAudioClip, TimelineAudioTrack
    from app.host_resource_probes import HostBudget, HostProcessProbe, HostResourceProbe
    from app.montage import CreationTaskMontagePlan, MontageClip, MontageRenderer, NarrationCue, creation_task_montage_plan_to_payload
    from app.production import MaterialAsset, MaterialSegment
    from app.creation.contracts import SubtitleCue, SubtitleTrack, TimelineVersion
    from app.task_audio import TaskAudio
    from _media_preview_test_fixtures import configure_synthetic_media_budgets, synthetic_wav_bytes
    configure_synthetic_media_budgets(monkeypatch, main)
    repo, actor, _state, _factory, build, media = case(tmp_path)
    repo.video_library_path.mkdir(exist_ok=True)
    source = repo.video_library_path/'source.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', source_filter,
        '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', str(source)],
        check=True, capture_output=True, timeout=5)
    voice = repo.video_library_path/'voice.wav'
    voice.write_bytes(synthetic_wav_bytes(8))
    references = []
    for asset_id, path, seconds, media_type in [('asset', source, 6, 'video'), ('voice', voice, 8, 'audio')]:
        repo._save_asset(MaterialAsset(id=asset_id, workspace_id='local', file_name=path.name, path=str(path),
            size_bytes=path.stat().st_size, modified_at=datetime.fromtimestamp(path.stat().st_mtime, timezone.utc),
            duration_seconds=seconds, usage_role='b_roll', review_status='approved', analysis_status='ready',
            media_type=media_type, owner_user_id=actor.member_id,
            segments=[MaterialSegment(id=asset_id+'-segment', asset_id=asset_id, start_seconds=0, end_seconds=seconds,
                description='synthetic source', review_status='approved')]))
        reference = repo.workspace_media_reference_for_asset('local', asset_id)
        references.append(reference)
        with repo._connect() as conn:
            repo._claim_workspace_media_reference(conn, workspace_id='local', reference=reference)
    clips, at = [], 0
    for index in range(2 if short_candidate else 21):
        length = (2 if short_candidate else 6) if index == 1 else 1
        clips.append(MontageClip(f'clip_{index}', f'cue_{index}', 'asset', 'asset-segment', references[0],
            0, length, at, at+length, 1, [], False, locked=lock_first and index == 0,
            transition_in_seconds=.2 if index == 1 and not short_candidate else 0,
            visual_effects={'fade_out_seconds':fade_out} if index == 1 else {}))
        at += length
    graph = AudioTimeline(tracks=[TimelineAudioTrack(id='voice', name='voice', role='narration', locked=True,
        clips=[TimelineAudioClip(id='voice-clip', name='voice', source_ref=references[1], source_start_ms=0,
            source_end_ms=8000, timeline_start_ms=0, locked=True, fade_in_ms=400, fade_out_ms=400)])])
    plan = CreationTaskMontagePlan('montage', 'local', 'task', 'script', 'scope fixture', 'ready',
        [NarrationCue(f'cue_{index}', f'section_{index}', '', clip.timeline_end_seconds-clip.timeline_start_seconds)
         for index, clip in enumerate(clips)], clips, at, 0, aspect_ratio=aspect_ratio, audio_timeline=graph, narration_audio_path=references[1],
        graphic_overlays=[] if short_candidate else [
                          {'kind':'text', 'id':'in-window', 'text':'fixture', 'start_seconds':2, 'end_seconds':3, 'font_family':'Arial'},
                          {'kind':'text', 'id':'outside', 'text':'outside', 'start_seconds':9, 'end_seconds':10, 'font_family':'Arial'}])
    payload = creation_task_montage_plan_to_payload(plan)
    with repo._connect() as conn:
        task = repo.task_records.get_creation_task('local', 'task')
        task.montage_plan_id = plan.id
        task.stage = 'montage'
        task.owner_user_id = actor.member_id
        conn.execute("UPDATE creation_tasks SET payload=? WHERE workspace_id='local' AND id='task'",
            (json.dumps(asdict(task), default=str),))
    repo.montage_plan_adoption.save_creation_task_montage_plan('local', 'task', plan.id, payload)
    payload = repo.get_creation_task_montage_plan('local', 'task')
    repo.timeline_records.create_timeline_version(TimelineVersion('timeline', 'local', 'task', None, 1, {'montage':payload}, None))
    selected_budget = main._device_host_budget()
    monkeypatch.setattr(main, '_device_host_budget', lambda: replace(selected_budget, clip_preview=selected_budget.cpu_render))
    store = ArtifactStore(tmp_path/'output')
    monkeypatch.setattr(main, 'production_repo', repo)
    monkeypatch.setattr(main, 'artifact_store', store)
    monkeypatch.setattr(main, 'settings', replace(main.settings,
        video_output_path=str(tmp_path/'output'), temporary_root_path=str(tmp_path/'temp')))
    subtitle_ref, transform_id = main._publish_subtitle_text(
        workspace_id='local', task_id='task', proposal_id='scope-fixture', kind='subtitle_text_edit',
        input_refs=['timeline:timeline'],
        content='1\n00:00:02,000 --> 00:00:03,000\ninside\n\n2\n00:00:09,000 --> 00:00:10,000\noutside\n',
        engine='synthetic-fixture', parameters={'timeline_version_id':'timeline'})
    track = SubtitleTrack('subtitles', 'local', 'task', 'timeline', 'en-US', None,
        {'font_family':'Arial', 'font_size':32, 'enabled':True},
        [SubtitleCue('inside', None, 'inside', 2, 3)] + (
            [] if short_candidate else [SubtitleCue('outside', None, 'outside', 9, 10)]),
        'timeline', None, subtitle_ref, transform_id, 'valid')
    repo.subtitle_records.create_subtitle_track(track)
    service = TaskAudio(repo, store, tmp_path/'temp', picture_renderer=main._picture_preview_renderer().render_picture_input)
    monkeypatch.setattr(main, 'montage_renderer', MontageRenderer(tmp_path/'render'))
    monkeypatch.setattr(main, '_task_audio', lambda:service)
    monkeypatch.setattr(main, '_require_permit_actor', lambda *args:actor)
    monkeypatch.setattr(ContentIdentityHttpAdapter, 'assistant_member', lambda adapter, *args:actor.member_id)
    monkeypatch.setattr(main, 'current_workspace_id', lambda request:'local')
    media.facts = main._task_media_facts
    from app.media.clip_preview import ClipPreviewExecutor
    media.visual_preview = main._visual_preview_use_case()
    media.exact_preview = main._exact_preview_use_case()
    media.command_preview = main._command_preview_use_case()
    media.compound_selection = main._compound_edit_use_case()
    media.clip_preview = ClipPreviewExecutor(main._clip_preview_use_case(),service)
    runtime = build(media)
    runtime.scheduler.processes = HostProcessProbe()
    runtime.scheduler.resources = HostResourceProbe(repo.database_path, disk_paths=(tmp_path,), budget=HostBudget(
        100, 1, 2**63, 0, 2**63, 32*1024**2, sample_seconds=.01,
        cpu_render=replace(main._device_operation_budget("cpu_render"),running_cpu_policy=_render_budget().running_cpu_policy), clip_preview=main._device_operation_budget("clip_preview"), cpu_audio=main._device_operation_budget("cpu_audio")),memory_monitor=IsolatedMemoryMonitor())
    monkeypatch.setattr(main, '_creation_runtime', lambda:runtime)
    monkeypatch.setattr(main, 'device_runtime', runtime)
    return main, repo, actor, media, runtime, TestClient(main.app), payload, track, store


def test_audible_candidate_seals_only_the_selected_window_and_rechecks_audio(tmp_path, monkeypatch):
    from uuid import uuid4

    main, repo, _actor, media, runtime, client, original, _track, _store = _visual_scope_case(tmp_path, monkeypatch)
    root = "/api/creation-tasks/task/timeline/candidates"
    candidate = str(uuid4())
    base = {"expected_timeline_version_id": "timeline", "expected_timeline_sequence": 1}
    try:
        assert client.post(root, json={**base, "candidate_id": candidate}).status_code == 200
        edited = client.post(f"{root}/{candidate}/edits/exact", json={
            **base, "request_id": str(uuid4()), "operation_type": "ChangeCrop",
            "clip_id": "clip_1", "fit_mode": "fill", "crop_x": .35, "crop_y": .5,
        })
        assert edited.status_code == 200, edited.text
        version = edited.json()["version"]
        unsupported = client.post(f"{root}/{candidate}/previews", json={
            "expected_timeline_version_id": version["id"], "expected_timeline_sequence": version["sequence"],
            "request_id": str(uuid4()), "whole_candidate": True,
        })
        assert unsupported.status_code == 409 and "5 秒" in unsupported.json()["detail"]
        request = {"expected_timeline_version_id": version["id"], "expected_timeline_sequence": version["sequence"],
            "request_id": str(uuid4()), "clip_id": "clip_1", "with_audio": True}
        submitted = client.post(f"{root}/{candidate}/previews", json=request)
        assert submitted.status_code == 202, submitted.text
        receipt = submitted.json()
        assert not receipt["silent"] and receipt["status"] == "queued"
        assert (receipt["timeline_start_seconds"], receipt["timeline_end_seconds"]) == (1, 6)
        assert client.post(f"{root}/{candidate}/previews", json=request).json() == receipt
        assert client.post(f"{root}/{candidate}/previews", json={**request, "with_audio": False}).status_code == 409
        _, event = media.read("local", receipt["job_id"])
        facts, resources = event["input_facts"], event["resources"]
        assert facts["window_frames"] == [30, 180]
        assert resources["kind"] == "creation_render" and resources["duration_seconds"] == 5
        assert resources["audio_mix"]["input_count"] == 1
        plan = facts["picture_input"]["plan"]
        shot, = plan["clips"]
        assert (shot["crop_x"], shot["timeline_start_seconds"], shot["timeline_end_seconds"],
                shot["source_end_seconds"], shot["transition_in_seconds"]) == (.35, 0, 5, 5, 0)
        audio, = plan["audio_timeline"]["tracks"][0]["clips"]
        assert (audio["source_start_ms"], audio["source_end_ms"], audio["timeline_start_ms"],
                audio["envelope_offset_ms"], audio["envelope_duration_ms"]) == (1000, 6000, 0, 1000, 8000)
        source, = facts["audio_sources"]
        assert source["reference"] == audio["source_ref"]
        assert plan["graphic_overlays"] == [] and facts["picture_input"]["subtitle_tracks"] == []
        assert repo.get_creation_task_montage_plan("local", "task") == original
        voice = repo.video_library_path / "voice.wav"
        voice.write_bytes(voice.read_bytes() + b"\x00")
        stale = client.get(receipt["result_url"])
        assert stale.status_code == 200 and stale.json()["status"] == "stale"
        assert stale.json()["video_url"] is None
    finally:
        runtime.stop(0)
        client.close()


def test_whole_candidate_replays_only_its_complete_picture_and_audio(tmp_path, monkeypatch):
    from uuid import uuid4

    main, repo, _actor, media, runtime, client, original, track, _store = _visual_scope_case(
        tmp_path, monkeypatch, lock_first=False, short_candidate=True)
    root = "/api/creation-tasks/task/timeline/candidates"
    candidate = str(uuid4())
    path = f"{root}/{candidate}"
    binding = {"expected_timeline_version_id": "timeline", "expected_timeline_sequence": 1}
    try:
        assert client.post(root, json={**binding, "candidate_id": candidate}).status_code == 200
        for index, x in enumerate((.35, .8)):
            edited = client.post(f"{path}/edits/exact", json={
                **binding, "request_id": str(uuid4()), "operation_type": "ChangeCrop",
                "clip_id": f"clip_{index}", "fit_mode": "fill", "crop_x": x, "crop_y": .5,
            })
            assert edited.status_code == 200, edited.text
            version = edited.json()["version"]
            binding = {"expected_timeline_version_id": version["id"], "expected_timeline_sequence": version["sequence"]}
        request = {**binding, "request_id": str(uuid4()), "whole_candidate": True}
        assert client.post(f"{path}/previews", json={**request, "clip_id": "clip_0"}).status_code == 422
        submitted = client.post(f"{path}/previews", json=request)
        assert submitted.status_code == 202, submitted.text
        receipt = submitted.json()
        assert receipt["whole_candidate"] and receipt["clip_count"] == 2 and not receipt["silent"]
        assert (receipt["timeline_start_seconds"], receipt["timeline_end_seconds"]) == (0, 3)
        assert receipt["clip_id"] is receipt["source_start_seconds"] is receipt["source_end_seconds"] is None
        assert client.post(f"{path}/previews", json=request).json() == receipt
        assert client.post(f"{path}/previews", json={
            **binding, "request_id": request["request_id"], "clip_id": "clip_0",
        }).status_code == 409
        latest = f"{path}/versions/{version['id']}/previews"
        params = {"sequence": version["sequence"]}
        assert client.get(latest, params={**params, "whole_candidate": True}).json()["preview"] == receipt
        assert client.get(latest, params={**params, "clip_id": "clip_0"}).json()["preview"] is None

        _job, event = media.read("local", receipt["job_id"])
        facts, resources = event["input_facts"], event["resources"]
        assert facts["window_frames"] == [0, 90] and facts["formal_base_version_id"] == "timeline"
        assert resources["kind"] == "creation_render" and resources["duration_seconds"] == 3
        assert resources["audio_mix"]["input_count"] == 1
        picture = facts["picture_input"]
        assert [clip["crop_x"] for clip in picture["plan"]["clips"]] == [.35, .8]
        assert [(clip["timeline_start_seconds"], clip["timeline_end_seconds"])
            for clip in picture["plan"]["clips"]] == [(0, 1), (1, 3)]
        audio, = picture["plan"]["audio_timeline"]["tracks"][0]["clips"]
        assert (audio["timeline_start_ms"], audio["source_end_ms"]) == (0, 3000)
        assert picture["subtitle_tracks"][0]["id"] == track.id
        assert repo.get_creation_task_montage_plan("local", "task") == original
        with repo._connect() as conn:
            assert conn.execute("SELECT count(*) FROM device_work_requests").fetchone()[0] == 1
        assert client.get(f"/api/creation-tasks/task/media-jobs/{receipt['job_id']}").status_code == 404

        budget = main._device_host_budget()
        with monkeypatch.context() as smaller:
            smaller.setattr(main, "_device_host_budget",
                lambda: replace(budget, cpu_render=replace(budget.cpu_render, max_clip_count=1)))
            blocked = client.post(f"{path}/previews", json={**request, "request_id": str(uuid4())})
            assert blocked.status_code == 409 and "预览范围" in blocked.json()["detail"]
        video = repo.video_library_path / "source.mp4"
        video.write_bytes(video.read_bytes() + b"\x00")
        assert client.get(receipt["result_url"]).json()["status"] == "stale"
        assert client.get(receipt["result_url"] + "/video").status_code == 409
    finally:
        runtime.stop(0)
        client.close()


def test_candidate_clip_preview_uses_separate_granted_outputs_and_rejects_public_jobs(tmp_path, monkeypatch):
    import json
    import subprocess
    from uuid import uuid4

    from app.host_resource_probes import HostResourceDecision

    main, repo, actor, media, runtime, client, original, _track, store = _visual_scope_case(
        tmp_path, monkeypatch, source_filter="testsrc2=s=96x64:r=30:d=6")
    task_url = "/api/creation-tasks/task"
    root = task_url + "/timeline/candidates"
    clip_id = "clip_1"

    def binding(version):
        return dict(expected_timeline_version_id=version["id"], expected_timeline_sequence=version["sequence"])

    def ok(response, status=200):
        assert response.status_code == status, response.text
        return response.json()

    def edit(candidate, version, x):
        return ok(client.post(f"{root}/{candidate}/edits/exact", json={
            **binding(version), "request_id": str(uuid4()), "operation_type": "ChangeCrop",
            "clip_id": clip_id, "fit_mode": "fill", "crop_x": x, "crop_y": .5,
        }))["version"]

    def submit(candidate, version, request_id=None):
        return ok(client.post(f"{root}/{candidate}/previews", json={
            **binding(version), "request_id": request_id or str(uuid4()), "clip_id": clip_id,
        }), 202)

    def read(result):
        return ok(client.get(result["result_url"]))

    def latest(candidate, version):
        path = f"{root}/{candidate}/versions/{version['id']}/previews"
        return client.get(path, params={"sequence": version["sequence"], "clip_id": clip_id})

    try:
        a, b = str(uuid4()), str(uuid4())
        for candidate in (a, b):
            ok(client.post(root, json={"candidate_id": candidate, **binding({"id": "timeline", "sequence": 1})}))
        a_version = edit(a, {"id": "timeline", "sequence": 1}, .35)
        b_version = edit(b, {"id": "timeline", "sequence": 1}, .8)
        request_id = str(uuid4())
        pending = submit(a, a_version, request_id)
        assert pending["status"] == "queued" and pending["video_url"] is None
        assert submit(a, a_version, request_id)["job_id"] == pending["job_id"]
        public_job = f"{task_url}/media-jobs/{pending['job_id']}"
        before = repo.job_records.list_creation_job_request_states("local", pending["job_id"])
        with monkeypatch.context() as isolated:
            def unexpected_runtime():
                pytest.fail("public candidate job request acquired the runtime")
            isolated.setattr(main, "_creation_runtime", unexpected_runtime)
            assert client.get(public_job).status_code == 404
            assert client.get(public_job + "/outputs/1").status_code == 404
            assert client.post(public_job + "/cancel").status_code == 404
            assert client.post(public_job + "/retry").status_code == 404
            assert ok(client.get(f"{task_url}/media-jobs"))["items"] == []
            assert client.get(f"{task_url}/media-jobs", params={"cursor": pending["job_id"]}).status_code == 404
        assert repo.job_records.list_creation_job_request_states("local", pending["job_id"]) == before
        memory = {"actual": 6360989696, "minimum": 857522176, "passed": True}
        probe = runtime.scheduler.resources
        with monkeypatch.context() as isolated:
            isolated.setattr(probe, "admit", lambda request: HostResourceDecision(
                False, request.resources, {"available_memory_bytes": memory}, "memory_recovery_stabilizing"))
            assert not runtime.run_once()
        waiting = read(pending)["resource_wait"]
        assert waiting["context"] == "pending_request"
        assert (waiting["job_id"], waiting["device_request_id"], waiting["base_version_id"]) == (
            pending["job_id"], before[0]["id"], a_version["id"])
        assert waiting["checked_at"] and waiting["observed_interval_seconds"] is None
        assert waiting["checks"] == [{"metric": "available_memory_bytes", "unit": "bytes", "maximum": None, **memory}]
        assert "稳定窗口" in waiting["summary"]
        later_checks = {"swap_used_bytes": {"actual": 17957978112, "maximum": 16342122496, "passed": False}}
        later_requests = []

        def refuse_after_first_check(request):
            later_requests.append(request.id)
            return HostResourceDecision(False, request.resources, later_checks, "historical_swap_refusal")

        # Replay a different refusal on the same request without making swap a live gate.
        with monkeypatch.context() as isolated:
            isolated.setattr(probe, "admit", refuse_after_first_check)
            assert not runtime.run_once()
        assert later_requests == [waiting["device_request_id"]]
        assert read(pending)["resource_wait"] == waiting
        assert waiting["repair_action"] == "保留原预览请求，查询该请求的当前状态。"
        assert ok(latest(a, a_version))["preview"]["resource_wait"] == waiting
        assert runtime.run_once()
        historical = read(pending)["resource_wait"]
        assert historical["context"] == "history"
        assert historical["observation_id"] == waiting["observation_id"]
        assert historical["checked_at"] == waiting["checked_at"]
        compare = submit(b, b_version)
        assert runtime.run_once()
        assert ok(latest(a, a_version))["preview"] == read(pending)
        assert ok(latest(b, b_version))["preview"] == read(compare)
        assert read(compare)["resource_wait"] is None
        first_frames = []
        for result, version in ((pending, a_version), (compare, b_version)):
            done = read(result)
            assert done["status"] == "succeeded", done
            assert done["version_id"] == version["id"]
            assert done["silent"] and (done["timeline_start_seconds"], done["timeline_end_seconds"]) == (1, 6)
            assert (done["source_start_seconds"], done["source_end_seconds"]) == (0, 5)
            job, event = media.read("local", done["job_id"])
            resources = event["resources"]
            assert (resources["kind"], resources["clip_count"], resources["output_count"]) == ("task_clip_preview", 1, 2)
            assert resources["silent"] and resources["duration_seconds"] == 5
            assert resources["overlay_count"] == 0 and "audio_mix" not in resources
            result_event = repo.execution_records.get_task_event("local", f"event_{job.id}_result")
            record = repo.execution_records.get_artifact_record("local", result_event.payload["result"]["candidate_artifact_id"])
            path = store.resolve_file(record.logical_ref)
            video = client.get(done["video_url"])
            assert video.status_code == 200 and video.content == path.read_bytes()
            assert client.get(f"{task_url}/visual/artifacts/{record.id}").status_code == 404
            metadata = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries",
                "format=duration:stream=codec_type", "-of", "json", str(path)]))
            assert float(metadata["format"]["duration"]) == pytest.approx(5, abs=.05)
            assert [stream["codec_type"] for stream in metadata["streams"]] == ["video"]
            frame = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(path),
                "-frames:v", "1", "-f", "framemd5", "-"]).splitlines()[-1]
            first_frames.append(frame.split(b",")[-1].strip())
        assert first_frames[0] != first_frames[1]
        saved_preview = read(compare)
        saved_video = client.get(saved_preview["video_url"]).content
        operation_budget = main._device_operation_budget
        with monkeypatch.context() as retired:
            retired.setattr(main, "_device_operation_budget",
                lambda operation: None if operation == "clip_preview" else operation_budget(operation))
            assert ok(latest(b, b_version))["preview"] == saved_preview
            assert client.get(saved_preview["video_url"]).content == saved_video
        assert client.get(compare["result_url"].replace(b, a)).status_code == 404
        assert client.get(compare["result_url"].replace(b_version["id"], a_version["id"])).status_code == 404
        plan = repo.plan_records.get_creation_plan("local", "plan")
        sibling = CreationTask("sibling", "local", "sibling-plan", "other work", "knowledge_explanation",
            owner_user_id=actor.member_id)
        repo.plan_confirmation.confirm_creation_plan(replace(plan, id=sibling.plan_id), sibling,
            verified_owner_user_id=actor.member_id)
        assert client.get(compare["result_url"].replace("/task/", "/sibling/")).status_code == 404
        members = LocalMemberService(repo.database_path)
        member, _token = members.join(members.create_invite_code(), "reader")
        with monkeypatch.context() as isolated:
            isolated.setattr(main, "_require_permit_actor", lambda *args: CreationExecutionActor("local", member.member_id))
            assert client.get(compare["result_url"]).status_code == 404
            assert client.get(pending["result_url"]).status_code == 404
        with monkeypatch.context() as isolated:
            isolated.setattr(media, "verify_identity", lambda actor: "unauthorized")
            assert client.get(compare["result_url"] + "/video").status_code == 404

        to_cancel = submit(b, b_version)
        cancelled = ok(client.post(to_cancel["result_url"] + "/cancel"))
        assert cancelled["status"] == "cancelled" and cancelled["video_url"] is None
        assert read(compare)["status"] == "succeeded"

        over_budget = submit(b, b_version)
        probe = runtime.scheduler.resources
        with monkeypatch.context() as isolated:
            isolated.setattr(probe, "budget", replace(probe.budget,
                clip_preview=replace(probe.budget.clip_preview, max_input_bytes=1)))
            assert not runtime.run_once()
            refused = read(over_budget)
            assert refused["waiting_reason"] == "declared_resources_exceed_budget"
            assert refused["status"] == "queued" and refused["video_url"] is None
        assert ok(client.post(over_budget["result_url"] + "/cancel"))["status"] == "cancelled"

        in_flight = submit(a, a_version)
        complete = runtime.scheduler.complete_unit
        saved = None

        def complete_after_edit(grant, **kwargs):
            nonlocal saved
            observe = runtime.scheduler._observe_grant

            def edit_after_observation(grant):
                nonlocal saved
                observation = observe(grant)
                # Only the scheduler's local commit check sees this new head.
                assert grant.owner_id == in_flight["job_id"]
                assert observation[2] == "ready"
                saved = edit(a, a_version, .4)
                return observation

            with monkeypatch.context() as isolated:
                isolated.setattr(runtime.scheduler, "_observe_grant", edit_after_observation)
                return complete(grant, **kwargs)

        monkeypatch.setattr(runtime.scheduler, "complete_unit", complete_after_edit)
        assert runtime.run_once()
        assert saved is not None
        assert ok(client.get(f"{root}/{a}"))["head_version_id"] == saved["id"]
        job, _event = media.read("local", in_flight["job_id"])
        assert job.status == "failed" and job.failure_reason == "stale_candidate_preview"
        assert job.output_refs == []
        with pytest.raises(KeyError):
            repo.execution_records.get_task_event("local", f"event_{job.id}_verified")
        assert read(in_flight)["status"] == read(pending)["status"] == "stale"
        assert latest(a, a_version).status_code == 409
        assert ok(latest(a, saved))["preview"] is None
        assert client.get(pending["result_url"] + "/video").status_code == 409
        assert read(compare)["status"] == "succeeded"
        assert repo.get_creation_task_montage_plan("local", "task") == original
        assert repo.task_records.get_creation_task("local", "task").current_timeline_version_id == "timeline"
        assert not repo.edit_records.list_edit_proposals("local", "task")
        assert not repo.edit_records.list_edit_operations("local", "task")
    finally:
        runtime.stop(0)


@pytest.mark.parametrize('route', ['visual', 'exact'])
def test_color_preview_on_21_shots_renders_only_representative_silent_window(tmp_path, monkeypatch, route):
    import json
    import subprocess
    main, repo, actor, media, runtime, client, original, _track, store = _visual_scope_case(tmp_path, monkeypatch)
    try:
        payload = {'clip_ids':['clip_20', 'clip_1'], 'effects':{'exposure':.15}}
        if route == 'visual':
            path = '/api/creation-tasks/task/visual/preview'
            payload['base_version_id'] = 'timeline'
        else:
            path = '/api/creation-tasks/task/edits/exact/preview'
            payload.update(operation_type='AdjustVisualEffects', expected_timeline_version_id='timeline', expected_timeline_sequence=1)
        queued = client.post(path, json=payload)
        assert queued.status_code == 202, queued.text
        job_id = queued.json()['job_id']
        _job, event = media.read('local', job_id)
        resources = event['resources']
        assert event['arguments']['_media_kind'] == 'clip_preview'
        assert resources['duration_seconds'] == 5 and resources['clip_count'] == 1
        assert resources['silent'] is True and resources['overlay_count'] == 0 and 'audio_mix' not in resources
        assert event['input_facts']['visual_preview']['selected_clip_ids'] == ['clip_1', 'clip_20']
        assert event['input_facts']['clip']['id'] == 'clip_1'
        assert resources['input_bytes'] == repo.resolve_clip_media_reference('local', 'asset', original['clips'][1]['source_path']).stat().st_size
        assert runtime.run_once()
        response = client.get(queued.json()['result_url'])
        assert response.status_code == 200, response.text
        done = response.json()
        assert done['status'] == 'succeeded', done
        proposal = done['result']['proposal']
        assert set(proposal['operation']['payload']['expected_clips']) == {'clip_1', 'clip_20'}
        assert '代表镜头 2' in proposal['preview']['after']['detail']
        assert '静音画面' in proposal['preview']['after']['detail'] and '未覆盖相邻转场' in proposal['preview']['after']['detail']
        records = [record for record in repo.execution_records.list_artifact_records('local', 'task') if record.producer_job_id == job_id]
        assert len(records) == 2
        for record in records:
            metadata = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries',
                'format=duration:stream=codec_type', '-of', 'json', str(store.resolve_file(record.logical_ref))]))
            assert float(metadata['format']['duration']) == pytest.approx(5, abs=.05)
            assert [stream['codec_type'] for stream in metadata['streams']] == ['video']
        assert repo.get_creation_task_montage_plan('local', 'task') == original
        assert repo.task_records.get_creation_task('local', 'task').current_timeline_version_id == 'timeline'
        locked = client.post(path, json={**payload, 'clip_ids':['clip_0']})
        assert locked.status_code == 409 and '锁定' in locked.text
        asset = repo.get_asset('local', 'asset')
        repo._save_asset(replace(asset, use_state='excluded'))
        with pytest.raises(PermissionError, match='素材使用状态'):
            main._task_media_facts('local', 'task', event['operation'], event['arguments'], actor)
    finally:
        runtime.stop(0)


@pytest.mark.parametrize('existing_fade', [False, True])
def test_long_fade_preview_seals_one_stable_linked_window_and_renders_its_tail(tmp_path, monkeypatch, existing_fade):
    import json
    import subprocess
    from dataclasses import asdict
    from app.montage import creation_task_montage_plan_from_payload, creation_task_montage_plan_to_payload
    main, repo, actor, media, runtime, client, original, track, store = _visual_scope_case(
        tmp_path, monkeypatch, fade_out=.4 if existing_fade else 0)
    failures = []
    original_execute = media.exact_preview.execute

    def execute(*args, **kwargs):
        try:
            return original_execute(*args, **kwargs)
        except Exception:
            import traceback
            failures.append(traceback.format_exc())
            raise

    monkeypatch.setattr(media.exact_preview, 'execute', execute)
    try:
        patch = {'fade_out_seconds':0 if existing_fade else .4}
        queued = client.post('/api/creation-tasks/task/edits/exact/preview', json={
            'operation_type':'AdjustVisualEffects', 'clip_ids':['clip_1'], 'effects':patch,
            'expected_timeline_version_id':'timeline', 'expected_timeline_sequence':1})
        assert queued.status_code == 202, queued.text
        job_id = queued.json()['job_id']
        _job, event = media.read('local', job_id)
        assert event['arguments']['_media_kind'] == 'picture_preview'
        assert event['resources']['clip_count'] == 1 and event['resources']['duration_seconds'] == 6
        assert event['resources']['overlay_count'] == 1 and event['resources']['audio_mix']['input_count'] == 1
        assert event['input_facts']['audio_mix_candidates'] == event['resources']['audio_mix_candidates']
        assert main._task_media_facts('local', 'task', event['operation'], event['arguments'], actor) == (
            event['input_facts'], event['resources'])
        plan = creation_task_montage_plan_from_payload(original)
        before_tracks = asdict(track)
        first = main._visual_preview_projection(plan, ['clip_1'], patch, [track])[2]
        second = main._visual_preview_projection(plan, ['clip_1'], patch, [track])[2]
        for (candidate, tracks), (again, again_tracks) in zip(first, second, strict=True):
            assert creation_task_montage_plan_to_payload(candidate) == creation_task_montage_plan_to_payload(again)
            assert [asdict(item) for item in tracks] == [asdict(item) for item in again_tracks]
            assert len(candidate.clips) == 1 and candidate.clips[0].id == 'clip_1'
            assert candidate.clips[0].timeline_start_seconds == 0 and candidate.clips[0].transition_in_seconds == 0
            audio = candidate.audio_timeline.tracks[0].clips[0]
            assert (audio.source_start_ms, audio.source_end_ms, audio.timeline_start_ms) == (1000, 7000, 0)
            assert (audio.envelope_offset_ms, audio.envelope_duration_ms) == (1000, 8000)
            assert [(item['id'], item['start_seconds'], item['end_seconds']) for item in candidate.graphic_overlays] == [('in-window', 1, 2)]
            assert [(cue.id, cue.start_seconds, cue.end_seconds) for cue in tracks[0].cues] == [('inside', 1, 2)]
        assert creation_task_montage_plan_to_payload(plan) == original and asdict(track) == before_tracks
        assert runtime.run_once()
        response = client.get(queued.json()['result_url'])
        assert response.status_code == 200, response.text
        done = response.json()
        if done['status'] != 'succeeded' and failures:
            pytest.fail('\n\n'.join(failures), pytrace=False)
        assert done['status'] == 'succeeded', done
        assert '完整区间' in done['result']['proposal']['preview']['after']['detail']
        assert '未覆盖相邻转场' in done['result']['proposal']['preview']['after']['detail']
        inputs = [item for item in repo.execution_records.list_task_events('local', 'task')
                  if item.job_id == job_id and item.event_type == 'task_media_input']
        assert len(inputs) == 2
        records = [record for record in repo.execution_records.list_artifact_records('local', 'task') if record.producer_job_id == job_id]
        assert len(records) == 2
        for event_input in inputs:
            candidate = event_input.payload['media_input']['plan']
            assert len(candidate['clips']) == 1 and candidate['duration_seconds'] == 6
        for record in records:
            path = store.resolve_file(record.logical_ref)
            metadata = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries',
                'format=duration:stream=codec_type', '-of', 'json', str(path)]))
            assert float(metadata['format']['duration']) == pytest.approx(6, abs=.05)
            assert {stream['codec_type'] for stream in metadata['streams']} == {'video', 'audio'}
            raw = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(path), '-vf', 'scale=1:1',
                '-f', 'rawvideo', '-pix_fmt', 'rgb24', 'pipe:1'])
            assert len(raw) == 180*3
            event_input = next(item for item in inputs if item.payload['parameters']['side'] ==
                next(transform.parameters['side'] for transform in repo.lineage_records.list_transform_runs('local', 'task')
                     if record.logical_ref in transform.output_refs))
            has_fade = event_input.payload['media_input']['plan']['clips'][0]['visual_effects'].get('fade_out_seconds', 0) > 0
            assert (max(raw[-3:]) < 8) if has_fade else (raw[-1] > 240)
        assert repo.get_creation_task_montage_plan('local', 'task') == original
        assert repo.task_records.get_creation_task('local', 'task').current_timeline_version_id == 'timeline'
    finally:
        runtime.stop(0)


def test_explicit_failed_retry_reuses_job_and_original_request(tmp_path):
    def action(state):
        if state['calls'] == 1:
            raise ValueError('synthetic known failure')
        return {'audio_url':'/saved-output'}
    repo,actor,state,factory,build,media=case(tmp_path,action=action)
    runtime=build(media)
    job=media.submit(runtime,actor,'task','audio_listen',{},'audio_listen')
    assert runtime.run_once()
    assert repo.job_records.get_job_run('local',job.id).status == 'failed'
    replay=media.submit(runtime,actor,'task','audio_listen',{},'audio_listen')
    assert replay.id == job.id and not runtime.run_once()
    with repo._connect() as conn:
        request_id=conn.execute('SELECT id FROM device_work_requests').fetchone()[0]
    runtime.scheduler.retry_existing(request_id,actor,reason='failed')
    assert runtime.run_once()
    assert repo.job_records.get_job_run('local',job.id).status == 'succeeded'
    with repo._connect() as conn:
        assert conn.execute('SELECT count(*) FROM job_runs').fetchone()[0] == 1
        assert conn.execute('SELECT count(*) FROM device_work_requests').fetchone()[0] == 1
    runtime.stop(0)


def test_partial_artifact_receipt_reuses_frozen_candidate_after_explicit_retry(tmp_path, monkeypatch):
    import shutil
    from app.artifact_store import ArtifactStore
    from app.host_resource_probes import HostProcessProbe
    from app.task_audio import TaskAudio
    if not shutil.which('ffprobe'):
        pytest.skip('FFprobe required for synthetic receipt recovery')
    repo,actor,state,factory,build,media=case(tmp_path)
    import subprocess
    movie=tmp_path/'receipt-source.mp4'
    subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i','color=c=blue:s=1080x1080:r=30:d=0.1',
        '-f','lavfi','-i','anullsrc=r=24000:cl=mono','-t','0.1','-c:v','libx264','-preset','ultrafast',
        '-pix_fmt','yuv420p','-c:a','aac',str(movie)],check=True,capture_output=True,timeout=5)
    def render(workspace,task_id,inputs,path,context):
        state['render_calls']=state.get('render_calls',0)+1
        shutil.copyfile(movie,path)
    audio=TaskAudio(repo,ArtifactStore(tmp_path/'output'),tmp_path/'temp',picture_renderer=render)
    original_facts=media.facts
    media.facts=lambda *args:(original_facts(*args)[0], {'kind':'creation_render','execution_mode':'cpu_ffmpeg',
        'threads':1,'max_output_bytes':65536,'timeout_seconds':30})
    def operation(job,event,actor,context):
        serial=str(state['render_calls'] if 'render_calls' in state else 0)
        # Fresh compiler IDs differ on the resumed invocation, but the render inputs are identical.
        inputs={'plan':{'id':'plan-'+serial,'duration_seconds':.1,'aspect_ratio':'1:1','cues':[{'id':'cue-'+serial}],
                       'clips':[{'id':'clip-'+serial,'cue_id':'cue-'+serial}]},'subtitle_tracks':[]}
        record=audio.publish('local','task',kind='audio_preview',parameters={'side':'after'},input_refs=[],
            operation='picture_preview',media_input=inputs,execution=(context,job,event,actor))
        return {'artifact_id':record.id}
    original_transform=repo.lineage_records.create_transform_run
    attempts={'count':0}
    def transform(value, **kwargs):
        attempts['count']+=1
        if attempts['count']==1:
            raise ValueError('synthetic crash after immutable artifact receipt')
        return original_transform(value, **kwargs)
    monkeypatch.setattr(repo.lineage_records,'create_transform_run',transform)
    media.visual_preview=SimpleNamespace(execute=operation,validate_result=media.audio_ingress.validate_result)
    runtime=build(media)
    runtime.scheduler.processes=HostProcessProbe()
    job=media.submit(runtime,actor,'task','visual_edit_preview',{},'edit_preview')
    assert runtime.run_once()
    assert repo.job_records.get_job_run('local',job.id).status=='failed' and state['render_calls']==1
    assert repo.execution_records.list_artifact_records('local','task') == []
    assert repo.lineage_records.list_transform_runs('local','task') == []
    with repo._connect() as conn:
        request_id=conn.execute('SELECT id FROM device_work_requests').fetchone()[0]
    runtime.scheduler.retry_existing(request_id,actor,reason='failed')
    assert runtime.run_once()
    assert repo.job_records.get_job_run('local',job.id).status=='succeeded' and state['render_calls']==1
    assert len(repo.execution_records.list_artifact_records('local','task'))==1
    assert len(repo.lineage_records.list_transform_runs('local','task'))==1
    runtime.stop(0)
