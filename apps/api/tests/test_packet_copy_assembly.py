import hashlib
import json
import subprocess
import pytest

from app.artifact_store import ArtifactStore
from app.creation.contracts import ArtifactRecord, TaskEvent, TransformRun
from app.creation.packet_copy_assembly import PacketCopyAssembly
from app.creation_execution import CpuRenderGrantContext, CpuRenderLimits, CreationJobOwnerVerifier, CreationJobUnitExecutor
from app.device_scheduler import DeviceScheduler, SchedulePolicy, SubmissionIntent
from app.host_resource_probes import HostProcessProbe
from app.models import utc_now
from app.montage import (CreationTaskMontagePlan, MontageClip, NarrationCue,
    creation_task_montage_plan_to_payload, render_granted_picture_fragment)
from app.creation.assembly_manifest import iter_picture_windows
from app.packet_copy_policy import PacketCopyBudget
from app.production import ProductionRepository, MaterialAsset, MaterialSegment
from test_creation_execution import _narration_units_case


def _packet_case(tmp_path, monkeypatch, *, before_prepare=None, montage_adjust=None):
    case = _narration_units_case(tmp_path, local_policy=True, duration_seconds=2)
    import app.creation_execution as execution_module
    from app.creation_execution import submit_creation_stage
    original_next = execution_module.next_creation_intent
    def stop_after_audio(repository, scheduler, job, **kwargs):
        if repository.task_records.get_creation_task(job.workspace_id, job.task_id).narration_cache_key is not None:
            return None
        return original_next(repository, scheduler, job, **kwargs)
    with monkeypatch.context() as setup:
        setup.setattr(execution_module, 'next_creation_intent', stop_after_audio)
        submit_creation_stage(case.execution, case.scheduler, case.job, case.actor)
        for _ in range(3):
            grant = case.scheduler.pick_and_grant()
            assert grant is not None, (case.repo.job_records.get_job_run('local', case.job.id).failure_reason, case.repo.job_records.list_creation_job_request_states('local', case.job.id))
            case.executor.execute(grant, case.scheduler)
    case.job = case.repo.job_records.get_job_run('local', case.job.id)
    source = tmp_path / 'library' / 'source.mp4'
    source.parent.mkdir(exist_ok=True)
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=size=64x64:rate=24:duration=1',
        '-an', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(source)], check=True)
    asset = case.repo._save_asset(MaterialAsset(id='asset', workspace_id='local', file_name=source.name,
        path=str(source), size_bytes=source.stat().st_size, modified_at=utc_now(),
        usage_role='b_roll', review_status='approved', analysis_status='ready', media_type='video',
        owner_user_id=case.actor.member_id, duration_seconds=1,
        segments=[MaterialSegment(id='segment', asset_id='asset', start_seconds=0, end_seconds=1,
            description='synthetic source', review_status='approved')]))
    source_ref = case.repo.workspace_media_reference_for_asset('local', asset.id)
    with case.repo._connect() as conn:
        case.repo._claim_workspace_media_reference(conn, workspace_id='local', reference=source_ref)
    cut = MontageClip(id='cut', cue_id='cue', asset_id='asset', segment_id='segment', source_path=source_ref,
        source_start_seconds=0, source_end_seconds=1, timeline_start_seconds=0, timeline_end_seconds=1,
        match_score=1, match_reasons=['synthetic approved source'], needs_confirmation=False)
    now = utc_now()
    montage = CreationTaskMontagePlan(id='picture-plan', workspace_id='local', task_id=case.task_id,
        script_id=case.script_id, script_title='synthetic packet tree', status='ready',
        cues=[NarrationCue('cue', 'section_1', '原文', 1)], clips=[cut], duration_seconds=1,
        low_confidence_clip_count=0, created_at=now, updated_at=now, aspect_ratio='16:9')
    if montage_adjust is not None:
        montage_adjust(case, montage)
    case.repo.montage_plan_adoption.save_creation_task_montage_plan('local', case.task_id, montage.id, creation_task_montage_plan_to_payload(montage))
    budget = PacketCopyBudget('a'*64, 1024**3, 1024**3, 32, 1, .1, 16384, 32768, 65536, 30)
    store = ArtifactStore(tmp_path / 'artifacts')
    service = PacketCopyAssembly(case.repo, store, tmp_path / 'work', budget=budget, reserve_bytes=1024)
    case.owner.cpu_render_limits = CpuRenderLimits(32*1024**2, 1, 30)
    original_render_facts = case.owner.render_facts
    recipe = service.recipe(case.job)
    windows = list(iter_picture_windows(montage, source_identities={source_ref: {
        'sha256': hashlib.sha256(source.read_bytes()).hexdigest()}}, max_frames_per_unit=10))
    identities = []
    for index, window in enumerate(windows):
        fragment = {'first_frame': window.timeline_start_frame, 'packet_count': window.frame_count,
            'contract': 'h264-crf20-b0-fmp4/v1'}
        key = f'render:picture-fragment:v1:{window.id}'
        resources = {'kind': 'creation_render', 'max_output_bytes': 32*1024**2, 'threads': 1, 'timeout_seconds': 30,
            'picture_recipe_digest': recipe, 'picture_fragment': fragment}
        monkeypatch.setattr(case.owner, 'render_facts', lambda *args, _key=key, _resources=resources, **kwargs: (_key, _resources))
        case.scheduler.submit(SubmissionIntent('local', 'creation_job', case.job.id, case.job.input_digest, key, SchedulePolicy()), case.actor)
        grant = case.scheduler.pick_and_grant()
        assert grant is not None
        import time
        context = CpuRenderGrantContext(case.scheduler, grant, time.monotonic()+30, 32*1024**2, 1, None)
        path = tmp_path / f'leaf-{index}.mp4'
        render_granted_picture_fragment(window, source, path, context)
        published = store.publish_file(f'leaves/{index}.mp4', path)
        identity = f'leaf-{index}'
        record = ArtifactRecord(identity, 'local', case.task_id, 'picture_fragment', published.logical_ref,
            published.sha256, published.size_bytes, case.job.id, [source_ref])
        transform = TransformRun(id=f'transform_{identity}', workspace_id='local', task_id=case.task_id,
            job_id=case.job.id, transform_type='picture_fragment', input_digest=window.id,
            input_refs=record.input_refs, output_refs=[record.logical_ref], engine=fragment['contract'],
            parameters={'picture_fragment': {**fragment, 'recipe_digest': recipe,
                'producer_request_id': grant.request_id, 'producer_generation': grant.generation}},
            status='succeeded', started_at=now, finished_at=utc_now())
        case.repo.task_media_publication.record_task_media_publication(record, transform, [])
        case.scheduler.complete_unit(grant, checkpoint_database_path=case.repo.database_path,
            checkpoint_write=lambda conn, current: 'fixture-leaf-completed')
        identities.append(identity)
    monkeypatch.setattr(case.owner, 'render_facts', original_render_facts)
    if before_prepare is not None:
        before_prepare(case, service, store, identities)
    # Exercise the persisted multi-level path even when this small fixture
    # would fit a single manifest. The 22-cut delivery covers the single pass.
    with monkeypatch.context() as planning:
        planning.setattr('app.creation.packet_copy_assembly.packet_manifest_fits', lambda *_: False)
        plan = service.prepare(case.job, identities, actor=case.actor, write_guard=lambda conn: None)
    case.owner.packet_copy_assembly = case.executor.packet_copy_assembly = service
    return case, service, budget, store, plan, original_next


def test_original_job_packet_tree_restarts_with_original_parents_and_real_limits(tmp_path, monkeypatch):
    case, service, budget, store, plan, original_next = _packet_case(tmp_path, monkeypatch)
    import app.granted_subprocess as commands
    original = commands.run_granted_command
    observed = []
    def capture(scheduler, grant, command, **kwargs):
        if scheduler._get(grant.request_id).resources.get('kind') == 'creation_packet_copy':
            observed.append((kwargs['max_stdout_bytes'], kwargs['max_stderr_bytes'], kwargs['timeout_seconds']))
        return original(scheduler, grant, command, **kwargs)
    monkeypatch.setattr(commands, 'run_granted_command', capture)
    intent = original_next(case.repo, case.scheduler, case.job)
    case.scheduler.submit(intent, case.actor)
    first = case.scheduler.pick_and_grant()
    assert first is not None
    case.executor.execute(first, case.scheduler)
    assert case.scheduler._get(first.request_id).state == 'done', case.repo.job_records.get_job_run('local', case.job.id).failure_reason
    completed = case.repo.execution_records.get_artifact_record('local', plan['units'][0]['artifact_id'])
    with case.repo._connect() as conn:
        conn.execute('BEGIN EXCLUSIVE')
        assert service._completed(case.job, plan['units'][0], plan, connection=conn) == completed
    old_path = store.resolve_file(completed.logical_ref)
    old_sha, old_mtime = completed.sha256, old_path.stat().st_mtime_ns
    case.scheduler.close()
    repo = ProductionRepository(case.repo.database_path, video_library_path=tmp_path/'library')
    service = PacketCopyAssembly(repo, store, tmp_path/'work', budget=budget, reserve_bytes=1024)
    owner = CreationJobOwnerVerifier(repo, cpu_render_limits=case.owner.cpu_render_limits,
        verify_identity=lambda actor: 'ready', packet_copy_assembly=service)
    scheduler = DeviceScheduler(repo.database_path, tmp_path/'units.lock', owners=owner,
        resources=case.resources, processes=HostProcessProbe())
    executor = CreationJobUnitExecutor(repo, render_action=lambda *_: None, render_is_valid=lambda *_: False,
        packet_copy_assembly=service)
    following = scheduler.pick_and_grant()
    assert following is not None and following.unit_key != first.unit_key
    executor.execute(following, scheduler)
    assert scheduler._get(following.request_id).state == 'done', repo.job_records.get_job_run('local', case.job.id).failure_reason
    master = service.master(repo.job_records.get_job_run('local', case.job.id))
    assert master is not None and master.id == plan['master_artifact_id']
    assert master.producer_job_id == case.job.id
    assert old_path.stat().st_mtime_ns == old_mtime and hashlib.sha256(old_path.read_bytes()).hexdigest() == old_sha
    assert observed and all(stdout == budget.max_stdout_bytes and stderr == budget.max_stderr_bytes
        and 0 < timeout <= budget.preparation_timeout_seconds for stdout, stderr, timeout in observed)
    with repo._connect() as conn:
        receipts = [json.loads(row[0]) for row in conn.execute("SELECT payload_json FROM task_events WHERE job_id=? AND event_type='picture_packet_output_measured'", (case.job.id,))]
    assert len(receipts) == 2 and all(row['consumption_known'] and row['output_bytes'] > 0 for row in receipts)
    usage = repo.narration_units.creation_narration_usage('local', case.job.id)['scope']['usage']
    assert usage['generated_bytes'] >= sum(row['output_bytes'] for row in receipts)
    scheduler.close()


@pytest.mark.parametrize('attack', ['parent_bytes', 'scope_shrink'])
def test_packet_copy_before_start_rechecks_original_parent_and_quota(tmp_path, monkeypatch, attack):
    from app.creation.execution_budget_scope import BudgetScopeExhausted
    case, service, budget, store, plan, original_next = _packet_case(tmp_path, monkeypatch)
    intent = original_next(case.repo, case.scheduler, case.job)
    case.scheduler.submit(intent, case.actor)
    grant = case.scheduler.pick_and_grant()
    assert grant is not None
    baseline = case.repo.execution_budget_scope_usage('local', 'isolated-local-goal')['usage']
    if attack == 'parent_bytes':
        record = case.repo.execution_records.get_artifact_record('local', plan['leaf_artifact_ids'][0])
        with store.resolve_file(record.logical_ref).open('r+b') as file:
            file.write(b'changed')
        error = PermissionError
    else:
        case.repo.authorize_execution_budget_scope('local', case.task_id, case.actor,
            scope_id='isolated-local-goal', expected_revision=0, request_id='shrink-before-copy-start',
            source_ref='isolated-test:copy-quota', target_task_ids=[case.task_id],
            limits={'execution_seconds': budget.preparation_timeout_seconds - 1, 'generated_bytes': None},
            policy_kind='explicit_total', authorization_guard=lambda conn: None)
        error = BudgetScopeExhausted
    with pytest.raises(error):
        case.executor.execute(grant, case.scheduler)
    current = case.repo.execution_budget_scope_usage('local', 'isolated-local-goal')['usage']
    assert current['unit_count'] == baseline['unit_count']
    assert current['generated_bytes'] == baseline['generated_bytes']
    with case.repo._connect() as conn:
        assert conn.execute("SELECT count(*) FROM task_events WHERE job_id=? AND event_type='picture_packet_output_measured'",
            (case.job.id,)).fetchone()[0] == 0
    case.scheduler.close()


@pytest.mark.parametrize('partial_copy', [False, True])
def test_packet_publication_unknown_keeps_original_reservation_and_receipt(tmp_path, monkeypatch, partial_copy):
    from app.device_scheduler import RecoveryBlocked
    case, service, budget, store, plan, original_next = _packet_case(tmp_path, monkeypatch)
    monkeypatch.setattr('app.creation.packet_copy_assembly.packet_publication_mode', lambda paths: 'copy')
    intent = original_next(case.repo, case.scheduler, case.job)
    case.scheduler.submit(intent, case.actor)
    grant = case.scheduler.pick_and_grant()
    publish = store.publish_file
    def interrupted(logical_ref, source, **kwargs):
        def stop():
            from pathlib import Path
            path = Path(kwargs['temporary_path'])
            if not partial_copy or path.exists() and path.stat().st_size > 0:
                raise OSError('controlled publication interrupted before its cleanup')
        return publish(logical_ref, source, **{**kwargs, 'check': stop})
    monkeypatch.setattr(store, 'publish_file', interrupted)
    if partial_copy:
        case.executor.execute(grant, case.scheduler)
        assert case.scheduler._get(grant.request_id).state == 'failed'
        case.scheduler.assert_released(grant)
    else:
        with pytest.raises(RecoveryBlocked, match='真实新文件字节未知'):
            case.executor.execute(grant, case.scheduler)
    usage = case.repo.execution_budget_scope_usage('local', 'isolated-local-goal')['usage']
    event = case.repo.execution_records.get_task_event('local', f'event_{grant.request_id}_{grant.generation}_picture_output')
    if partial_copy:
        assert usage['reserved_bytes'] == 0 and usage['unknown_unit_count'] == 0
        assert event.payload['consumption_known'] is True and event.payload['output_bytes'] > 0
    else:
        assert usage['reserved_bytes'] > 0 and usage['unknown_unit_count'] == 1
        assert event.payload['consumption_known'] is False and event.payload['output_bytes'] is None
    with pytest.raises(KeyError):
        case.repo.execution_records.get_artifact_record('local', plan['units'][0]['artifact_id'])
    case.scheduler.close()


def test_successor_preparation_failure_keeps_completed_packet_and_settled_usage(tmp_path, monkeypatch):
    case, service, budget, store, plan, original_next = _packet_case(tmp_path, monkeypatch)
    intent = original_next(case.repo, case.scheduler, case.job)
    case.scheduler.submit(intent, case.actor)
    grant = case.scheduler.pick_and_grant()
    original = service.next_unit
    def refuse_successor(job, **kwargs):
        if kwargs.get('prepare'):
            case.repo.execution_records.append_task_event(TaskEvent('partial-successor', 'local',
                case.task_id, case.job.id, 'partial_successor_preparation', {}), connection=kwargs['connection'])
            raise ValueError('next audio clock is outside preparation')
        return original(job, **kwargs)
    monkeypatch.setattr(service, 'next_unit', refuse_successor)
    case.executor.execute(grant, case.scheduler)
    assert case.scheduler._get(grant.request_id).state == 'done'
    job = case.repo.job_records.get_job_run('local', case.job.id)
    assert job.status == 'failed' and job.failure_reason == 'next audio clock is outside preparation'
    with pytest.raises(KeyError):
        case.repo.execution_records.get_task_event('local', 'partial-successor')
    artifact = plan['units'][0]['artifact_id']
    record, path, _facts = service._parent(job, artifact, plan['recipe_digest'])
    assert hashlib.sha256(path.read_bytes()).hexdigest() == record.sha256
    usage = case.repo.execution_budget_scope_usage('local', 'isolated-local-goal')['usage']
    assert usage['unknown_unit_count'] == 0 and usage['reserved_bytes'] == 0
    # Older builds marked the already-published producer failed when its successor
    # preparation raised. Only its successful transform plus exact settlement may
    # recover that immutable output; failed state alone never proves completion.
    with case.repo._connect() as conn:
        conn.execute("UPDATE device_work_requests SET state='failed' WHERE id=?", (grant.request_id,))
    assert service._parent(job, artifact, plan['recipe_digest'])[0] == record
    with case.repo._connect() as conn:
        conn.execute("DELETE FROM task_events WHERE job_id=? AND event_type='task_execution_unit_settled' "
            "AND json_extract(payload_json,'$.usage_id')=?", (job.id, f'{grant.request_id}:{grant.generation}'))
    with pytest.raises(ValueError, match='完成回执'):
        service._parent(job, artifact, plan['recipe_digest'])
    case.scheduler.close()


@pytest.mark.parametrize('corrupt', [False, True])
def test_packet_parent_admission_reads_only_stats_and_sha_runs_in_original_grant(tmp_path, monkeypatch, corrupt):
    import builtins
    import io
    import os
    from pathlib import Path
    import app.device_resource_configuration as identities
    import app.montage as media
    allowed = [False]
    verified_grants, copied, corrupt_parent_ids = [], [], []
    def guard_before_prepare(case, service, store, artifact_ids):
        parent_paths = {store.resolve_file(case.repo.execution_records.get_artifact_record('local', identity).logical_ref)
            for identity in artifact_ids}
        if corrupt:
            # The first request consumes the first pair; a set could select the untouched third leaf.
            corrupt_parent_ids.append(artifact_ids[0])
            record = case.repo.execution_records.get_artifact_record('local', artifact_ids[0])
            with store.resolve_file(record.logical_ref).open('r+b') as file:
                file.write(b'changed')
        def guarded(original):
            def call(path, *args, **kwargs):
                if isinstance(path, (str, bytes, os.PathLike)) and Path(os.fsdecode(path)).resolve() in parent_paths:
                    assert allowed[0], 'admission/master/prepare must not read parent media bytes'
                return original(path, *args, **kwargs)
            return call
        monkeypatch.setattr(builtins, 'open', guarded(builtins.open))
        monkeypatch.setattr(io, 'open', guarded(io.open))
        monkeypatch.setattr(os, 'open', guarded(os.open))
        hash_file = identities._hash_file
        def no_admission_hash(path):
            assert Path(path).resolve() not in parent_paths, 'parent SHA belongs to original Grant, not admission/cache'
            return hash_file(path)
        monkeypatch.setattr(identities, '_hash_file', no_admission_hash)
        verify = service._verify_parent_bytes
        def in_grant(parents, context):
            case.scheduler.assert_grant(context.grant)
            verified_grants.append((context.grant.request_id, context.grant.generation))
            allowed[0] = True
            try:
                return verify(parents, context)
            finally:
                allowed[0] = False
        monkeypatch.setattr(service, '_verify_parent_bytes', in_grant)
        concatenate = media.concatenate_granted_picture_fragments
        def copy_only_after_sha(*args, **kwargs):
            assert not corrupt, 'bad original parent SHA must be rejected before packet copy/publication'
            assert verified_grants
            copied.append(True)
            return concatenate(*args, **kwargs)
        monkeypatch.setattr(media, 'concatenate_granted_picture_fragments', copy_only_after_sha)
    case, service, budget, store, plan, original_next = _packet_case(tmp_path, monkeypatch,
        before_prepare=guard_before_prepare)
    if corrupt:
        assert corrupt_parent_ids[0] in plan['units'][0]['parents']
    assert service.master(case.job) is None
    intent = original_next(case.repo, case.scheduler, case.job)
    case.scheduler.submit(intent, case.actor)
    grant = case.scheduler.pick_and_grant()
    assert grant is not None and not verified_grants
    case.executor.execute(grant, case.scheduler)
    assert verified_grants == [(grant.request_id, grant.generation)]
    request = case.scheduler._get(grant.request_id)
    if corrupt:
        assert not copied and request.state == 'failed'
        assert '完整SHA' in case.repo.job_records.get_job_run('local', case.job.id).failure_reason
        measured = case.repo.execution_records.get_task_event('local', f'event_{grant.request_id}_{grant.generation}_picture_output')
        assert measured.payload['consumption_known'] is True and measured.payload['output_bytes'] == 0
        with pytest.raises(KeyError):
            case.repo.execution_records.get_artifact_record('local', plan['units'][0]['artifact_id'])
    else:
        assert copied == [True] and request.state == 'done'
        checkpoint = case.repo.execution_records.get_task_event('local', f'event_{grant.request_id}_{grant.generation}_picture_parents_verified')
        assert len(checkpoint.payload['parents']) == 2
        assert service.master(case.repo.job_records.get_job_run('local', case.job.id)) is None
    case.scheduler.close()


def test_staged_publication_lost_receipt_keeps_reservation(tmp_path, monkeypatch):
    from app.device_scheduler import RecoveryBlocked
    from app.packet_copy_policy import packet_publication_mode
    case, service, _budget, store, plan, original_next = _packet_case(tmp_path, monkeypatch)
    if packet_publication_mode({'staging': tmp_path, 'published': store.storage_root}) != 'atomic_rename':
        case.scheduler.close()
        pytest.skip('Same-volume POSIX publication')
    case.scheduler.submit(original_next(case.repo, case.scheduler, case.job), case.actor)
    grant = case.scheduler.pick_and_grant()
    original = store.publish_staged_file

    def interrupt(*args, **kwargs):
        original(*args, **kwargs)
        raise OSError('no publication receipt')

    monkeypatch.setattr(store, 'publish_staged_file', interrupt)
    with pytest.raises(RecoveryBlocked, match='真实新文件字节未知'):
        case.executor.execute(grant, case.scheduler)
    usage = case.repo.execution_budget_scope_usage('local', 'isolated-local-goal')['usage']
    assert usage['reserved_bytes'] > 0 and usage['unknown_unit_count'] == 1
    event = case.repo.execution_records.get_task_event('local', f'event_{grant.request_id}_{grant.generation}_picture_output')
    assert event.payload['consumption_known'] is False and event.payload['output_bytes'] is None
    with pytest.raises(KeyError):
        case.repo.execution_records.get_artifact_record('local', plan['units'][0]['artifact_id'])
    case.scheduler.close()


def test_prelink_interruption_settles_only_the_original_staging_and_manifest(tmp_path, monkeypatch):
    from pathlib import Path
    case, _, _, store, _, original_next = _packet_case(tmp_path, monkeypatch)
    case.scheduler.submit(original_next(case.repo, case.scheduler, case.job), case.actor)
    grant = case.scheduler.pick_and_grant()
    resources = case.scheduler._get(grant.request_id).resources
    if resources['publication_mode'] != 'atomic_rename':
        case.scheduler.close()
        pytest.skip('Same-volume POSIX publication')

    def interrupt(*args):
        raise OSError('interrupted during SHA before link')

    monkeypatch.setattr(store, '_describe_stream', interrupt)
    case.executor.execute(grant, case.scheduler)
    case.scheduler.assert_released(grant)
    assert case.scheduler._get(grant.request_id).state == 'failed'
    assert not Path(resources['publication_target']['path']).exists()
    expected = sum(Path(resources['write_files'][role]).stat().st_size for role in ('manifest', 'staging'))
    measured = case.repo.execution_records.get_task_event('local', f'event_{grant.request_id}_{grant.generation}_picture_output')
    assert measured.payload['consumption_known'] and measured.payload['output_bytes'] == expected
    usage = case.repo.execution_budget_scope_usage('local', 'isolated-local-goal')['usage']
    assert usage['reserved_bytes'] == 0 and usage['unknown_unit_count'] == 0
    case.scheduler.close()


@pytest.mark.parametrize('change', ['new_staging', 'rewritten_target', 'during_guard'])
def test_published_packet_requires_original_files_before_registration(tmp_path, monkeypatch, change):
    import os
    import time
    from pathlib import Path
    from app.device_scheduler import RecoveryBlocked
    case, service, _, store, plan, original_next = _packet_case(tmp_path, monkeypatch)
    case.scheduler.submit(original_next(case.repo, case.scheduler, case.job), case.actor)
    grant = case.scheduler.pick_and_grant()
    resources = case.scheduler._get(grant.request_id).resources
    if resources['publication_mode'] != 'atomic_rename':
        case.scheduler.close()
        pytest.skip('Same-volume POSIX publication')
    staging = Path(resources['write_files']['staging'])
    original = store.publish_staged_file

    target = Path(resources['publication_target']['path'])

    def change_after_publication(*args, **kwargs):
        receipt = original(*args, **kwargs)
        if change == 'new_staging':
            with staging.open('xb') as independent:
                independent.write(b'unrelated')
        else:
            before = target.stat()
            time.sleep(0.02)  # Cross the filesystem timestamp tick before the independent write.
            with target.open('r+b') as output:
                output.write(b'changed')
            os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
            assert target.stat().st_ctime_ns != before.st_ctime_ns
        return receipt

    if change == 'during_guard':
        execute = service.execute

        def execute_interleaved(job, *, publication_guard, **kwargs):
            def guard(conn):
                publication_guard(conn)
                with staging.open('xb') as independent:
                    independent.write(b'unrelated')
            return execute(job, publication_guard=guard, **kwargs)

        monkeypatch.setattr(service, 'execute', execute_interleaved)
    else:
        monkeypatch.setattr(store, 'publish_staged_file', change_after_publication)
    with pytest.raises(RecoveryBlocked, match='真实新文件字节未知'):
        case.executor.execute(grant, case.scheduler)
    measured = case.repo.execution_records.get_task_event('local', f'event_{grant.request_id}_{grant.generation}_picture_output')
    assert measured.payload['consumption_known'] is False and measured.payload['output_bytes'] is None
    if change in {'new_staging', 'during_guard'}:
        assert staging.read_bytes() == b'unrelated'
    assert target.stat().st_size > 0
    with pytest.raises(KeyError):
        case.repo.execution_records.get_artifact_record('local', plan['units'][0]['artifact_id'])
    case.scheduler.close()
