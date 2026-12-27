"""Atomic current-timeline reopens and original failed-attempt boundaries, without media."""
from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

from app.creation.contracts import TaskEvent
from app.creation.editing.metadata_use_case import MetadataEditUseCase
from app.creation.packet_copy_assembly import PacketCopyAssembly
from app.creation.picture_fragment_assembly import PictureFragmentAssembly
from app.creation.render_generation import current_render_generation
from app.creation_execution import CreationJobOwnerVerifier, CpuRenderLimits, next_creation_intent
from app.device_scheduler import RecoveryBlocked
from app.media.picture_preview import PicturePreviewRenderer
from app.task_audio import TaskAudio
from test_host_resource_probes import _render_budget
from test_render_generation import advance_head, render_case as render_case
from test_source_task_use_case import source_case as source_case


@pytest.fixture
def reopened(render_case, tmp_path, monkeypatch):
    case = render_case
    monkeypatch.setattr("app.creation_execution.probe_export_hardware", lambda *_args: None)
    audio = TaskAudio(case.repo, case.store, tmp_path/'audio')
    metadata = MetadataEditUseCase(case.repo, case.store, output_root=tmp_path/'artifacts', audio_service=audio)
    renderer = PicturePreviewRenderer(case.repo, case.store, audio, metadata, None,
        verify_identity=lambda _: 'ready', presenter_model_ids={}, output_root=tmp_path/'artifacts',
        portrait_worker_path=tmp_path/'unused', temporary_root=tmp_path/'work')
    packet = PacketCopyAssembly(case.repo, case.store, tmp_path/'work', budget=None, reserve_bytes=1)
    budget = replace(_render_budget(), max_duration_seconds=30, max_pixel_seconds=1920*1080*30,
        max_width_px=1920, max_height_px=1080)
    case.leaf = PictureFragmentAssembly(case.repo, case.store, tmp_path/'work', metadata=metadata,
        picture_renderer=renderer, render_budget=budget, packet_copy_assembly=packet)
    case.owner = CreationJobOwnerVerifier(case.repo, picture_fragments=case.leaf, packet_copy_assembly=packet,
        cpu_render_limits=CpuRenderLimits(budget.max_output_bytes + 1, 1, 60),
        audio_mix_facts=lambda *_args, **_kwargs: {'sources': [], 'resources': {}})
    case.scheduler = SimpleNamespace(owners=case.owner)
    case.original_manifest = case.leaf.prepare(case.job, actor=case.actor, write_guard=lambda _: None)
    # An already completed original production is an input to this metadata
    # test, not a claim that the opaque source bytes were rendered here.
    with case.repo._connect() as conn:
        conn.execute("UPDATE job_runs SET status='succeeded' WHERE id=?", (case.job.id,))
    case.job = case.repo.job_records.get_job_run('local', case.job.id)
    advance_head(case, 'user-edit')
    return case


def database(case):
    with case.repo._connect() as conn:
        return tuple(conn.iterdump())


def test_scripted_reopen_rejects_duration_drift_before_device_planning(tmp_path):
    from app.creation.duration_requirement import DurationConflict
    from test_creation_execution import _render_version_fixture

    repo, task_id, script_id, digest, actor, execution, owner, scheduler, base, _ = _render_version_fixture(tmp_path, source_seconds=2)
    job = execution.start('local', task_id, script_id, digest, actor=actor)
    with repo._connect() as conn:
        conn.execute("UPDATE job_runs SET status='succeeded' WHERE id=?", (job.id,))
    job = repo.job_records.get_job_run('local', job.id)
    montage = repo.get_creation_task_montage_plan('local', task_id)
    montage.update(duration_seconds=2, clips=[*montage['clips'],
        {**montage['clips'][0], 'id': 'duplicate', 'timeline_start_seconds': 1, 'timeline_end_seconds': 2}])
    repo.montage_plan_adoption.save_creation_task_montage_plan('local', task_id, montage['id'], montage)
    repo.timeline_records.create_timeline_version(replace(base, id='edited', parent_version_id=base.id,
        sequence=2, snapshot={'montage': montage}))
    owner.cpu_render_limits = None

    with pytest.raises(DurationConflict):
        execution.rerender_current(job, actor, scheduler)
    assert repo.job_records.get_job_run('local', job.id) == job
    assert repo.job_records.list_creation_job_request_states('local', job.id) == []


@pytest.mark.parametrize('denied', [False, True])
def test_progressive_reopen_commits_scope_and_real_first_unit_atomically(reopened, monkeypatch, denied):
    case = reopened
    before = database(case)
    if denied:
        def reject(*args, **kwargs):
            assert kwargs['connection'].in_transaction
            assert current_render_generation(case.repo, case.job, connection=kwargs['connection'])
            raise PermissionError('controlled source revocation before submission')
        monkeypatch.setattr(case.owner, 'verify_submission', reject)
        with pytest.raises(PermissionError, match='revocation'):
            case.execution.rerender_current(case.job, case.actor, case.scheduler)
        assert database(case) == before
        return
    assert case.execution.rerender_current(case.job, case.actor, case.scheduler)
    queued = case.repo.job_records.get_job_run('local', case.job.id)
    assert queued.status == 'queued' and queued.input_digest == case.job.input_digest
    generation = current_render_generation(case.repo, queued)
    assert generation['input_timeline_version_id'] == case.task.current_timeline_version_id
    manifest = case.leaf.manifest(queued, actor=case.actor)
    assert manifest['head'] == case.task.current_timeline_version_id
    assert manifest['digest'] != case.original_manifest['digest']
    preserved = case.repo.execution_records.get_task_event('local', f'event_{case.job.id}_picture_fragment_manifest')
    assert preserved.payload == case.original_manifest
    # Choosing from an already sealed picture must not qualify the whole timeline
    # twice. Submission is a separate decision and must still re-read its inputs.
    qualified = []
    read_inputs = case.leaf._inputs
    def observe_inputs(job, actor, *, connection):
        assert connection.in_transaction
        qualified.append(job.id)
        return read_inputs(job, actor, connection=connection)
    with monkeypatch.context() as observations:
        observations.setattr(case.leaf, '_inputs', observe_inputs)
        intent = next_creation_intent(case.repo, case.scheduler, queued)
        assert intent.unit_key.startswith('render:picture-fragment:v1:')
        assert qualified == [queued.id]
        qualified.clear()
        verified = case.owner.verify_submission(intent, case.actor)
        assert qualified == [queued.id]
    assert verified.resources['render_generation_id'] == generation['render_generation_id']
    request = SimpleNamespace(**{**verified.__dict__, 'state':'waiting'})
    with case.repo.execution_inputs.creation_execution_read() as conn:
        assert case.owner.check_current(request, conn) == 'ready'
        foreign = SimpleNamespace(**{**request.__dict__, 'resources':{
            **request.resources, 'render_generation_id':'f'*64}})
        assert case.owner.check_current(foreign, conn) == 'stale'
    assert len(case.execution.jobs('local', case.task.id)) == 1
    advance_head(case, 'later-edit')
    with case.repo.execution_inputs.creation_execution_read() as conn:
        assert case.owner.check_current(request, conn) == 'stale'


@pytest.mark.parametrize('status', ['failed', 'cancelled'])
@pytest.mark.parametrize('unknown', [False, True])
def test_settled_scope_retries_without_transferring_scope_but_unknown_stays_bound(reopened, status, unknown):
    case = reopened
    assert case.execution.rerender_current(case.job, case.actor, case.scheduler)
    generation = current_render_generation(case.repo, case.job)
    with case.repo._connect() as conn:
        conn.execute("UPDATE job_runs SET status=? WHERE id=?", (status, case.job.id))
        if unknown:
            case.repo.execution_records.append_task_event(TaskEvent('unsettled-start', 'local', case.task.id,
                case.job.id, 'task_execution_unit_started', {'usage_id':'original-request:17'}), connection=conn)
    if status == 'cancelled':
        from app.creation.delivery_adoption_recovery import DeliveryAdoptionRecovery
        advance_head(case, 'edit-after-cancel')
        recovery = DeliveryAdoptionRecovery(SimpleNamespace(repository=case.repo))
        cancelled = case.repo.job_records.get_job_run('local', case.job.id)
        assert recovery.continue_adoption(case.scheduler, cancelled, case.actor, owner=case.owner) is None
    before = database(case)
    if unknown:
        with pytest.raises(RecoveryBlocked, match='未结清'):
            case.execution.retry('local', case.task.id, member_id=case.actor.member_id)
        assert database(case) == before
    else:
        retried = case.execution.retry('local', case.task.id, member_id=case.actor.member_id)
        assert retried.id != case.job.id and retried.input_digest == case.job.input_digest
        start = case.repo.creation_execution_jobs.creation_execution_input('local', retried.id)
        assert not any(key in start for key in ('operation','render_generation_id','render_input_timeline_version_id',
            'render_request_id','render_unit_key'))
        assert current_render_generation(case.repo, retried) is None
        assert case.repo.job_records.get_job_run('local', case.job.id).status == status
        assert current_render_generation(case.repo, case.job, require_current_head=False) == generation


@pytest.mark.parametrize('status', ['succeeded', 'failed'])
@pytest.mark.parametrize('unknown', [False, True])
def test_edited_output_reopens_original_settled_job_and_preserves_previous_scope(reopened, status, unknown):
    case = reopened
    assert case.execution.rerender_current(case.job, case.actor, case.scheduler)
    previous = current_render_generation(case.repo, case.job)
    with case.repo._connect() as conn:
        conn.execute('UPDATE job_runs SET status=? WHERE id=?', (status, case.job.id))
        if unknown:
            case.repo.execution_records.append_task_event(TaskEvent('unsettled-output', 'local', case.task.id,
                case.job.id, 'task_execution_unit_started', {'usage_id':'output:1'}), connection=conn)
    case.job = case.repo.job_records.get_job_run('local', case.job.id)
    advance_head(case, 'repaired-animation')
    before = database(case)
    if unknown:
        with pytest.raises(RecoveryBlocked, match='结清'):
            case.execution.rerender_current(case.job, case.actor, case.scheduler)
        assert database(case) == before
        return
    assert case.execution.rerender_current(case.job, case.actor, case.scheduler)
    queued = case.repo.job_records.get_job_run('local', case.job.id)
    assert queued.status == 'queued' and queued.input_digest == case.job.input_digest
    assert current_render_generation(case.repo, queued)['input_timeline_version_id'] == 'repaired-animation'
    old = case.repo.execution_records.get_task_event('local',
        f"event_{case.job.id}_render_generation_{previous['render_generation_id']}")
    assert old.payload == previous
    assert len(case.execution.jobs('local', case.task.id)) == 1
    intent = next_creation_intent(case.repo, case.scheduler, queued)
    assert case.owner.verify_submission(intent, case.actor).resources['render_input_timeline_version_id'] == 'repaired-animation'


def test_start_after_an_earlier_retry_uses_latest_original_job(reopened, monkeypatch):
    from app.creation.execution_control import CreationExecutionControl
    import app.creation.execution_control as controls
    case = reopened
    with case.repo._connect() as conn:
        conn.execute("UPDATE job_runs SET status='failed' WHERE id=?", (case.job.id,))
    latest = case.execution.retry('local', case.task.id, member_id=case.actor.member_id)
    with case.repo._connect() as conn:
        conn.execute("UPDATE job_runs SET status='succeeded' WHERE id=?", (latest.id,))
    control = CreationExecutionControl(case.repo, case.execution, None, None)
    monkeypatch.setattr(control, 'render_valid', lambda *a, **kw: False)
    monkeypatch.setattr(control, 'status', lambda *a, **kw: case.execution.latest('local', case.task.id))
    submitted = []
    monkeypatch.setattr(controls, 'submit_creation_stage', lambda execution, scheduler, job, actor: submitted.append(job.id))
    runtime = SimpleNamespace(registrations={'creation_job':SimpleNamespace(owner=case.owner)},
        scheduler=case.scheduler, wake=lambda: None)
    result = control.start('local', case.task.id, None, latest.input_digest, case.actor, runtime, verify_media=False)
    assert result.id == latest.id and result.status == 'queued'
    assert submitted == [latest.id]
    assert len(case.execution.jobs('local', case.task.id)) == 2


def test_admission_failure_without_timeline_uses_execution_retry(render_case):
    """A pre-montage admission failure must not enter current-output reopen."""
    case = render_case
    with case.repo._connect() as conn:
        row = conn.execute(
            "SELECT payload FROM creation_tasks WHERE workspace_id=? AND id=?",
            ('local', case.task.id),
        ).fetchone()
        payload = json.loads(row['payload'])
        payload['current_timeline_version_id'] = None
        conn.execute(
            "UPDATE creation_tasks SET payload=? WHERE workspace_id=? AND id=?",
            (json.dumps(payload), 'local', case.task.id),
        )
        conn.execute("UPDATE job_runs SET status='failed' WHERE workspace_id=? AND id=?", ('local', case.job.id))
        case.repo.execution_records.append_task_event(TaskEvent(
            id=f'event_{case.job.id}_admission_failed', workspace_id='local', task_id=case.task.id,
            job_id=case.job.id, event_type='creation_execution_stage',
            payload={'stage': 'admission', 'status': 'failed', 'reason': 'audio budget'},
        ), connection=conn)
    case.task = case.repo.task_records.get_creation_task('local', case.task.id)
    case.job = case.repo.job_records.get_job_run('local', case.job.id)
    case.scheduler = SimpleNamespace(owners=SimpleNamespace())

    assert case.execution.rerender_current(case.job, case.actor, case.scheduler) is False
    retried = case.execution.retry(
        'local', case.task.id, member_id=case.actor.member_id,
        admission_recheck=lambda _rejection: True,
    )
    assert retried.id != case.job.id
    assert retried.input_digest == case.job.input_digest
