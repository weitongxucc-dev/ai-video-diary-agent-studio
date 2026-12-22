"""Task-specific route and definite pre-submit refusal, without media execution."""
from dataclasses import replace
from threading import Event, RLock
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.assistant.task_business import TaskBusiness
from app.assistant.task_business_adapter import TaskBusinessAdapter
from app.assistant.task_business_errors import TaskBusinessRejected
from app.creation.execution_control import CreationExecutionControl, task_execution_requirements
from app.device_preparation_application import DevicePreparationConflict
from app.montage_resource_preparation import MontagePreparationNotApplicable
from test_source_task_use_case import source_case as source_case


CPU_SHAPE = dict(width_px=16, height_px=16, frame_rate=1, duration_seconds=1,
                 clip_count=1, audio_input_count=1, sample_rate=8000, channels=1)


def prepared_source(case):
    receipt = case.use_case.create(case.command, case.actor)
    task = case.repo.task_records.get_creation_task(case.actor.workspace_id, receipt['task_id'])
    plan = case.repo.plan_records.get_creation_plan(case.actor.workspace_id, task.plan_id)
    return task, plan


def database_snapshot(repo):
    with repo._connect() as conn:
        return list(conn.iterdump())


def test_source_edit_route_does_not_confuse_editor_stage_or_completed_output_with_pending_work(source_case, monkeypatch):
    case = source_case
    task, plan = prepared_source(case)
    before = database_snapshot(case.repo)
    control = CreationExecutionControl(case.repo, SimpleNamespace(latest=lambda *_: None), None, case.verify)
    expected = {'task_kind': 'source_video_edit', 'next_required_stage': 'render',
                'not_applicable_preparation_kinds': ['narration', 'montage']}
    assert task.stage == 'montage' and task.confirmed_script_id is None and task.narration_cache_key is None
    preview = control.preview(task.workspace_id, task.id)
    status = control.status_summary(task.workspace_id, task.id)
    assert preview['task_execution'] == status['task_execution'] == expected
    assert preview['requirements']['can_continue'] is True
    assert status['job'] is None and status['current_stage'] is None
    assert task_execution_requirements(replace(task, output_ready=True), plan)['next_required_stage'] is None
    assert task_execution_requirements(task, replace(plan, source_media=None)) == {
        'task_kind': 'scripted_creation', 'next_required_stage': None,
        'not_applicable_preparation_kinds': []}
    from app import main
    from app.creation.execution_capabilities import execution_capability_facts
    monkeypatch.setattr(main, 'production_repo', case.repo)
    monkeypatch.setattr(main, 'device_runtime', None)
    capabilities = main._task_execution_capability_facts(task)
    assert capabilities.pop('task_execution') == expected
    assert capabilities == execution_capability_facts(budget=None, registrations={})
    assert database_snapshot(case.repo) == before


def preparation_host(case, task, dispatch):
    business = object.__new__(TaskBusiness)
    business.production = case.repo
    business.device_preparation = dispatch
    # This test fixes the already-authorized task at the business boundary;
    # the actual source bootstrap above uses the isolated roster and SQL owner.
    def check(*args, **kwargs):
        assert case.verify(case.actor) == 'ready'
        return case.actor, task, {}, {'input_id': 'input'}, None
    business.check = check
    host = TaskBusinessAdapter(business)
    def invoke(operation, arguments):
        return host(operation, arguments, call_id='call', tool_call_id='tool',
                    source_binding={'turn_id': 'turn', 'input_id': 'input'},
                    cancel_event=Event(), deadline_monotonic=float('inf'))
    return business, invoke


@pytest.mark.parametrize('kind', ['narration', 'montage'])
def test_source_inapplicable_preparation_is_not_submitted_through_host_and_cpu_remains_available(source_case, kind):
    case = source_case
    task, _ = prepared_source(case)
    calls = []
    business, invoke = preparation_host(case, task, lambda action, **values:
        calls.append((action, values)) or {'id': 'original-work', 'state': 'queued'})
    before = database_snapshot(case.repo)
    shape = {'task_id': task.id} if kind == 'montage' else {
        'voice_profile_id': 'voice', 'voice_version': 'v1', 'text': 'Hello.',
        'language': 'en', 'output_duration_seconds': 1, 'pronunciation_references': []}
    rejected = invoke('prepare_device_resources', {'payload': {
        'request_id': str(uuid4()), 'kind': kind, 'shape': shape}})
    assert rejected['ok'] is False
    assert rejected['failure']['status_code'] == 409
    assert rejected['failure']['error'] == 'device_preparation_not_applicable'
    assert rejected['failure']['submission_effect'] == 'not_submitted'
    assert rejected['failure']['task_id'] == task.id
    assert calls == [] and database_snapshot(case.repo) == before
    result = invoke('prepare_device_resources', {'payload': {
        'request_id': str(uuid4()), 'kind': 'cpu', 'shape': CPU_SHAPE}})
    assert result['ok'] is True and calls[0][1]['kind'] == 'cpu'
    assert calls[0][1]['actor'] is case.actor
    for operation in ('read_device_preparation', 'finalize_device_preparation'):
        assert invoke(operation, {'request_id': 'original-work'})['ok'] is True
    assert [action for action, _ in calls] == ['prepare', 'status', 'finalize']
    assert database_snapshot(case.repo) == before
    def revoked(*args, **kwargs):
        raise TaskBusinessRejected('original source revoked')
    business.check = revoked
    assert invoke('prepare_device_resources', {'payload': {
        'request_id': str(uuid4()), 'kind': 'cpu', 'shape': CPU_SHAPE}})['failure']['status_code'] == 403
    assert len(calls) == 3


@pytest.mark.parametrize('error', [DevicePreparationConflict('original state unresolved'), RuntimeError('response unavailable')])
def test_dispatched_preparation_failure_cannot_claim_not_submitted(source_case, error):
    case = source_case
    task, _ = prepared_source(case)
    calls = []
    def dispatch(*args, **kwargs):
        calls.append(kwargs)
        raise error
    _, invoke = preparation_host(case, task, dispatch)
    result = invoke('prepare_device_resources', {'payload': {
        'request_id': str(uuid4()), 'kind': 'cpu', 'shape': CPU_SHAPE}})
    assert result['ok'] is False and len(calls) == 1
    assert result['failure']['status_code'] == (409 if isinstance(error, DevicePreparationConflict) else 503)
    assert result['failure'].get('submission_effect') != 'not_submitted'


@pytest.mark.parametrize('existing_request', [False, True])
def test_montage_http_preflight_distinguishes_new_refusal_from_an_existing_request(source_case, tmp_path, existing_request):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.device_preparation_application import DevicePreparationApplication
    from app.device_preparation_routes import build_device_preparation_router
    from app.device_resource_profile import DeviceProfileIdentity, _digest
    from app.montage_resource_preparation import MontagePreparationShape, MontageResourcePreparation

    case = source_case
    task, _ = prepared_source(case)
    key = str(uuid4())
    profile_path = tmp_path / 'device' / 'device-resource-profile.json'

    def forbidden(*args, **kwargs):
        pytest.fail('rejected preparation must not bind or start a runtime')

    service = MontageResourcePreparation(repository=case.repo, montage_stage=None,
        task_authorizations=SimpleNamespace(verdict=lambda *args: 'ready', material_asset_ids=lambda *args: set()),
        profile_path=profile_path, device=DeviceProfileIdentity('test', 'darwin', 'arm64', 16 * 1024**3),
        settings=None, write_paths={'database': case.repo.database_path.parent, 'output': tmp_path / 'output',
            'temporary': tmp_path / 'temporary'}, verify_identity=case.verify)
    application = DevicePreparationApplication(service=service, database_path=case.repo.database_path,
        lifecycle_lock=RLock(), current_runtime=forbidden, replace_runtime=forbidden,
        stop_runtime=forbidden, bind_runtime=forbidden, shape_factory=MontagePreparationShape)
    if existing_request:
        plan_id = _digest({'workspace_id': case.actor.workspace_id, 'actor_identity': case.actor.identity_payload(),
            'request_id': 'montage:' + _digest(key)})[:32]
        with case.repo._connect() as conn:
            conn.execute("""INSERT INTO device_work_requests (id, workspace_id, member_id, owner_type, owner_id,
                input_digest, unit_key, source_refs_json, work_class, policy, first_ready_at_utc, state, resources_json,
                created_at, updated_at) VALUES (?, ?, ?, 'device_preparation', ?, 'original-input', 'montage-prepare:v1',
                '[]', 'background', 'asap', ?, 'waiting', '{}', ?, ?)""",
                (str(uuid4()), case.actor.workspace_id, case.actor.member_id, plan_id, *('2026-12-22T00:00:00Z',)*3))
    app = FastAPI()
    app.include_router(build_device_preparation_router(authorized_actor=lambda _: case.actor,
        application=lambda **kwargs: application, profile_status=forbidden, actor_scope=lambda _: 'scope'))
    before = database_snapshot(case.repo)
    response = TestClient(app).post('/api/device/resource-preparations',
        json={'request_id': key, 'kind': 'montage', 'shape': {'task_id': task.id}})
    assert response.status_code == 409
    detail = response.json()['detail']
    if existing_request:
        assert detail == '原设备准备已有队列记录，请核对原请求。'
    else:
        assert detail['submission_effect'] == 'not_submitted'
        assert detail['error'] == 'device_preparation_not_applicable' and detail['task_id'] == task.id
    assert database_snapshot(case.repo) == before
    assert not profile_path.exists() and not list(service.root.glob('plans/*.json'))


def test_business_host_preserves_the_definite_owner_refusal(source_case, monkeypatch):
    case = source_case
    task, _ = prepared_source(case)
    owner_refusal = MontagePreparationNotApplicable(task.id)
    # Exercise the lower owner's answer after the host's own preflight passed.
    monkeypatch.setattr(case.repo.plan_records, 'get_creation_plan', lambda *args: SimpleNamespace(source_media=None))

    def dispatch(action, **values):
        assert action == 'prepare' and values['kind'] == 'montage'
        raise owner_refusal

    _, invoke = preparation_host(case, task, dispatch)
    result = invoke('prepare_device_resources', {'payload': {'request_id': str(uuid4()),
        'kind': 'montage', 'shape': {'task_id': task.id}}})
    assert result == {'ok': False, 'failure': {'status_code': 409, **owner_refusal.detail}}


def test_clip_preview_preparation_cannot_switch_the_task_bound_by_the_assistant(source_case):
    case = source_case
    task, _ = prepared_source(case)
    calls = []
    _, invoke = preparation_host(case, task, lambda action, **values:
        calls.append((action, values)) or {'id': 'original-work', 'state': 'queued'})
    shape = {'task_id': 'another-task', 'candidate_id': 'candidate', 'version_id': 'v2', 'sequence': 2, 'clip_id': 'shot'}
    payload = {'request_id': str(uuid4()), 'kind': 'clip_preview', 'shape': shape}
    result = invoke('prepare_device_resources', {'payload': payload})
    assert result['ok'] is False and result['failure']['status_code'] == 409
    assert result['failure']['submission_effect'] == 'not_submitted' and not calls
    shape['task_id'] = task.id
    result = invoke('prepare_device_resources', {'payload': payload})
    assert result['ok'] is True and calls[0][1]['shape'] == shape
