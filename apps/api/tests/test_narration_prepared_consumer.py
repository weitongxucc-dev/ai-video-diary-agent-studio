from dataclasses import asdict, replace
from pathlib import Path
import sys
import time
from types import SimpleNamespace

import pytest

from _media_preview_test_fixtures import ControlledProcesses, register_synthetic_profiles
from app.creation.narration_pcm import narration_reference_facts
from app.creation_execution import CreationStageGrantContext, next_creation_intent, submit_creation_stage
from app.device_scheduler import DeviceScheduler, RecoveryBlocked
from app.granted_subprocess import run_granted_command
from app.host_resource_probes import HostBudget, HostResourceProbe, narration_write_volumes_valid
from app.narration import NarrationGenerator, VoicePreviewService
from app.narration_resource_preparation import narration_preparation_shape_digest
from app.profile_preview_execution import profile_preview_registration, submit_profile_preview
from app.profiles.contracts import profile_cache_identity
from app.voice_clone import VoiceCloneResult
from test_creation_execution import _narration_units_case, _segment_units_case, _submit_section_revision
from test_voice_clone import _write_wav


class RecordingVoiceProvider:
    model_id = 'test'
    ready = True
    supported_languages = ('zh',)
    supports_pronunciation_dictionary = True

    def __init__(self, temporary_root):
        self.temporary_root = Path(temporary_root)
        self.calls = []

    def generate_granted(self, **kwargs):
        kwargs['grant_context'].check()
        self.calls.append(kwargs)
        output = kwargs['output_path']
        _write_wav(output)
        return VoiceCloneResult(str(output), 1, 24000)


def _prepared_case(tmp_path, *, changed=None, case=None):
    if case is None:
        case = _narration_units_case(tmp_path, local_policy=True, duration_seconds=900)
    task = case.repo.task_records.get_creation_task('local', case.task_id)
    plan = case.repo.plan_records.get_creation_plan('local', task.plan_id)
    inputs, reference, _ = narration_reference_facts(case.repo, task, plan)
    source = case.repo.creation_execution_jobs.creation_narration_source_binding('local', case.job.id).payload
    shape = dict(voice_identity=profile_cache_identity(inputs.voice), reference=asdict(reference),
        reference_sha256=source['sha256'], reference_text=inputs.voice.reference_text, language='zh',
        pronunciation_dictionary=())
    if changed == 'reference_text':
        shape['reference_text'] += '另一份参考文案'
    elif changed == 'language':
        shape['language'] = 'en'
    elif changed == 'dictionary':
        shape['pronunciation_dictionary'] = ({'id': 'different-entry', 'version': 'v1'},)
    elif changed == 'source_bytes':
        shape['reference_sha256'] = 'e' * 64
    budget = replace(case.owner.narration_budget, input_scope='single_call_prepared_v1',
        preparation_backend_identity='a' * 64,
        preparation_shape_digest=narration_preparation_shape_digest(**shape),
        preparation_receipt_sha256='d' * 64)
    paths = {'database': str(case.repo.database_path.parent),
        'temporary': str(tmp_path / 'configured-runtime-temporary'),
        'model_cache': str(tmp_path / 'configured-runtime-cache'), 'output': str(tmp_path)}
    case.owner.narration_budget = case.stage.narration_budget = budget
    case.owner.narration_runtime_facts = lambda ws, tid: {
        'backend_identity': ('b' if changed == 'backend' else 'a') * 64, 'write_paths': paths}
    if changed == 'missing_runtime':
        case.owner.narration_runtime_facts = None
    return case, budget, paths


def test_prepared_owner_uses_real_shape_and_single_unit_bounds_for_long_goal(tmp_path):
    case, budget, paths = _prepared_case(tmp_path)
    provider = RecordingVoiceProvider(paths['temporary'])
    case.stage.generator = NarrationGenerator(tmp_path / 'output', provider)
    submit_creation_stage(case.execution, case.scheduler, case.job, case.actor)
    grant = case.scheduler.pick_and_grant()
    request = case.scheduler._get(grant.request_id)
    assert request.resources['input_scope'] == 'single_call_prepared_v1'
    assert request.resources['preparation_shape_digest'] == budget.preparation_shape_digest
    assert request.resources['duration_seconds'] == budget.max_duration_seconds < 900
    assert request.resources['write_volumes']['paths'] == paths
    assert narration_write_volumes_valid(request.resources, budget)
    case.executor.execute(grant, case.scheduler)
    call, = provider.calls
    assert call['grant_context'].grant == grant
    assert call['max_output_seconds'] == request.resources['duration_seconds']
    usage = case.repo.narration_units.creation_narration_usage('local', case.job.id)
    assert usage['used_output_bytes'] > 0
    assert usage['scope']['authorization']['scope_id'] == 'isolated-local-goal'
    following = case.scheduler.pick_and_grant()
    assert following is not None, case.repo.job_records.get_job_run('local', case.job.id).failure_reason
    assert case.scheduler._get(following.request_id).resources['section_id'] == 'section_2'
    case.scheduler.close()


@pytest.mark.parametrize('changed', ['reference_text', 'language', 'dictionary', 'source_bytes',
                                    'backend', 'missing_runtime'])
def test_prepared_budget_cannot_self_certify_different_authorized_inputs(tmp_path, changed):
    case, _, _ = _prepared_case(tmp_path, changed=changed)
    with pytest.raises(ValueError, match='形状|后端|实际执行器'):
        next_creation_intent(case.repo, case.scheduler, case.job)
    assert not case.generated
    usage = case.repo.narration_units.creation_narration_usage('local', case.job.id)
    assert usage['used_output_bytes'] == 0 and not usage['unsettled']
    case.scheduler.close()


def test_prepared_segment_revision_consumes_same_real_runtime_port(tmp_path, monkeypatch):
    case, budget, paths = _prepared_case(tmp_path, case=_segment_units_case(tmp_path, monkeypatch, declared_source=True))
    case.segments.narration_runtime_facts = case.owner.narration_runtime_facts
    submit_creation_stage(case.execution, case.scheduler, case.job, case.actor)
    case.executor.execute(case.scheduler.pick_and_grant(), case.scheduler)
    case.executor.execute(case.scheduler.pick_and_grant(), case.scheduler)
    _, revision, _ = _submit_section_revision(case)
    grant = case.scheduler.pick_and_grant()
    request = case.scheduler._get(grant.request_id)
    assert request.owner_id == revision['job_id'] and request.unit_key.startswith('segment_revision:')
    assert request.resources['preparation_shape_digest'] == budget.preparation_shape_digest
    assert request.resources['write_volumes']['paths'] == paths
    assert narration_write_volumes_valid(request.resources, budget)

    # The existing reference is still the only permitted source, even when a
    # different fully authorized voice in the same workspace is available.
    register_synthetic_profiles(case.repo, workspace_id='local', member_id=case.actor.member_id,
        person_id='other-person', voice_id='other-voice', voice_version='v1', language='zh', model_id='test')
    other_voice = case.repo.profile_records.get_versioned_voice_profile('local', 'other-voice', 'v1')
    context = CreationStageGrantContext(case.scheduler, grant, time.monotonic() + 60,
        request.resources['max_output_bytes'], request.resources['threads'])
    with pytest.raises(PermissionError, match='原作业许可之外'):
        case.repo.materialize_profile_reference(other_voice, grant_context=context, viewer_user_id=case.actor.member_id)

    # No physical host sampling or child execution in this regression.
    probe = HostResourceProbe(case.repo.database_path, disk_paths=(tmp_path,),
        budget=HostBudget(100, 0, None, 0, None, 10**9, narration=budget))
    assert probe.scene_runtime_limits(grant).max_process_rss_bytes == budget.max_process_rss_bytes
    with monkeypatch.context() as runtime_limits:
        runtime_limits.setattr(probe, '_grant_resources', lambda _: {
            **request.resources, 'duration_seconds': budget.max_duration_seconds + 1,
        })
        with pytest.raises(RecoveryBlocked, match='单次标定预算'):
            probe.scene_runtime_limits(grant)
        runtime_limits.setattr(probe, '_grant_resources', lambda _: {
            **request.resources, 'input_scope': 'single_call_experiment_v1',
        })
        with pytest.raises(RecoveryBlocked, match='单次配音许可'):
            probe.scene_runtime_limits(grant)
    with monkeypatch.context() as worker:
        worker.setattr('app.granted_subprocess.subprocess.Popen',
                       lambda *_a, **_k: pytest.fail('revision cannot start with a missing process probe'))
        with pytest.raises(RecoveryBlocked, match='缺少真实资源探针'):
            run_granted_command(case.scheduler, grant, [sys.executable, '-c', 'pass'],
                                timeout_seconds=2, max_stdout_bytes=64, max_stderr_bytes=64)

    provider = RecordingVoiceProvider(paths['temporary'])
    case.stage.generator = NarrationGenerator(tmp_path / 'revision-output', provider)
    case.executor.execute(grant, case.scheduler)
    assert provider.calls, case.repo.job_records.get_job_run('local', revision['job_id']).failure_reason
    call, = provider.calls
    assert call['grant_context'].grant == grant
    assert call['max_output_seconds'] == request.resources['duration_seconds'] == budget.max_duration_seconds
    assert str(call['reference_audio_path']) == request.resources['narration_reference']['reference']['source_path']
    following = case.scheduler.pick_and_grant()
    assert following is not None and following.unit_key.startswith('segment_video:section_1:')
    case.scheduler.close()


@pytest.mark.parametrize('scope', ['single_call_prepared_v1', 'single_call_experiment_v1', 'legacy_stage'])
def test_only_calibrated_voice_audition_passes_its_granted_model_limit(tmp_path, scope):
    case, budget, paths = _prepared_case(tmp_path)
    provider = RecordingVoiceProvider(paths['temporary'])
    voice = VoicePreviewService(tmp_path / 'output', provider)
    if scope != budget.input_scope:
        budget = replace(budget, input_scope=scope, preparation_backend_identity=None,
            preparation_shape_digest=None, preparation_receipt_sha256=None)
    paths = {**paths, 'output': str(voice.preview_output_path('local', 'test').parent)}
    registration = profile_preview_registration(case.repo, voice_service=voice, avatar_service=None,
        narration_budget=budget, presenter_budget=None,
        verify_identity=lambda candidate: 'ready' if candidate == case.actor else 'unauthorized',
        voice_runtime_facts=lambda *_: {'backend_identity': 'a' * 64, 'write_paths': paths})
    scheduler = DeviceScheduler(case.repo.database_path, tmp_path / 'voice-preview.lock',
        owners=registration.owner, resources=case.resources, processes=ControlledProcesses())
    runtime = SimpleNamespace(registrations={'media_preview': registration}, scheduler=scheduler, wake=lambda: None)
    inputs = {'voice_profile_id': 'voice_1', 'voice_version': 'v1', 'language': 'zh', 'preview_text': '听一段已授权的声音。'}
    run = voice.request(repository=case.repo, workspace_id='local', viewer_user_id=case.actor.member_id,
        prepare_only=True, member_identity=case.actor.identity_payload(), **inputs)
    run = submit_profile_preview(runtime, run, case.actor, inputs)
    try:
        grant = scheduler.pick_and_grant()
        request = scheduler._get(run.device_request_id)
        assert grant.request_id == request.id
        registration.executor.execute(grant, scheduler)
        saved = case.repo.preview_records.get_media_preview_run('local', 'voice', run.identity)
        assert saved.status == 'succeeded', saved.reason
        call, = provider.calls
        assert call['grant_context'].grant == grant
        if scope == 'single_call_prepared_v1':
            assert call['max_output_seconds'] == request.resources['duration_seconds'] == budget.max_duration_seconds
        else:
            assert 'max_output_seconds' not in call
    finally:
        scheduler.close()
        case.scheduler.close()
