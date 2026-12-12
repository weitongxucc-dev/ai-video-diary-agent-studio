from dataclasses import replace
from pathlib import Path
import json
import subprocess
import sys
import time
from types import SimpleNamespace
import wave

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from _media_preview_test_fixtures import ControlledProcesses, register_synthetic_profiles
from app.creation.segment_production_use_case import SegmentRevisionPreparationRequired
from app.creation_execution import CreationStageGrantContext, next_creation_intent, submit_creation_stage
from app.device_scheduler import DeviceScheduler, RecoveryBlocked, SubmissionIntent
from app.granted_subprocess import run_granted_command
from app.host_resource_probes import HostBudget, HostResourceProbe, narration_scope_basis, narration_write_volumes_valid
from app.narration import NarrationGenerator, VoicePreviewService
from app.profile_preview_execution import profile_preview_registration, submit_profile_preview
from app.schemas import NarrationRevisionRequest
from app.task_segment_routes import build_task_segment_router
from app.voice_clone import VoiceCloneResult
from test_creation_execution import (
    _configure_prepared_narration, _narration_units_case, _segment_units_case, _submit_section_revision,
)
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
    budget, paths = _configure_prepared_narration(case, tmp_path, changed=changed)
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
    case = _segment_units_case(tmp_path, monkeypatch, declared_source=True,
        voice_reference_range=(1, 31), model_seconds=1.5)
    budget = case.owner.narration_budget
    paths = case.owner.narration_runtime_facts('local', case.task_id)['write_paths']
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

    original = Path(request.resources['narration_reference']['reference']['source_path'])
    original_data = original.read_bytes()
    trims = []

    def trim(scheduler, current_grant, argv, *, output_paths, max_output_file_bytes, **options):
        assert scheduler is case.scheduler and current_grant == grant
        assert argv[0] == 'ffmpeg' and argv[argv.index('-i') + 1] == str(original)
        assert max_output_file_bytes == budget.additional_disk_bytes - budget.max_output_bytes
        result = subprocess.run(argv, capture_output=True, check=True)
        derived_bytes = Path(output_paths[0]).stat().st_size
        assert budget.max_output_bytes < derived_bytes <= max_output_file_bytes
        trims.append(derived_bytes)
        return result

    monkeypatch.setattr('app.granted_subprocess.run_granted_command', trim)
    provider = RecordingVoiceProvider(paths['temporary'])
    case.stage.generator = NarrationGenerator(tmp_path / 'revision-output', provider)
    case.executor.execute(grant, case.scheduler)
    assert provider.calls, case.repo.job_records.get_job_run('local', revision['job_id']).failure_reason
    call, = provider.calls
    assert call['grant_context'].grant == grant
    assert call['max_output_seconds'] == request.resources['duration_seconds'] == 1.5
    assert call['grant_context'].max_output_bytes == request.resources['max_output_bytes'] == 641_536
    assert call['grant_context'].narration_output_usage == [0]
    assert call['reference_audio_path'] != original and original.read_bytes() == original_data
    with wave.open(str(call['reference_audio_path']), 'rb') as cropped:
        assert cropped.getnframes() == 480_000 and cropped.getframerate() == 16_000
    derived_bytes, = trims
    usage = case.repo.execution_records.get_task_event(
        'local', f'event_{revision["job_id"]}_unit_settle_{grant.generation}')
    assert usage.payload['output_bytes'] == derived_bytes + Path(call['output_path']).stat().st_size
    following = case.scheduler.pick_and_grant()
    assert following is not None and following.unit_key.startswith('segment_video:section_1:')
    case.scheduler.close()


@pytest.mark.parametrize("experimental", [True, False])
def test_revision_without_applicable_reference_budget_does_not_persist_or_queue(tmp_path, monkeypatch, experimental):
    case = _segment_units_case(tmp_path, monkeypatch, declared_source=True, experimental=experimental,
        voice_reference_range=None if experimental else (1, 31))
    try:
        submit_creation_stage(case.execution, case.scheduler, case.job, case.actor)
        case.executor.execute(case.scheduler.pick_and_grant(), case.scheduler)
        case.executor.execute(case.scheduler.pick_and_grant(), case.scheduler)
        jobs = case.repo.job_records.list_job_runs('local', case.task_id)
        requests = case.repo.job_records.list_creation_job_request_states('local', case.job.id)
        if experimental:
            message = '需要正式标定'
        else:
            budget = case.owner.narration_budget
            case.owner.narration_budget = case.stage.narration_budget = replace(
                budget, additional_disk_bytes=budget.max_output_bytes)
            message = '没有独立的参考派生字节额度'
        with pytest.raises(ValueError, match=message):
            _submit_section_revision(case)
        assert case.repo.job_records.list_job_runs('local', case.task_id) == jobs
        assert case.repo.job_records.list_creation_job_request_states('local', case.job.id) == requests
    finally:
        case.scheduler.close()


@pytest.mark.parametrize("phase", ["without_queue", "audio_queued", "audio_saved"])
def test_original_revision_recovery_checks_only_unfinished_audio_budget(tmp_path, monkeypatch, phase):
    case = _segment_units_case(tmp_path, monkeypatch, declared_source=True)
    try:
        submit_creation_stage(case.execution, case.scheduler, case.job, case.actor)
        for _ in range(2):
            case.executor.execute(case.scheduler.pick_and_grant(), case.scheduler)
        for request in case.repo.job_records.list_creation_job_request_states('local', case.job.id):
            if request['state'] == 'waiting':
                case.scheduler.cancel(request['id'], case.actor)

        runtime = SimpleNamespace(scheduler=case.scheduler, wake=lambda: None,
            registrations={'creation_job': SimpleNamespace(owner=case.owner)})
        if phase == "without_queue":
            def interrupted(*_args, **_kwargs):
                raise RuntimeError("host stopped before submission")

            with monkeypatch.context() as interrupted_submission:
                interrupted_submission.setattr(case.scheduler, "submit", interrupted)
                with pytest.raises(RuntimeError, match="stopped before submission"):
                    _submit_section_revision(case)
        else:
            _submit_section_revision(case)
        original = case.segments.read_request('local', case.task_id, 'revision_1', case.actor)
        job_id = original["job_id"]
        if phase == "audio_saved":
            audio = case.scheduler.pick_and_grant()
            assert audio.unit_key.startswith("segment_revision:") and audio.owner_id == job_id
            case.executor.execute(audio, case.scheduler)
            original_video = case.scheduler.pick_and_grant()
            assert original_video.unit_key.startswith("segment_video:section_1:")

            def render_failed(*_args, **_kwargs):
                raise ValueError("controlled render failure")

            with monkeypatch.context() as failed_video:
                failed_video.setattr(case.segments.renderer, "render", render_failed)
                case.executor.execute(original_video, case.scheduler)
            assert case.segments.read_request('local', case.task_id, 'revision_1', case.actor)['status'] == 'failed'
        calls = list(case.generated)
        original = case.segments.read_request('local', case.task_id, 'revision_1', case.actor)
        budget = case.owner.narration_budget
        case.owner.narration_budget = case.stage.narration_budget = replace(
            budget, input_scope='single_call_experiment_v1', preparation_backend_identity=None,
            preparation_shape_digest=None, preparation_receipt_sha256=None)

        if phase == "audio_saved":
            resumed = case.segments.resume_request('local', case.task_id, 'revision_1', case.actor, runtime=runtime)
            assert resumed["job_id"] == job_id
            case.segments.recover(runtime)
            video = case.scheduler.pick_and_grant()
            assert video.request_id == original_video.request_id and video.owner_id == job_id
            case.executor.execute(video, case.scheduler)
            assert case.segments.read_request('local', case.task_id, 'revision_1', case.actor)['status'] == 'succeeded'
        else:
            if phase == "audio_queued":
                queued, = original["device_requests"]
                work = case.scheduler._get(queued["id"])
                intent = SubmissionIntent(work.workspace_id, work.owner_type, work.owner_id,
                    work.input_digest, work.unit_key, work.policy)
                with pytest.raises(SegmentRevisionPreparationRequired):
                    case.segments.verify_submission(intent, case.actor, case.owner)
            with pytest.raises(SegmentRevisionPreparationRequired, match="需要正式标定"):
                case.segments.resume_request('local', case.task_id, 'revision_1', case.actor, runtime=runtime)
            case.segments.recover(runtime)
            assert case.scheduler.pick_and_grant() is None
            unchanged = case.segments.read_request('local', case.task_id, 'revision_1', case.actor)
            assert unchanged["job_id"] == job_id
            assert [item["id"] for item in unchanged["device_requests"]] == [
                item["id"] for item in original["device_requests"]]
            if phase == "audio_queued":
                blocked, = unchanged["device_requests"]
                assert blocked["state"] == "blocked" and blocked["wait_reason"] == "dependency"
                assert case.scheduler._get(blocked["id"]).last_grant_generation is None
        assert case.generated == calls
    finally:
        case.scheduler.close()


@pytest.mark.parametrize('entry', ['http', 'cold_start', 'released', 'reconciled'])
@pytest.mark.parametrize('prepared_shape', [None, 'reference_text'], ids=['same_shape', 'other_shape'])
def test_experimental_revision_keeps_original_receipt_after_formal_preparation(tmp_path, monkeypatch, entry, prepared_shape):
    case = _segment_units_case(tmp_path, monkeypatch, declared_source=True)
    try:
        submit_creation_stage(case.execution, case.scheduler, case.job, case.actor)
        for _ in range(2):
            case.executor.execute(case.scheduler.pick_and_grant(), case.scheduler)
        _, revision, runtime = _submit_section_revision(case)
        (queued,) = revision['device_requests']
        original = case.scheduler._get(queued['id'])
        original_generation = None
        if entry == 'reconciled':
            grant = case.scheduler.pick_and_grant()
            assert grant.request_id == original.id
            original_generation = grant.generation
            job = case.repo.job_records.get_job_run('local', revision['job_id'])
            assert job.status == 'queued' and job.attempt == 0 and job.started_at is None
            case.scheduler.close()
            case.scheduler = runtime.scheduler = DeviceScheduler(case.repo.database_path, tmp_path / 'units.lock',
                owners=case.owner, resources=case.resources, processes=ControlledProcesses())
            assert case.scheduler.reconcile_released() == original_generation
            recovered = case.scheduler._get(original.id)
            assert recovered.state == 'waiting' and recovered.last_grant_generation == original_generation
            revision = case.segments.read_request('local', case.task_id, 'revision_1', case.actor)

        original_budget = case.owner.narration_budget
        if prepared_shape:
            budget, _ = _configure_prepared_narration(case, tmp_path, changed=prepared_shape)
            assert budget.preparation_shape_digest != original_budget.preparation_shape_digest
            if original_generation is not None:
                with pytest.raises(RecoveryBlocked, match='已有授予或结果未知'):
                    case.segments.recover(runtime)

        resources = original.resources.copy()
        # Restore the historical receipt: experiments recorded the scope and its basis,
        # before the formal preparation identity and separate write reservations existed.
        for field in ('preparation_backend_identity', 'preparation_shape_digest',
                      'preparation_receipt_sha256', 'write_volumes'):
            del resources[field]
        resources.update(input_scope='single_call_experiment_v1',
                         budget_basis=narration_scope_basis('single_call_experiment_v1'))
        with case.repo._connect() as conn:
            conn.execute('UPDATE device_work_requests SET resources_json=? WHERE id=?',
                         (json.dumps(resources, sort_keys=True), original.id))
        if entry == 'released':
            case.scheduler.cancel(original.id, case.actor)
            case.repo.job_records.finish_job_run('local', revision['job_id'], status='cancelled',
                failure_reason='用户取消', impact='原音频尚未生成', repair_action='核对原请求后恢复')
            revision = case.segments.read_request('local', case.task_id, 'revision_1', case.actor)
        calls = list(case.generated)
        healthy_job_ids = {case.job.id}
        if entry == 'http':
            app = FastAPI()
            app.include_router(build_task_segment_router(
                workspace_for=lambda: lambda _request: 'local', case_for=lambda: lambda: case.segments,
                actor_for=lambda: lambda _request, _workspace: case.actor, http_error_for=lambda: HTTPException,
                automation_guard_for=lambda: lambda *_args: None, runtime_for=lambda: lambda: runtime,
                origin_for=None, production_for=None, conversations_for=None, file_response_for=None,
                route_names=('resume_creation_task_segment', 'creation_task_segment_request')))
            path = f'/api/creation-tasks/{case.task_id}/segment-requests/revision_1'
            with TestClient(app) as client:
                if prepared_shape:
                    with monkeypatch.context() as revoked:
                        revoked.setattr(case.owner, 'authorization_verdict', lambda *_args, **_kwargs: 'unauthorized')
                        assert client.post(f'{path}/resume').status_code == 403
                response = client.post(f'{path}/resume')
                assert response.status_code == 409 and '实验档' in response.json()['detail']
                receipt = client.get(path)
                assert receipt.status_code == 200 and receipt.json()['job_id'] == revision['job_id']
        elif entry == 'released':
            with pytest.raises(SegmentRevisionPreparationRequired, match='实验档'):
                case.segments.resume_request('local', case.task_id, 'revision_1', case.actor, runtime=runtime)
            case.segments.recover(runtime)
        elif not prepared_shape:
            old_job = case.repo.execution_records.get_task_event('local', f'event_{revision["job_id"]}_start')
            command = NarrationRevisionRequest.model_validate({**old_job.payload['command'], 'request_id': 'revision_2'})

            def stop_before_queue(*_args, **_kwargs):
                raise RuntimeError('host stopped before submission')

            with monkeypatch.context() as interrupted:
                interrupted.setattr(case.scheduler, 'submit', stop_before_queue)
                with pytest.raises(RuntimeError, match='stopped before submission'):
                    case.segments.submit_revision('local', case.task_id, case.actor, command, runtime=runtime)
            healthy = case.segments.read_request('local', case.task_id, command.request_id, case.actor)
            assert healthy['device_requests'] == []
            case.segments.recover(runtime)
            recovered = case.segments.read_request('local', case.task_id, command.request_id, case.actor)
            assert recovered['job_id'] == healthy['job_id']
            healthy_job_ids.add(recovered['job_id'])
            (formal_request,) = recovered['device_requests']
            assert case.scheduler._get(formal_request['id']).resources['input_scope'] == 'single_call_prepared_v1'
        else:
            case.segments.recover(runtime)

        if original_generation is not None:
            with pytest.raises(SegmentRevisionPreparationRequired, match='实验档'):
                case.segments.resume_request('local', case.task_id, 'revision_1', case.actor, runtime=runtime)
        receipt = case.segments.read_request('local', case.task_id, 'revision_1', case.actor)
        assert receipt['job_id'] == revision['job_id'] and receipt['device_requests'] == revision['device_requests']
        assert receipt['status'] == revision['status'] and case.scheduler._get(original.id).attempt_number == 1
        assert case.scheduler._get(original.id).resources == resources
        case.owner.narration_budget = case.stage.narration_budget = original_budget
        following = case.scheduler.pick_and_grant()
        assert following is not None and following.owner_id in healthy_job_ids
        assert case.scheduler._get(original.id).last_grant_generation == original_generation
        if original_generation is not None:
            with case.repo._connect() as conn:
                grants = conn.execute('SELECT permit_generation FROM device_request_queue_windows '
                    'WHERE request_id=? AND permit_generation IS NOT NULL', (original.id,)).fetchall()
            assert [row['permit_generation'] for row in grants] == [original_generation]
        assert case.generated == calls
    finally:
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
