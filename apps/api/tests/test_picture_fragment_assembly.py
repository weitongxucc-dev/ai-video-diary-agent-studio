from pathlib import Path
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import subprocess
import sys
from threading import Event
import time
from types import SimpleNamespace

import pytest

from app.artifact_store import ArtifactStore
from app.creation.assembly_manifest import iter_picture_windows
from app.creation.contracts import TimelineVersion
from app.creation.editing.metadata_use_case import MetadataEditUseCase
from app.creation.execution_control import CreationExecutionControl
from app.creation.packet_copy_assembly import PacketCopyAssembly
from app.creation.picture_fragment_assembly import PictureFragmentAssembly
from app.creation_execution import CpuRenderGrantContext, CpuRenderLimits, submit_creation_stage
from app.device_scheduler import SubmissionIntent, SchedulePolicy
from app.host_resource_probes import CpuRenderBudget, HostBudget, HostResourceDecision, HostResourceProbe
from app.media.picture_preview import PicturePreviewRenderer
from app.montage import CreationTaskMontagePlan, MontageClip, MontageRenderer, NarrationCue, creation_task_montage_plan_to_payload
from app.packet_copy_policy import PacketCopyBudget, packet_publication_mode
from app.production import MaterialAsset, MaterialSegment
from app.task_audio import TaskAudio
from test_creation_execution import _narration_units_case


def _leaf_case(tmp_path, monkeypatch, *, aspect_ratio='16:9'):
    case = _narration_units_case(tmp_path, local_policy=True, duration_seconds=2)
    import app.creation_execution as execution_module
    original_next = execution_module.next_creation_intent
    def audio_setup(repository, scheduler, job, **kwargs):
        if repository.task_records.get_creation_task(job.workspace_id, job.task_id).narration_cache_key:
            return None
        return original_next(repository, scheduler, job, **kwargs)
    with monkeypatch.context() as setup:
        setup.setattr(execution_module, 'next_creation_intent', audio_setup)
        submit_creation_stage(case.execution, case.scheduler, case.job, case.actor)
        for _ in range(3):
            grant = case.scheduler.pick_and_grant()
            assert grant is not None
            case.executor.execute(grant, case.scheduler)
    source = tmp_path/'library'/'source.mp4'
    source.parent.mkdir(exist_ok=True)
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=size=64x64:rate=24:duration=1',
        '-an', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(source)], check=True)
    asset = case.repo._save_asset(MaterialAsset(id='source', workspace_id='local', file_name=source.name,
        path=str(source), size_bytes=source.stat().st_size,
        modified_at=datetime.fromtimestamp(source.stat().st_mtime, timezone.utc), duration_seconds=1,
        usage_role='b_roll', review_status='approved', analysis_status='ready', media_type='video', owner_user_id=case.actor.member_id,
        segments=[MaterialSegment(id='segment', asset_id='source', start_seconds=0, end_seconds=1,
            description='approved synthetic picture', review_status='approved')]))
    reference = case.repo.workspace_media_reference_for_asset('local', asset.id)
    with case.repo._connect() as conn:
        case.repo._claim_workspace_media_reference(conn, workspace_id='local', reference=reference)
    montage = CreationTaskMontagePlan(id='picture-window-plan', workspace_id='local', task_id=case.task_id,
        script_id=case.script_id, script_title='approved windows', status='ready',
        cues=[NarrationCue('cue', 'section_1', '窗口字幕', 2, subtitle_style={'font_family': 'PingFang SC' if sys.platform == 'darwin' else 'Noto Sans CJK SC'})], clips=[MontageClip(id='clip', cue_id='cue', asset_id=asset.id,
            segment_id='segment', source_path=reference, source_start_seconds=0, source_end_seconds=1,
            timeline_start_seconds=0, timeline_end_seconds=2, match_score=1, match_reasons=['explicit slow picture'],
            needs_confirmation=False)], duration_seconds=2, low_confidence_clip_count=0, aspect_ratio=aspect_ratio,
        narration_audio_path=case.repo.narration_artifacts.narration_artifact_reference(case.repo.task_records.get_creation_task('local', case.task_id).narration_cache_key))
    montage.graphic_overlays = [{'kind': 'text', 'id': 'title', 'text': '原图层', 'start_seconds': .4,
        'end_seconds': 1.8, 'font_family': 'PingFang SC' if sys.platform == 'darwin' else 'Noto Sans CJK SC', 'x': .5, 'y': .15, 'width': .8}]
    case.repo.montage_plan_adoption.save_creation_task_montage_plan('local', case.task_id, montage.id, creation_task_montage_plan_to_payload(montage))
    case.repo.timeline_records.create_timeline_version(TimelineVersion(id='approved-picture-head', workspace_id='local', task_id=case.task_id,
        parent_version_id=None, sequence=1, created_by_operation_id=None, snapshot={'montage_plan': creation_task_montage_plan_to_payload(montage)}))
    store = ArtifactStore(tmp_path/'artifacts')
    audio = TaskAudio(case.repo, store, tmp_path/'audio')
    metadata = MetadataEditUseCase(case.repo, store, output_root=tmp_path/'outputs', audio_service=audio)
    renderer = PicturePreviewRenderer(case.repo, store, audio, metadata, montage_renderer=MontageRenderer(tmp_path/'output'),
        verify_identity=lambda actor: 'ready', presenter_model_ids={}, output_root=tmp_path/'outputs',
        portrait_worker_path=Path('unused'), temporary_root=tmp_path/'work')
    budget = CpuRenderBudget(1, 1920*1080, 1920, 1920, 32*1024**2, 1, 6, 32*1024**2,
        1, 30, 1024**3, 128*1024**2, 32)
    packet = PacketCopyAssembly(case.repo, store, tmp_path/'work',
        budget=PacketCopyBudget('a'*64, 1024**3, 1024**3, 32, 1, .1, 65536, 262144, 65536, 30), reserve_bytes=1024)
    service = PictureFragmentAssembly(case.repo, store, tmp_path/'work', metadata=metadata, picture_renderer=renderer,
        render_budget=budget, packet_copy_assembly=packet)
    metadata.picture_renderer = renderer
    return case, service, packet, store, metadata, renderer, budget, montage


@pytest.mark.parametrize(('aspect_ratio', 'prepared_size', 'output_size'), [
    ('16:9', (1080, 1920), (1920, 1080)), ('9:16', (1920, 1080), (1080, 1920)),
    ('16:9', (1080, 1280), None),
])
def test_picture_fragment_preflight_preserves_actual_canvas_under_transposed_profile(
        tmp_path, monkeypatch, aspect_ratio, prepared_size, output_size):
    case, service, _packet, _store, _metadata, _renderer, budget, _montage = _leaf_case(
        tmp_path, monkeypatch, aspect_ratio=aspect_ratio)
    service.budget = replace(budget, max_width_px=prepared_size[0], max_height_px=prepared_size[1])
    job = case.repo.job_records.get_job_run('local', case.job.id)
    try:
        if output_size is None:
            with pytest.raises(ValueError, match='成片需要 1920×1080'):
                service.prepare(job, actor=case.actor, write_guard=lambda _connection: None)
            assert service.manifest(job, actor=case.actor) is None
        else:
            manifest = service.prepare(job, actor=case.actor, write_guard=lambda _connection: None)
            assert all(unit['window']['aspect_ratio'] == aspect_ratio for unit in manifest['units'])
            _key, resources = service._next_from_manifest(job, manifest, connection=None)
            assert (resources['width_px'], resources['height_px']) == output_size
    finally:
        case.scheduler.close()


def test_picture_preparation_reads_shared_recipe_once_and_rechecks_after_guard(tmp_path, monkeypatch):
    case, service, packet, _store, _metadata, _renderer, budget, montage = _leaf_case(tmp_path, monkeypatch)
    job = case.repo.job_records.get_job_run('local', case.job.id)
    source = montage.clips[0].source_path
    windows = list(iter_picture_windows(montage, source_identities={source: {}},
        max_frames_per_unit=int(budget.max_duration_seconds * 30)))
    assert len(windows) > 1
    original_plan = case.repo.get_creation_task_montage_plan(job.workspace_id, job.task_id)

    reads = 0
    original_recipe = packet.recipe

    def count_recipe(job, *, connection):
        nonlocal reads
        reads += 1
        return original_recipe(job, connection=connection)

    def change_recipe(connection):
        assert reads == 1
        plan = case.repo.get_creation_task_montage_plan(job.workspace_id, job.task_id, connection=connection)
        plan['clips'][0]['visual_effects']['contrast'] = 1.05
        case.repo.montage_plan_adoption.save_creation_task_montage_plan(
            job.workspace_id, job.task_id, plan['id'], plan, connection=connection)

    monkeypatch.setattr(packet, 'recipe', count_recipe)
    try:
        with pytest.raises(ValueError, match='原任务画面配方在manifest封存期间已变化'):
            service.prepare(job, actor=case.actor, write_guard=change_recipe, independent_sidecar=True)
        assert service.manifest(job, actor=case.actor) is None
        assert case.repo.get_creation_task_montage_plan(job.workspace_id, job.task_id) == original_plan
    finally:
        case.scheduler.close()


@pytest.mark.parametrize('mode', ['copy', 'atomic_rename'])
def test_real_leaf_consumer_binds_captions_source_permissions_and_publication(tmp_path, monkeypatch, mode):
    if mode == 'atomic_rename' and packet_publication_mode({'staging': tmp_path, 'published': tmp_path}) != mode:
        pytest.skip('Same-volume POSIX publication')
    if mode == 'copy':
        monkeypatch.setattr('app.creation.picture_fragment_assembly.packet_publication_mode', lambda _: 'copy')
    case, service, packet, store, metadata, renderer, budget, montage = _leaf_case(tmp_path, monkeypatch)
    source = Path(case.repo.get_asset('local', 'source').path)
    job = case.repo.job_records.get_job_run('local', case.job.id)
    manifest = service.prepare(job, actor=case.actor, write_guard=lambda conn: None)
    assert len(manifest['units']) == 2
    assert all(unit['layers'] and unit['decode_seconds'] == 1 for unit in manifest['units'])
    case.owner.cpu_render_limits = CpuRenderLimits(budget.max_output_bytes, budget.max_threads, budget.max_timeout_seconds)
    case.owner.picture_fragments = service
    case.owner.packet_copy_assembly = packet
    for index in range(2):
        pending = service.next_unit(job, actor=case.actor)
        assert pending is not None
        key, resources = pending
        assert resources['input_bytes'] == source.stat().st_size
        assert resources['duration_seconds'] == 1 and resources['clip_count'] == 1
        assert resources['execution_mode'] == 'cpu_ffmpeg'  # Required by the real render admission boundary.
        assert resources['picture_fragment_recipe']['layers']
        case.scheduler.submit(SubmissionIntent('local', 'creation_job', job.id, job.input_digest, key, SchedulePolicy()), case.actor)
        grant = case.scheduler.pick_and_grant()
        assert grant is not None
        context = CpuRenderGrantContext(case.scheduler, grant, time.monotonic()+30, budget.max_output_bytes, 1, None)
        def guard(conn):
            assert case.owner.check_current(case.scheduler._get(grant.request_id), conn) == 'ready'
        record = service.execute(job, actor=case.actor, context=context, publication_guard=guard)
        logical, directory, _ = service._layout(job, manifest['units'][index])
        assert (directory / 'picture.mp4').exists() == (mode == 'copy')
        measured = case.repo.execution_records.get_task_event('local', service.measured_event_id(grant))
        assert measured.payload['consumption_known']
        expected = sum(p.stat().st_size for p in directory.rglob('*') if p.is_file())
        expected += store.resolve_file(logical).stat().st_size + manifest['units'][index].get('subtitle_bytes', 0)
        assert measured.payload['output_bytes'] == expected
        case.scheduler.complete_unit(grant, checkpoint_database_path=case.repo.database_path,
            checkpoint_write=lambda conn, current: record.logical_ref)
        transform = case.repo.lineage_records.get_transform_run('local', f'transform_{record.id}')
        assert transform.parameters['picture_fragment_recipe'] == resources['picture_fragment_recipe']
        assert packet._parent(job, record.id, packet.recipe(job))[0] == record
    ids = service.completed_artifact_ids(job, actor=case.actor)
    assert ids == [unit['artifact_id'] for unit in manifest['units']]
    assert packet.manifest(job) is None
    # Simulate a source replacement after reading the first completed fragment.
    from app.creation import picture_fragment_assembly
    original_identity = picture_fragment_assembly._identity
    original_parent = packet._parent
    with monkeypatch.context() as race:
        def swapped_identity(path):
            identity = original_identity(path)
            if Path(path) == source:
                identity['inode'] += 1
            return identity

        def read_parent(*args, **kwargs):
            parent = original_parent(*args, **kwargs)
            race.setattr(picture_fragment_assembly, '_identity', swapped_identity)
            return parent

        race.setattr(packet, '_parent', read_parent)
        with pytest.raises(ValueError, match='画面来源'):
            with case.repo._connect() as conn:
                conn.execute('BEGIN IMMEDIATE')
                service.next_unit(job, actor=case.actor, connection=conn, write_guard=lambda _: None)
    assert packet.manifest(job) is None
    control = CreationExecutionControl(case.repo, case.execution, None,
        verify_identity=lambda actor: 'ready' if actor == case.actor else 'unauthorized')
    runtime = SimpleNamespace(scheduler=case.scheduler, wake=lambda: None, registrations={
        'creation_job': SimpleNamespace(owner=case.owner, executor=case.executor),
    })
    control.recover(runtime)
    copy_manifest = packet.manifest(job)
    assert copy_manifest is not None
    assert copy_manifest['leaf_artifact_ids'] == ids
    assert copy_manifest['units'][-1]['packet_count'] == 60
    assert len(ids) == 2
    requests = case.repo.job_records.list_creation_job_request_states('local', job.id)
    waiting = [row for row in requests if row['state'] == 'waiting']
    assert [row['unit_key'] for row in waiting] == [f"render:packet-copy:v1:{copy_manifest['units'][0]['id']}"]
    assert len([row for row in requests if row['unit_key'].startswith('render:picture-fragment:')]) == 2
    assert [saved.id for saved in case.execution.jobs('local', job.task_id)] == [job.id]
    control.recover(runtime)
    assert case.repo.job_records.list_creation_job_request_states('local', job.id) == requests

    # Recover the actual packet consumer from persisted leaves. Only the
    # same-inode publication has a bound probe. The output is always probed.
    import app.montage as media
    original_probe = media.probe_granted_picture_fragment
    probes = []

    def observe(path, *args, **kwargs):
        probes.append(kwargs['expected_frames'])
        return original_probe(path, *args, **kwargs)

    monkeypatch.setattr(media, 'probe_granted_picture_fragment', observe)
    case.executor.packet_copy_assembly = packet
    packet_grant = case.scheduler.pick_and_grant()
    assert packet_grant.request_id == waiting[0]['id']
    case.executor.execute(packet_grant, case.scheduler)
    assert case.scheduler._get(packet_grant.request_id).state == 'done'
    assert probes == ([60] if mode == 'atomic_rename' else [30, 30, 60])
    case.scheduler.close()


@pytest.mark.parametrize('advance_before_worker', [True, False], ids=['before-render', 'after-encode'])
def test_leaf_refuses_to_register_an_old_timeline_version(tmp_path, monkeypatch, advance_before_worker):
    case, service, _packet, store, _metadata, _renderer, budget, _montage = _leaf_case(tmp_path, monkeypatch)
    job = case.repo.job_records.get_job_run('local', case.job.id)
    manifest = service.prepare(job, actor=case.actor, write_guard=lambda conn: None)
    case.owner.cpu_render_limits = CpuRenderLimits(budget.max_output_bytes, budget.max_threads, budget.max_timeout_seconds)
    monkeypatch.setattr(case.owner, 'render_facts', lambda conn, _task, _plan, **kwargs:
        service.next_unit(job, actor=case.actor, request=kwargs.get('request'), connection=conn))
    key, _resources = service.next_unit(job, actor=case.actor)
    case.scheduler.submit(SubmissionIntent('local', 'creation_job', job.id, job.input_digest, key, SchedulePolicy()), case.actor)
    grant = case.scheduler.pick_and_grant()
    assert grant is not None
    context = CpuRenderGrantContext(case.scheduler, grant, time.monotonic() + 30, budget.max_output_bytes, 1)
    unit = manifest['units'][0]
    logical, directory, _publication = service._layout(job, unit)
    old_version = case.repo.timeline_records.get_timeline_version('local', manifest['head'])

    def advance_head():
        case.repo.timeline_records.create_timeline_version(
            replace(old_version, id='new-picture-head', parent_version_id=old_version.id, sequence=old_version.sequence + 1),
            expected_current_version_id=old_version.id,
        )

    if advance_before_worker:
        advance_head()
    else:
        direct = packet_publication_mode({'staging': directory, 'published': _publication.parent}) == 'atomic_rename'
        publish_method = 'publish_staged_file' if direct else 'publish_file'
        original_publish = getattr(store, publish_method)

        def advance_after_publication(logical_ref, source, **kwargs):
            receipt = original_publish(logical_ref, source, **kwargs)
            assert logical_ref == logical
            advance_head()
            return receipt

        monkeypatch.setattr(store, publish_method, advance_after_publication)

    try:
        # The assembly's own transaction must check the version even if the outer guard passes.
        with pytest.raises(ValueError, match='原画面窗口身份、授权来源或实际字幕已变化'):
            service.execute(job, actor=case.actor, context=context, publication_guard=lambda conn: None)
        if advance_before_worker:
            assert not directory.exists()
        else:
            assert store.resolve_file(logical).is_file()
            assert (directory / 'picture.mp4').is_file() == (not direct)
        assert case.repo.task_records.get_creation_task('local', job.task_id).current_timeline_version_id == 'new-picture-head'
        with pytest.raises(KeyError):
            case.repo.execution_records.get_artifact_record('local', unit['artifact_id'])
    finally:
        case.scheduler.close()


@pytest.mark.parametrize('after_write_started', [False, True])
def test_picture_fragment_failure_uses_this_grants_write_boundary(tmp_path, monkeypatch, after_write_started):
    from datetime import timedelta
    from app.device_scheduler import RecoveryBlocked
    from app.host_resource_probes import HostResourceRefusal

    case, service, _packet, _store, _metadata, _renderer, budget, _montage = _leaf_case(tmp_path, monkeypatch)
    job = case.repo.job_records.get_job_run('local', case.job.id)
    manifest = service.prepare(job, actor=case.actor, write_guard=lambda conn: None)
    case.owner.cpu_render_limits = CpuRenderLimits(budget.max_output_bytes, budget.max_threads, budget.max_timeout_seconds)
    case.executor.picture_fragments = service
    case.owner.picture_fragments = service
    monkeypatch.setattr(case.owner, 'render_facts', lambda _conn, _task, _plan, **options:
        service.next_unit(job, actor=case.actor, request=options.get('request'), connection=_conn))
    key, _resources = service.next_unit(job, actor=case.actor)
    original = case.scheduler.submit(SubmissionIntent('local', 'creation_job', job.id, job.input_digest, key, SchedulePolicy()), case.actor)
    _logical, directory, _publication = service._layout(job, manifest['units'][0])
    partial = directory / 'picture.mp4'
    prior_bytes = b'p' * 774

    def leave_measured_partial(_window, _source, output, _context, **_options):
        output.write_bytes(prior_bytes)
        raise HostResourceRefusal(HostResourceDecision(None, {}, {}, 'memory_measurement_unavailable'))

    try:
        first = case.scheduler.pick_and_grant()
        assert first is not None and first.request_id == original.id
        monkeypatch.setattr('app.creation.picture_fragment_assembly.render_granted_picture_fragment', leave_measured_partial)
        case.executor.execute(first, case.scheduler)
        case.scheduler.assert_released(first)
        def usage_id(grant):
            return f'event_{job.id}_picture_fragment_usage_{grant.generation}'
        previous = case.repo.execution_records.get_task_event('local', usage_id(first))
        assert previous.payload['output_bytes'] == len(prior_bytes)
        assert partial.read_bytes() == prior_bytes
        monkeypatch.setattr(case.scheduler, 'clock', lambda: datetime.now(timezone.utc) + timedelta(seconds=2))
        second = case.scheduler.pick_and_grant()
        assert second is not None and second.request_id == first.request_id and second.generation > first.generation

        if after_write_started:
            def lose_measurement(_job, *, actor, context, publication_guard, on_write_started):
                on_write_started()
                raise RuntimeError('模拟进入写入后缺同代计量')
            monkeypatch.setattr(service, 'execute', lose_measurement)
            with pytest.raises(RecoveryBlocked, match='画面窗口真实输出计量未知'):
                case.executor.execute(second, case.scheduler)
            started = case.repo.execution_records.get_task_event('local',
                f'event_{job.id}_picture_fragment_started_{second.generation}')
            assert service.reconcile_interrupted_unit(job, case.actor, started) is None
            waiting = replace(case.scheduler._get(original.id), state='waiting')
            with case.repo.execution_inputs.creation_execution_read() as conn:
                assert case.owner.check_current(waiting, conn) == 'dependency'
            with pytest.raises(KeyError):
                case.repo.execution_records.get_task_event('local', usage_id(second))
            assert not case.scheduler.shutdown_released()
        else:
            def unexpected_render(*_args, **_kwargs):
                pytest.fail('原窗口有残片时不得启动另一次渲染')
            monkeypatch.setattr('app.creation.picture_fragment_assembly.render_granted_picture_fragment', unexpected_render)
            case.executor.execute(second, case.scheduler)
            case.scheduler.assert_released(second)
            settled = case.repo.execution_records.get_task_event('local', usage_id(second))
            assert settled.payload['output_bytes'] == 0
            assert settled.payload['usage_source'] == 'picture_fragment_preflight_no_output'
            failed = case.repo.job_records.get_job_run('local', job.id)
            assert failed.status == 'failed' and '原画面窗口留有执行文件' in failed.failure_reason
        assert partial.read_bytes() == prior_bytes
        assert case.repo.execution_records.get_task_event('local', usage_id(first)).payload == previous.payload
    finally:
        case.scheduler.close()



@pytest.mark.parametrize('conflict', [None, 'different_size', 'publication', 'preflight_quit', 'missing_retry', 'second_partial'])
def test_picture_fragment_resume_keeps_settled_quit_attempt(tmp_path, monkeypatch, conflict):
    from datetime import timedelta
    from app.creation import picture_fragment_assembly

    case, service, packet, store, _, _, budget, _ = _leaf_case(tmp_path, monkeypatch)
    job = case.repo.job_records.get_job_run('local', case.job.id)
    unit = service.prepare(job, actor=case.actor, write_guard=lambda conn: None)['units'][0]
    case.owner.cpu_render_limits = CpuRenderLimits(budget.max_output_bytes, budget.max_threads, budget.max_timeout_seconds)
    case.owner.picture_fragments = case.executor.picture_fragments = service
    case.owner.packet_copy_assembly = case.executor.packet_copy_assembly = packet
    monkeypatch.setattr(case.owner, 'render_facts', lambda _conn, _task, _plan, **options:
        service.next_unit(job, actor=case.actor, request=options.get('request'), connection=_conn))
    key, _ = service.next_unit(job, actor=case.actor)
    original = case.scheduler.submit(
        SubmissionIntent('local', 'creation_job', job.id, job.input_digest, key, SchedulePolicy()), case.actor)
    logical, directory, _ = service._layout(job, unit)
    partial = directory / 'picture.mp4'
    final = store._target(logical)
    first_bytes = b'original partially rendered frame bytes'

    def quit_during_render(_window, _source, output, _context, **_options):
        output.write_bytes(first_bytes)
        case.executor.request_stop()
        raise RuntimeError('renderer stopped while the application quit')

    try:
        first = case.scheduler.pick_and_grant()
        assert first.request_id == original.id
        with monkeypatch.context() as first_render:
            first_render.setattr(picture_fragment_assembly, 'render_granted_picture_fragment', quit_during_render)
            case.executor.execute(first, case.scheduler)
        case.scheduler.assert_released(first)
        interrupted = case.repo.job_records.get_job_run('local', job.id)
        assert (interrupted.status, interrupted.failure_reason) == ('interrupted', 'application_quit')
        settled_id = f'event_{job.id}_picture_fragment_usage_{first.generation}'
        settled = case.repo.execution_records.get_task_event('local', settled_id)
        assert settled.payload['output_bytes'] == len(first_bytes)
        assert partial.read_bytes() == first_bytes
        assert not final.exists()
        if conflict == 'different_size':
            partial.write_bytes(b'unknown bytes')
        elif conflict == 'publication':
            final.write_bytes(b'other publication')
        kept = (partial.stat().st_ino, partial.read_bytes())
        case.executor._application_quit.clear()  # A reopened runtime has a fresh stop signal.
        def next_grant():
            with monkeypatch.context() as elapsed:
                elapsed.setattr(case.scheduler, 'clock', lambda: datetime.now(timezone.utc) + timedelta(seconds=2))
                return case.scheduler.pick_and_grant()

        resume = next_grant()
        assert resume.request_id == original.id and resume.generation > first.generation
        if conflict in ('preflight_quit', 'missing_retry', 'second_partial'):
            def quit_before_write(*args, **kwargs):
                case.executor.request_stop()
                raise RuntimeError('quit before first write')

            with monkeypatch.context() as again:
                if conflict == 'preflight_quit':
                    again.setattr(service, 'execute', quit_before_write)
                else:
                    again.setattr(picture_fragment_assembly, 'render_granted_picture_fragment', quit_during_render)
                case.executor.execute(resume, case.scheduler)
            case.scheduler.assert_released(resume)
            second = service._attempt_directory(directory, resume.generation)
            receipt = case.repo.execution_records.get_task_event(
                'local', f'event_{job.id}_picture_fragment_usage_{resume.generation}')
            if conflict == 'preflight_quit':
                assert receipt.payload['usage_source'] == 'picture_fragment_preflight_no_output'
                assert not second.exists()
            else:
                assert (second / 'picture.mp4').read_bytes() == first_bytes
                if conflict == 'missing_retry':
                    second.rename(tmp_path / 'missing-retry')
            case.executor._application_quit.clear()
            resume = next_grant()
            assert resume.request_id == original.id and resume.generation > receipt.payload['permit_generation']
        case.executor.execute(resume, case.scheduler)
        case.scheduler.assert_released(resume)
        assert (partial.stat().st_ino, partial.read_bytes()) == kept
        assert case.repo.execution_records.get_task_event('local', settled_id) == settled
        usage = case.repo.execution_records.get_task_event(
            'local', f'event_{job.id}_picture_fragment_usage_{resume.generation}')
        if conflict in ('different_size', 'publication', 'missing_retry'):
            assert usage.payload['output_bytes'] == 0
            assert not service._attempt_directory(directory, resume.generation).exists()
            with pytest.raises(KeyError):
                case.repo.execution_records.get_artifact_record('local', unit['artifact_id'])
            if conflict == 'publication':
                assert final.read_bytes() == b'other publication'
        else:
            record = case.repo.execution_records.get_artifact_record('local', unit['artifact_id'])
            assert record.producer_job_id == job.id
            assert (record.logical_ref, final.stat().st_size) == (logical, record.size_bytes)
            assert usage.payload['usage_source'] == 'picture_fragment_worker_output_measurement'
            attempt = service._attempt_directory(directory, resume.generation)
            assert attempt.is_dir() and record.size_bytes > 0
            measured_files = [final, final.with_suffix('.srt'), *attempt.rglob('*')]
            assert usage.payload['output_bytes'] == sum(path.stat().st_size for path in measured_files if path.is_file())
    finally:
        case.scheduler.close()


def test_optional_reuse_proof_does_not_treat_presenter_or_unproven_sources_as_material(tmp_path, monkeypatch):
    case, service, _packet, _store, _metadata, _renderer, _budget, montage = _leaf_case(tmp_path, monkeypatch)
    job = case.repo.job_records.get_job_run('local', case.job.id)

    def basis_for(clip):
        picture = replace(montage, clips=[clip])
        window = next(iter_picture_windows(picture, source_identities={clip.source_path: {}}, max_frames_per_unit=30))
        return service._basis(job, window, [], {}, connection=None)

    clip = montage.clips[0]
    try:
        # The real presenter DTO has a controlled source but no MaterialAsset.
        presenter = replace(clip, asset_id='person:approved-render', segment_id=None,
            source_path='person-render://approved-render', person_render_id='approved-render')
        assert basis_for(presenter) is None
        with monkeypatch.context() as unproven:
            def no_material_lookup(*args, **kwargs):
                pytest.fail('derived references must never query the material registry for a reuse proof')
            unproven.setattr(case.repo, 'get_asset', no_material_lookup)
            assert basis_for(replace(clip, source_path='artifacts/task/derived.mp4')) is None
        assert basis_for(replace(clip, asset_id='no-comparable-material')) is None
    finally:
        case.scheduler.close()


def test_optional_font_proof_does_not_change_original_render_font_rules(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app.creation.picture_fragment_layers import PictureFrameLayer, picture_fragment_recipe
    from app.montage import _subtitle_font
    from app.subtitle_schedule import TimedCaption, subtitle_schedule

    case, service, _packet, _store, _metadata, _renderer, _budget, montage = _leaf_case(tmp_path, monkeypatch)
    job = case.repo.job_records.get_job_run('local', case.job.id)
    clip = montage.clips[0]
    window = next(iter_picture_windows(montage, source_identities={clip.source_path: {}}, max_frames_per_unit=30))
    try:
        for family in (None, '', ' ', 42, 'Missing fixture subtitle font'):
            layers = [PictureFrameLayer('subtitle', TimedCaption(0, 1, 'Caption', {'font_family': family}), 0, 30)]
            recipe = picture_fragment_recipe(window, layers)
            assert service._basis(job, window, layers, recipe, connection=None) is None
            if family is None:
                assert _subtitle_font(40, family=family) is not None
            else:
                with pytest.raises(OSError):
                    _subtitle_font(40, family=family)
        disabled = SimpleNamespace(status='valid', style={'enabled': False, 'font_family': 'Missing fixture subtitle font'},
            cues=[SimpleNamespace(start_seconds=0, end_seconds=1)])
        assert subtitle_schedule([disabled], 2) == []

        # No explicit family is legal: the unchanged worker chooses its normal
        # fallback and the v3 assembly still schedules ordinary production.
        montage.cues[0].subtitle_style = {}
        montage.graphic_overlays = []
        case.repo.montage_plan_adoption.save_creation_task_montage_plan('local', case.task_id, montage.id,
            creation_task_montage_plan_to_payload(montage))
        manifest = service.prepare(job, actor=case.actor, write_guard=lambda _conn: None, independent_sidecar=True)
        assert all(unit['reuse_basis'] is None and 'reuse' not in unit for unit in manifest['units'])
        key, resources = service.next_unit(job, actor=case.actor)
        assert key.startswith('render:picture-fragment:v1:') and resources['picture_fragment_recipe']['layers']
    finally:
        case.scheduler.close()


@pytest.mark.parametrize('mode', ['copy', 'atomic_rename'])
@pytest.mark.parametrize('legacy_subtitle', [False, True], ids=['picture-only', 'legacy-subtitle'])
def test_fragment_cancellation_before_publication_measures_encoded_staging(tmp_path, monkeypatch, mode, legacy_subtitle):
    from app import granted_subprocess
    from app.creation import picture_fragment_assembly

    events = []
    repository = SimpleNamespace(_connect=nullcontext,
        execution_inputs=SimpleNamespace(creation_execution_read=nullcontext),
        execution_records=SimpleNamespace(append_task_event=lambda event, **_: events.append(event)))
    store = ArtifactStore(tmp_path/'artifacts')
    service = PictureFragmentAssembly(repository, store, tmp_path/'work', metadata=None,
        picture_renderer=None, render_budget=None, packet_copy_assembly=None)
    unit = {'id': 'unit', 'source': None}
    request = SimpleNamespace(unit_key='window', resources={'picture_fragment_unit': unit['id']})
    manifest = {'units': [unit], 'images': {}}
    subtitle = b'1\n00:00:00,000 --> 00:00:01,000\nCaption\n'
    if legacy_subtitle:
        manifest['subtitle_text'] = subtitle.decode()
        unit.update(subtitle_bytes=len(subtitle), subtitle_sha256=hashlib.sha256(subtitle).hexdigest())
    monkeypatch.setattr(service, 'manifest', lambda *args, **kwargs: manifest)
    monkeypatch.setattr(service, '_next_from_manifest', lambda *args, **kwargs: (request.unit_key, request.resources))
    monkeypatch.setattr(service, '_window_and_layers', lambda _: (None, []))
    monkeypatch.setattr(picture_fragment_assembly, 'packet_publication_mode', lambda _: mode)
    job = SimpleNamespace(workspace_id='local', task_id='task', id='job')
    grant = SimpleNamespace(request_id='request', generation=1)
    cancelled = Event()
    scheduler = SimpleNamespace(_get=lambda _: request, assert_grant=lambda _: None,
        stream_dependency_check=lambda _: nullcontext())
    context = CpuRenderGrantContext(scheduler, grant, time.monotonic()+30, 4096, 1, cancelled)
    encoded = b'completed encode'

    def render(_window, _source, output, context, **_kwargs):
        output.write_bytes(encoded)
        context.check()
        if not legacy_subtitle:
            cancelled.set()
        return output.stat(), {}

    publish_file = store.publish_file

    def publish_subtitle(logical, source, **options):
        assert logical.endswith('.srt')
        published = publish_file(logical, source, **options)
        cancelled.set()
        return published

    if legacy_subtitle:
        monkeypatch.setattr(store, 'publish_file', publish_subtitle)
    monkeypatch.setattr(picture_fragment_assembly, 'render_granted_picture_fragment', render)
    with pytest.raises(granted_subprocess.GrantedCommandCancelled):
        service.execute(job, actor=None, context=context, publication_guard=lambda _: pytest.fail('fragment published'))
    logical, directory, copying = service._layout(job, unit)
    assert (directory/'picture.mp4').read_bytes() == encoded
    assert not copying.exists() and not store._target(logical).exists()
    if legacy_subtitle:
        assert (directory/'subtitles.srt').read_bytes() == subtitle
        assert store.resolve_file(logical.removesuffix('.mp4')+'.srt').read_bytes() == subtitle
    event, = events
    assert event.id == service.measured_event_id(grant)
    assert event.payload['consumption_known'] is True
    assert event.payload['output_bytes'] == len(encoded) + (2 * len(subtitle) if legacy_subtitle else 0)


@pytest.mark.parametrize('failure', ['before_link', 'lost_receipt', 'new_staging'])
def test_staged_fragment_measures_only_proven_output(tmp_path, monkeypatch, failure):
    if packet_publication_mode({'staging': tmp_path, 'published': tmp_path}) != 'atomic_rename':
        pytest.skip('Same-volume POSIX publication')
    case, service, packet, store, _, _, budget, _ = _leaf_case(tmp_path, monkeypatch)
    job = case.repo.job_records.get_job_run('local', case.job.id)
    unit = service.prepare(job, actor=case.actor, write_guard=lambda conn: None)['units'][0]
    case.owner.cpu_render_limits = CpuRenderLimits(budget.max_output_bytes, budget.max_threads, budget.max_timeout_seconds)
    case.owner.picture_fragments = service
    case.owner.packet_copy_assembly = packet
    key, _ = service.next_unit(job, actor=case.actor)
    case.scheduler.submit(SubmissionIntent('local', 'creation_job', job.id, job.input_digest, key, SchedulePolicy()), case.actor)
    grant = case.scheduler.pick_and_grant()
    assert grant is not None
    context = CpuRenderGrantContext(case.scheduler, grant, time.monotonic()+30, budget.max_output_bytes, 1)
    logical, directory, _ = service._layout(job, unit)
    original = store.publish_staged_file

    def interrupt(logical_ref, source, **kwargs):
        if failure == 'before_link':
            raise OSError('interrupted before publication')
        receipt = original(logical_ref, source, **kwargs)
        if failure == 'lost_receipt':
            raise OSError('interrupted after publication')
        return receipt

    def guard(conn):
        if failure == 'new_staging':
            with (directory / 'picture.mp4').open('xb') as independent:
                independent.write(b'unrelated')

    monkeypatch.setattr(store, 'publish_staged_file', interrupt)
    try:
        with pytest.raises(OSError, match='interrupted|无法核实画面分段'):
            service.execute(job, actor=case.actor, context=context, publication_guard=guard)
        measured = case.repo.execution_records.get_task_event('local', service.measured_event_id(grant))
        if failure == 'before_link':
            assert measured.payload['consumption_known']
            assert measured.payload['output_bytes'] == sum(f.stat().st_size for f in directory.rglob('*') if f.is_file())
            assert not store._target(logical).exists()
        else:
            assert measured.payload['consumption_known'] is False and measured.payload['output_bytes'] is None
            assert store.resolve_file(logical).stat().st_size > 0
            if failure == 'new_staging':
                assert (directory / 'picture.mp4').read_bytes() == b'unrelated'
        with pytest.raises(KeyError):
            case.repo.execution_records.get_artifact_record('local', unit['artifact_id'])
    finally:
        case.scheduler.close()


def test_probe_cannot_certify_replaced_output_or_different_digest(tmp_path):
    from app.creation.packet_copy_assembly import _verified_streams
    from app.creation.picture_leaf_reuse import file_identity
    from app.creation.staged_publication import StagedPublication

    path = tmp_path / 'fragment.mp4'
    path.write_bytes(b'probed')
    probed = path.lstat()
    replacement = tmp_path / 'replacement'
    replacement.write_bytes(b'forged')
    replacement.replace(path)
    staged = StagedPublication({'staging': path, 'published': tmp_path / 'copying'},
                               tmp_path / 'output', with_manifest=False, probed=probed)
    with pytest.raises(OSError, match='封存前'):
        staged.record_seal(path.lstat(), path.lstat())

    record = SimpleNamespace(id='leaf', kind='picture_fragment', sha256='a' * 64)
    identity = file_identity(path)
    facts = {'file_identity': identity, 'packet_probe_v1': {'sha256': 'b' * 64, 'stream': {}}}
    assert _verified_streams([(record, path, facts)], {record.id: identity}) == {}


class _PortableFragmentProbe(HostResourceProbe):
    def admit(self, request):
        return HostResourceDecision(True, dict(request.resources), {}, None)

    def continue_unit(self, grant):
        return True

    def released(self, grant):
        return True

    def scene_runtime_limits(self, grant, *, purpose=None):
        # Keep the grant's process and memory limits without Darwin scheduling.
        limits = super().scene_runtime_limits(grant, purpose=purpose)
        return replace(limits, cpu_policy=None) if limits is not None else None


def _multisource_host(database_path, root, render_budget, packet_budget):
    from tests.host_memory_boundary import IsolatedMemoryMonitor

    probe = HostResourceProbe if sys.platform == 'darwin' else _PortableFragmentProbe
    return probe(database_path, disk_paths=(root,),
        budget=HostBudget(100, 1, 2**63, 1, 2**63, 1_000_000, sample_seconds=.01, cpu_render=render_budget,
                          packet_copy=packet_budget),
        memory_monitor=IsolatedMemoryMonitor())


def test_multisource_host_admits_portable_render(tmp_path, monkeypatch):
    from test_host_resource_probes import _render_budget

    monkeypatch.setattr(sys, 'platform', 'linux')
    host = _multisource_host(tmp_path/'studio.sqlite', tmp_path, _render_budget(), None)
    request = SimpleNamespace(resources={'kind': 'creation_render', 'clip_count': 2})
    decision = host.admit(request)
    assert decision == HostResourceDecision(True, request.resources, {}, None)
    assert decision.declared is not request.resources


@pytest.mark.parametrize('tail', [False, True])
def test_multisource_granted_fragment_recovery(tmp_path, tail):
    from uuid import uuid4
    from app.creation.source_task_use_case import SourceTaskCommand, SourceTaskUseCase
    from app.creation_execution import CreationExecutionActor, CreationJobOwnerVerifier
    from app.device_scheduler import DeviceScheduler
    from app.host_resource_probes import HostProcessProbe
    from app.local_members import LocalMemberService
    from app.member_permits import MemberDeviceAccess
    from app.montage import creation_task_montage_plan_from_payload
    from app.production import ProductionRepository
    from test_creation_execution import _execution
    from test_host_resource_probes import _render_budget

    library = tmp_path/'library'
    library.mkdir()
    repo = ProductionRepository(tmp_path/'studio.sqlite', library)
    members = LocalMemberService(repo.database_path)
    actor = CreationExecutionActor('local', members.add_member('picture owner').member_id)
    access = MemberDeviceAccess(members)
    def asset(name, color):
        path = library/f'{name}.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=s=64x64:r=30:d=1:c='+color,
                        '-c:v', 'libx264', '-an', str(path)], check=True)
        item = repo._save_asset(MaterialAsset(name, 'local', path.name, str(path), path.stat().st_size,
            datetime.fromtimestamp(path.stat().st_mtime, timezone.utc), duration_seconds=1,
            usage_role='b_roll', review_status='approved', analysis_status='ready', owner_user_id=actor.member_id,
            segments=[MaterialSegment('seg-'+name, name, 0, 1, description=name, review_status='approved')]))
        ref = repo.workspace_media_reference_for_asset('local', name)
        with repo._connect() as conn:
            repo._claim_workspace_media_reference(conn, workspace_id='local', reference=ref)
        return item, ref

    red, ref = asset('red', 'red')
    blue, blue_ref = asset('blue', 'blue')
    top, top_ref = asset('top', "lime,drawbox=color=white:t=fill:enable='gte(n,15)'")
    receipt = SourceTaskUseCase(repo, access.verify_identity).create(
        SourceTaskCommand(str(uuid4()), red.id, red.updated_at, 0, 1, '画面', '1:1', False), actor)
    task_id = receipt['task_id']
    plan = creation_task_montage_plan_from_payload(repo.get_creation_task_montage_plan('local', task_id))
    cut = .633 if tail else .5
    base = plan.clips[0]
    plan.clips = [replace(base, timeline_end_seconds=cut, source_end_seconds=cut),
        replace(base, id='blue', asset_id=blue.id, segment_id='seg-blue', source_path=blue_ref,
                timeline_start_seconds=cut, source_end_seconds=1-cut),
        replace(base, id='top', asset_id=top.id, segment_id='seg-top', source_path=top_ref, video_track_id='v2',
                timeline_start_seconds=.15 if tail else 0, timeline_end_seconds=.65 if tail else 1,
                source_end_seconds=.5 if tail else 1, compositing='overlay',
                layout=dict(x=.5, y=0, width=.5, height=.5, opacity=.5))]
    if tail:
        plan.graphic_overlays = [dict(kind='arrow', id='marker', name='A', x=.4, y=.8, position='left-bottom',
                                      start_seconds=.2, end_seconds=.65)]
    else:
        from app.video_tracks import VideoTrack
        plan.video_tracks.append(VideoTrack('v3', '视频 3'))
        plan.clips.append(replace(plan.clips[-1], id='again', video_track_id='v3',
                                  layout=dict(x=0, y=0, width=1, height=1, opacity=0)))
    if not tail:
        from app.creation.picture_leaf_reuse import layered_revisions
        repo.update_segment('local', top.id, 'seg-top', description='top', transcript='', review_status='rejected')
        with pytest.raises(ValueError, match='片段'):
            layered_revisions(repo, plan, connection=None)
        repo.update_segment('local', top.id, 'seg-top', description='top', transcript='', review_status='approved')
    payload = creation_task_montage_plan_to_payload(plan)
    version = TimelineVersion('layered', 'local', task_id, receipt['timeline_version_id'], 2,
                              {'montage': payload, 'subtitle_track_ids': []}, None)
    repo.montage_plan_adoption.save_creation_task_montage_plan('local', task_id, plan.id, payload,
        expected_current_version_id=receipt["timeline_version_id"], result_version=version)
    store = ArtifactStore(tmp_path/'artifacts')
    work = tmp_path/'work'
    audio = TaskAudio(repo, store, work)
    metadata = MetadataEditUseCase(repo, store, output_root=work, audio_service=audio)
    renderer = PicturePreviewRenderer(repo, store, audio, metadata, MontageRenderer(work),
        verify_identity=access.verify_identity, presenter_model_ids={}, output_root=work,
        portrait_worker_path=tmp_path/'unused', temporary_root=work)
    budget = replace(_render_budget(), max_width_px=1080, max_height_px=1080, max_pixel_seconds=1080**2,
        max_input_bytes=1_000_000, max_clip_count=3, max_overlay_count=2, max_timeout_seconds=30,
        max_process_threads=64, additional_memory_bytes=512*1024**2)
    packet = PacketCopyAssembly(repo, store, work, reserve_bytes=1024,
        budget=PacketCopyBudget('a'*64, 1024**3, 1024**3, 32, 1, .1, 65536, 262144, 65536, 30))
    service = PictureFragmentAssembly(repo, store, work, metadata=metadata, picture_renderer=renderer,
        render_budget=replace(budget, max_clip_count=1), packet_copy_assembly=packet)
    owner = CreationJobOwnerVerifier(repo, cpu_render_limits=CpuRenderLimits(budget.max_output_bytes, 1, 30),
                                     verify_identity=access.verify_identity)
    owner.picture_fragments, owner.packet_copy_assembly = service, packet
    host = _multisource_host(repo.database_path, tmp_path, budget, packet.budget)
    scheduler = DeviceScheduler(repo.database_path, tmp_path/'device.lock', owners=owner, resources=host,
                                processes=HostProcessProbe())
    try:
        snapshot = repo.execution_inputs.read_creation_execution_snapshot('local', task_id)
        job = _execution(repo, render_ready=lambda *_: False).start('local', task_id, None, snapshot.input_digest, actor=actor)
        with pytest.raises(ValueError, match='镜头'):
            service.prepare(job, actor=actor, write_guard=lambda conn: None, independent_sidecar=True)
        assert service.manifest(job, actor=actor) is None
        service.budget = budget
        manifest = service.prepare(job, actor=actor, write_guard=lambda conn: None, independent_sidecar=True)
        for unit in manifest['units']:
            key, resources = service.next_unit(job, actor=actor)
            assert resources['picture_fragment_unit'] == unit['id']
            first = unit['window']['timeline_start_frame']
            layered = not tail or first in (4, 19)
            if layered:
                uses = 1 if tail else 2
                assert resources['clip_count'] == uses + 1 and resources['overlay_count'] == 2
                assert resources['input_bytes'] == uses * top.size_bytes + (red if first < 15 else blue).size_bytes
                assert 'reuse' not in unit and 'reuse_basis' not in unit
            scheduler.submit(SubmissionIntent('local', 'creation_job', job.id, job.input_digest, key, SchedulePolicy()), actor)
            grant = scheduler.pick_and_grant()
            assert grant is not None
            context = CpuRenderGrantContext(scheduler, grant, time.monotonic()+30, budget.max_output_bytes, 1, None)
            def guard(conn):
                assert owner.check_current(scheduler._get(grant.request_id), conn) == 'ready'
            if layered and first < 15:
                from app.montage import render_granted_picture_fragment
                other = next(item for item in manifest['units'] if 'video_refs' in item['recipe'] and item != unit)
                stale, layers = service._window_and_layers(other)
                with pytest.raises(PermissionError):
                    render_granted_picture_fragment(stale, {}, work/'wrong.mp4', context, frame_layers=layers)
                if tail:
                    # A single-source window must not silently consume a layered grant.
                    plain, _ = service._window_and_layers(manifest['units'][0])
                    with pytest.raises(PermissionError):
                        render_granted_picture_fragment(plain, work/'unopened.mp4', work/'wrong.mp4', context)
                assert not (work/'wrong.mp4').exists()
            record = service.execute(job, actor=actor, context=context, publication_guard=guard)
            scheduler.complete_unit(grant, checkpoint_database_path=repo.database_path,
                                    checkpoint_write=lambda conn, current: record.logical_ref)
            assert packet._parent(job, record.id, packet.recipe(job))[0] == record
            if layered:
                assert record.input_refs == [ref if first < 15 else blue_ref, top_ref]
                facts = repo.lineage_records.get_transform_run('local', f'transform_{record.id}').parameters
                assert facts['picture_fragment']['source_sha256_by_ref'][top_ref] == hashlib.sha256(Path(top.path).read_bytes()).hexdigest()
            service = PictureFragmentAssembly(repo, store, work, metadata=metadata, picture_renderer=renderer,
                render_budget=budget, packet_copy_assembly=packet)
            owner.picture_fragments = service
        with repo._connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            assert service.next_unit(job, actor=actor, connection=conn, write_guard=lambda conn: None) is None
        key, resources = packet.next_unit(job, prepare=True)
        scheduler.submit(SubmissionIntent('local', 'creation_job', job.id, job.input_digest, key, SchedulePolicy()), actor)
        deadline = time.monotonic() + host.io_window_seconds + 2
        grant = scheduler.pick_and_grant()
        while grant is None and time.monotonic() < deadline:
            time.sleep(.1)
            grant = scheduler.pick_and_grant()
        assert grant is not None
        context = CpuRenderGrantContext(scheduler, grant, time.monotonic()+30, resources['max_output_bytes'], 1)
        record = packet.execute(job, actor=actor, context=context, publication_guard=guard)
        scheduler.complete_unit(grant, checkpoint_database_path=repo.database_path,
                                checkpoint_write=lambda conn, current: record.logical_ref)
        assert packet.master(job) == record
        if tail:
            # The arrow is a separate input above both video sources across a one-frame tail.
            mark = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(store.resolve_file(record.logical_ref)),
                '-vf', 'crop=40:40:406:850', '-pix_fmt', 'gray', '-f', 'rawvideo', '-an', 'pipe:1'])
            assert max(mark[19*1600:20*1600]) > 200 and max(mark[20*1600:21*1600]) < 100
        frames = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(store.resolve_file(record.logical_ref)),
            '-vf', 'scale=8:8', '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-an', 'pipe:1'])
        assert len(frames) == 30*64*3
        def pixel(n, x):
            offset = (n*64 + 8 + x)*3
            return tuple(frames[offset:offset+3])
        change = 19 if tail else 15
        assert pixel(change-1, 1)[0] > 235 and pixel(change, 1)[2] > 235
        assert all(95 < value < 160 for value in pixel(change-1, 6)[:2])
        if tail:
            assert pixel(19, 6)[0] < 20 and all(95 < value < 160 for value in pixel(19, 6)[1:])
            assert pixel(20, 6)[2] > 235 and pixel(20, 6)[1] < 20
        else:
            assert all(95 < value < 160 for value in pixel(15, 6)[:2]) and pixel(15, 6)[2] > 235
        changed = top if tail else blue
        Path(changed.path).write_bytes(Path(red.path).read_bytes())
        with pytest.raises(ValueError):
            service.next_unit(job, actor=actor)
        with pytest.raises(ValueError):
            packet.master(job)
    finally:
        scheduler.close()
