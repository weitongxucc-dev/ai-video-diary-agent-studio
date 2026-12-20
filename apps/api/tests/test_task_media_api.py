import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.schemas import TaskMediaJobResponse
from test_task_media_grants import case


def _result_read_guards(monkeypatch):
    import subprocess
    from app.device_runtime import DeviceRuntime
    import _media_preview_test_fixtures as helpers
    import test_creation_execution as creation_helpers
    def forbidden(*args, **kwargs):
        pytest.fail('result-read evidence forbids runtime execution, media, Popen, model and driver')
    monkeypatch.setattr(subprocess, 'Popen', forbidden)
    monkeypatch.setattr(DeviceRuntime, 'start', forbidden)
    monkeypatch.setattr(DeviceRuntime, 'run_once', forbidden)
    for owner in (helpers, creation_helpers):
        for name in ('write_synthetic_video', 'register_synthetic_video_asset', 'register_synthetic_profiles', 'synthetic_wav_bytes'):
            monkeypatch.setattr(owner, name, forbidden)
    for name in ('run_task_turn', 'run_plan_turn', 'start_assistant_continuation_driver', '_start_device_runtime'):
        monkeypatch.setattr(main, name, forbidden)
    monkeypatch.setattr(main.montage_renderer, 'render', forbidden)


def _declared_result(repo, job, result):
    # Input facts for read projection only, never proof of a worker run.
    from app.creation.contracts import TaskEvent
    repo.job_records.claim_job_run(job.workspace_id, job.id)
    repo.execution_records.append_task_event(TaskEvent(f'event_{job.id}_result', job.workspace_id, job.task_id, job.id,
        'task_media_result', {'result': result}))
    repo.job_records.finish_job_run(job.workspace_id, job.id, status='succeeded')


def _declared_resource_refusal(repo, media, runtime, job):
    from types import SimpleNamespace
    from app.models import utc_now
    with repo._connect() as conn:
        conn.execute("UPDATE device_work_requests SET state='blocked',wait_reason='resource_busy' WHERE owner_id=?", (job.id,))
        row = conn.execute('SELECT * FROM device_work_requests WHERE owner_id=?', (job.id,)).fetchone()
        request = runtime.scheduler._request(row)
        media.record_admission(conn, request, SimpleNamespace(verdict=False, declared=request.resources,
            checks={'swap_used_bytes': {'actual': 20, 'maximum': 10, 'passed': False}},
            observed_interval_seconds=0.1), utc_now())


def test_media_submit_profile_blocker_exposes_existing_preparation_path(tmp_path, monkeypatch):
    repo, actor, _state, _factory, _build, _media = case(tmp_path)
    from fastapi import HTTPException

    monkeypatch.setattr(main, 'production_repo', repo)
    monkeypatch.setattr(main, '_require_permit_actor', lambda *args: actor)
    monkeypatch.setattr(main, 'current_workspace_id', lambda request: 'local')

    def unavailable_runtime():
        raise HTTPException(503, '设备资源档尚未准备；请准备或更新该设备档')

    monkeypatch.setattr(main, '_creation_runtime', unavailable_runtime)
    response = TestClient(main.app).post('/api/creation-tasks/task/media-jobs', json={})

    assert response.status_code == 503
    detail = response.json()['detail']
    assert detail['code'] == 'device_profile_unprepared'
    assert detail['status_endpoint'] == '/api/device/resource-preparations'
    assert detail['prepare_endpoint'] == '/api/device/resource-preparations'
    assert 'DEVICE_RESOURCE_PROFILE_PATH' in detail['repair_action']


def test_202_fixed_result_route_replay_success_and_cancel(tmp_path, monkeypatch):
    repo, actor, state, factory, build, media = case(tmp_path)
    runtime = build(media)
    monkeypatch.setattr(main, 'production_repo', repo)
    monkeypatch.setattr(main, '_creation_runtime', lambda: runtime)
    monkeypatch.setattr(main, '_media_result_read_components',
        lambda: (runtime.registrations['creation_job'].owner.task_media, runtime.scheduler))
    monkeypatch.setattr(main, '_require_permit_actor', lambda *args: actor)
    monkeypatch.setattr(main, 'current_workspace_id', lambda request: 'local')
    from app.montage import CreationTaskMontagePlan, creation_task_montage_plan_to_payload
    from app.audio_timeline import AudioTimeline
    plan = CreationTaskMontagePlan(id='wire-plan',workspace_id='local',task_id='task',script_id='script',
        script_title='wire fixture',status='ready',cues=[],clips=[],duration_seconds=3,low_confidence_clip_count=0,
        audio_timeline=AudioTimeline(tracks=[]))
    monkeypatch.setattr(repo,'get_creation_task_montage_plan',lambda *args:creation_task_montage_plan_to_payload(plan))
    client = TestClient(main.app)
    payload = {'base_version_id': None, 'start_seconds': 0, 'end_seconds': 1, 'solo_track_ids': []}
    first = client.post('/api/creation-tasks/task/audio/listen', json=payload)
    assert first.status_code == 202, first.text
    receipt = TaskMediaJobResponse.model_validate(first.json())
    assert receipt.result is None and receipt.device_request_id
    assert receipt.operation == 'audio_listen' and receipt.target_refs == []
    assert receipt.input_digest and receipt.created_at
    assert receipt.result_url == f'/api/creation-tasks/task/media-jobs/{receipt.job_id}'
    replay = client.post('/api/creation-tasks/task/audio/listen', json=payload)
    assert replay.json()['job_id'] == receipt.job_id
    assert state['calls'] == 0
    assert runtime.run_once()
    done = client.get(receipt.result_url)
    assert done.status_code == 200 and done.json()['status'] == 'succeeded'
    assert done.json()['result']['audio_url'] == '/saved-output'
    second = client.post('/api/creation-tasks/task/audio/listen', json={**payload, 'end_seconds': 2}).json()
    cancelled = client.post(second['result_url']+'/cancel')
    assert cancelled.status_code == 200 and cancelled.json()['status'] == 'cancelled'
    assert cancelled.json()['result'] is None
    assert not runtime.run_once()
    runtime.stop(0)


def test_waveform_admission_rejection_does_not_leave_a_pending_job(tmp_path, monkeypatch):
    from dataclasses import replace
    from types import SimpleNamespace

    from app.creation.audio_ingress_use_case import AudioIngressUseCase
    from app.creation.task_authorization import TaskAuthorizationUseCase

    repo, actor, state, _, build, media = case(tmp_path)
    authorization = TaskAuthorizationUseCase(repo, lambda _: 'ready')
    media.task_authorizations = authorization
    task = repo.task_records.get_creation_task('local', 'task')
    monkeypatch.setattr(authorization, '_can_refresh_material_scope', lambda _: False)
    original = authorization.ensure(task, actor)
    source = 'narration://artifact/selected'
    authorization_row = replace(original, revision=original.revision + 1,
        resource_scope={**original.resource_scope, 'references': [source]})
    repo.task_authorization_records.save_task_authorization(authorization_row, expected_revision=original.revision)

    runtime = build(media)
    monkeypatch.setattr(main, 'production_repo', repo)
    monkeypatch.setattr(main, '_creation_runtime', lambda: runtime)
    monkeypatch.setattr(main, '_require_permit_actor', lambda *args: actor)
    monkeypatch.setattr(main, 'current_workspace_id', lambda request: 'local')
    monkeypatch.setattr(main, '_audio_ingress_use_case', lambda: ingress)
    ingress = AudioIngressUseCase(repo, SimpleNamespace(repository=repo), tmp_path)
    monkeypatch.setattr(ingress, 'check_public_input', lambda *args: None)
    fixture_facts = media.facts

    def facts(*args):
        current, resources = fixture_facts(*args)
        return {**current, 'files': [[state.get('source', source), 20, 1, 1]],
                'montage': {'clips': [{'asset_id': 'unrelated-picture'}]}}, resources

    def changed_after_first_read(*args):
        result = facts(*args)
        state['revision'] = 2
        return result

    client = TestClient(main.app)
    path = '/api/creation-tasks/task/audio/waveform/clip'
    try:
        monkeypatch.setattr(media, 'facts', changed_after_first_read)
        response = client.get(path)
        assert response.status_code == 403, response.text

        monkeypatch.setattr(media, 'facts', facts)
        state['source'] = 'narration://artifact/outside-scope'
        refused = client.get(path)
        assert refused.status_code == 403, refused.text
        with repo.connection_factory() as conn:
            assert conn.execute('SELECT count(*) FROM job_runs').fetchone()[0] == 0
            assert conn.execute("SELECT count(*) FROM task_events WHERE event_type='task_media_submitted'").fetchone()[0] == 0
            assert conn.execute('SELECT count(*) FROM device_work_requests').fetchone()[0] == 0

        del state['source']
        state['revision'] = 1
        accepted = client.get(path)
        assert accepted.status_code == 202, accepted.text
        replay = client.get(path)
        assert replay.status_code == 202, replay.text
        assert replay.json()['job_id'] == accepted.json()['job_id']
        assert replay.json()['device_request_id'] == accepted.json()['device_request_id']
        assert accepted.json()['device_request_id']
        with repo.connection_factory() as conn:
            assert conn.execute('SELECT count(*) FROM job_runs').fetchone()[0] == 1
            assert conn.execute('SELECT count(*) FROM device_work_requests').fetchone()[0] == 1
    finally:
        runtime.stop(0)


def test_result_read_cannot_cross_member_task_or_changed_input(tmp_path, monkeypatch):
    from dataclasses import replace
    _result_read_guards(monkeypatch)
    repo, actor, state, factory, build, media = case(tmp_path)
    runtime = build(media)
    job = media.submit(runtime, actor, 'task', 'audio_listen', {}, 'audio_listen')
    _declared_result(repo, job, {"audio_url": "/declared-output"})
    monkeypatch.setattr(main, 'production_repo', repo)
    monkeypatch.setattr(main, '_creation_runtime', lambda: runtime)
    monkeypatch.setattr(main, '_media_result_read_components',
        lambda: (runtime.registrations['creation_job'].owner.task_media, runtime.scheduler))
    monkeypatch.setattr(main, '_require_permit_actor', lambda *args: actor)
    monkeypatch.setattr(main, 'current_workspace_id', lambda request: 'local')
    client = TestClient(main.app)
    url = f'/api/creation-tasks/task/media-jobs/{job.id}'
    assert client.get(url.replace('/task/', '/other/')).status_code == 404
    state['revision'] = 2
    stale = client.get(url).json()
    assert stale['status'] == 'stale' and stale['result'] is None and stale['published_version'] is None
    monkeypatch.setattr(main, '_require_permit_actor', lambda *args: replace(actor, member_id='other'))
    assert client.get(url).status_code == 404
    runtime.stop(0)


@pytest.mark.parametrize("legacy_pointer", [False, True])
def test_stale_bound_cut_reads_only_its_verified_published_identity(tmp_path, monkeypatch, legacy_pointer):
    from contextlib import closing

    from app.artifact_store import ArtifactStore
    from app.creation.contracts import ArtifactRecord, JobRun, TaskEvent, TimelineVersion
    from app.device_scheduler import DeviceRequestReadAccess
    from app.local_members import LocalMemberService
    from app.media_execution import EditPlan, FFMPEG_OPERATION, MediaOperation
    from app.media_execution.bound_cut import BOUND_CUT_FACT, BOUND_CUT_KIND
    from app.models import utc_now
    from app.production import MaterialAsset
    from app.task_audio import media_digest
    from test_production_foundation import edit_adoption_no_execution

    forbid_execution = edit_adoption_no_execution(monkeypatch)
    repo, actor, _, _, _, media = case(tmp_path)
    members = LocalMemberService(repo.database_path)
    _, token = members.whoami(None)
    uploader, other_token = members.join(members.create_invite_code(), "样片上传者")
    ws, task_id = actor.workspace_id, "task"
    source = tmp_path / "private-source.mp4"
    asset = repo._save_asset(MaterialAsset("cut-source", ws, source.name, str(source), 1024, utc_now(),
                                          owner_user_id=uploader.member_id, visibility="shared"))
    base = repo.timeline_records.create_timeline_version(TimelineVersion("cut-base", ws, task_id, None, 1, {}, None))
    plan = EditPlan(ws, task_id, base.id, "1c741ba8-6deb-49ee-9ae6-9ef3f3411613",
                    (MediaOperation("cut", (str(source),), "media-output.mp4",
                                    {"asset_id": asset.id, "start": .25, "duration": 1.}),),
                    member_id=actor.member_id)
    identity = {"request_id": plan.request_id, "base_version_id": base.id}
    prep_id = "a" * 32
    binding = {"preparation": {"request_id": prep_id}, "source": {"asset_id": asset.id}}
    facts = {**identity, "plan_digest": media_digest(plan.as_dict()), BOUND_CUT_FACT: binding}
    media.facts = lambda *_args: (facts, {"kind": BOUND_CUT_KIND})
    outer, start = media.prepare_submission(actor, task_id, FFMPEG_OPERATION,
        {"edit_plan": plan.as_dict(), "preparation_request_id": prep_id}, "media_output")
    repo.job_records.create_job_run(outer)
    outer_start = f"event_{outer.id}_start"
    repo.execution_records.append_task_event(TaskEvent(outer_start, ws, task_id, outer.id,
                                                       "task_media_submitted", start))

    inner_id = "media_saved_cut"
    child_id = f"timeline_media_{inner_id}"
    output_ref = f"media/{inner_id}/1-media-output.mp4"
    repo.job_records.create_job_run(JobRun(inner_id, ws, task_id, "media_execution", "inner-cut", "sealed"))
    repo.job_records.claim_job_run(ws, inner_id)
    inner_plan = {**plan.as_dict(), "metadata": {BOUND_CUT_FACT: binding}}
    inner_start = f"event_{inner_id}_media_start"
    repo.execution_records.append_task_event(TaskEvent(inner_start, ws, task_id, inner_id,
        "media_execution_submitted", {"request_id": plan.request_id, "plan": inner_plan}))
    artifact = ArtifactRecord("cut-artifact", ws, task_id, "media_output", output_ref,
                              "a" * 64, 1024, inner_id, [f"timeline:{base.id}"])
    repo.execution_records.create_artifact_record(artifact)
    child = repo.timeline_records.create_timeline_version(TimelineVersion(child_id, ws, task_id, base.id, 2,
        {"media_execution": {"job_id": inner_id, "request_id": plan.request_id, "outputs": [output_ref]}},
        inner_id if legacy_pointer else None))
    completed = f"event_{inner_id}_media_result"
    repo.execution_records.append_task_event(TaskEvent(completed, ws, task_id, inner_id, "media_execution_completed",
        {"request_id": plan.request_id, "timeline_version_id": child.id, "outputs": [output_ref]}))
    repo.job_records.finish_job_run(ws, inner_id, status="succeeded", output_refs=[output_ref])
    published = {**identity, "timeline_version_id": child.id}
    result = {**published, "status": "succeeded", "job_id": inner_id, "media_job_id": inner_id,
              "output_refs": [output_ref], "log_path": str(tmp_path / "private-log.txt")}
    _declared_result(repo, outer, result)
    repo.execution_records.append_task_event(TaskEvent(f"event_{outer.id}_verified", ws, task_id, outer.id,
        "task_media_verified", {"outputs": {"media_execution": result}}))
    later = repo.timeline_records.create_timeline_version(TimelineVersion("later-head", ws, task_id, child.id, 3, {}, None))

    store = ArtifactStore(tmp_path / "artifacts")
    monkeypatch.setattr(store, "resolve_file", forbid_execution)
    monkeypatch.setattr(media, "facts", forbid_execution)
    monkeypatch.setattr(main, "production_repo", repo)
    monkeypatch.setattr(main, "artifact_store", store)
    monkeypatch.setattr(main, "local_members_service", members)
    reader = DeviceRequestReadAccess(repo.database_path, owners=None)
    monkeypatch.setattr(main, "_media_result_read_components", lambda: (media, reader))
    url = f"/api/creation-tasks/{task_id}/media-jobs/{outer.id}"
    with closing(TestClient(main.app, headers={"X-Local-Member-Token": token})) as client:
        def read(expected):
            response = client.get(url)
            assert response.status_code == 200, response.text
            saved = response.json()
            assert (saved["status"], saved["result"], saved["published_version"]) == ("stale", None, expected)
            assert output_ref not in response.text and str(tmp_path) not in response.text

        read(published)
        by_request = f"/api/creation-tasks/{task_id}/media-jobs?request_id={plan.request_id}"
        recovered = client.get(by_request)
        assert recovered.status_code == 200, recovered.text
        assert recovered.json() == {"request_id": plan.request_id, "next_cursor": None,
            "items": [client.get(url).json()], "submitted_input": {
                "base_version_id": base.id, "asset_id": asset.id, "start_seconds": .25,
                "duration_seconds": 1., "preparation_request_id": prep_id}}
        assert str(source) not in recovered.text and str(tmp_path) not in recovered.text
        missing = client.get(by_request.replace(plan.request_id, "00000000-0000-4000-8000-000000000000"))
        assert missing.status_code == 404
        assert client.get(by_request, headers={"X-Local-Member-Token": other_token}).json() == missing.json()
        assert client.get(by_request.replace('/task/', '/other/')).status_code == 404
        assert client.get(f"{url}/outputs/1").status_code == 409
        assert client.get(url.replace("/task/", "/other/")).status_code == 404
        assert client.get(url, headers={"X-Local-Member-Token": other_token}).status_code == 404
        assert client.get(f"{url}-missing").status_code == 404
        if not legacy_pointer:
            mismatches = [
                ("UPDATE task_events SET payload_json=json_set(payload_json,'$.input_digest',?) WHERE id=?",
                 outer_start, "wrong-digest", outer.input_digest),
                ("UPDATE task_events SET payload_json=json_set(payload_json,'$.result.timeline_version_id',?) WHERE id=?",
                 f"event_{outer.id}_result", "forged-cut", child.id),
                ("UPDATE task_events SET payload_json=json_set(payload_json,'$.plan.base_version_id',?) WHERE id=?",
                 inner_start, later.id, base.id),
                ("UPDATE task_events SET payload_json=json_set(payload_json,'$.timeline_version_id',?) WHERE id=?",
                 completed, later.id, child.id),
                ("UPDATE artifact_records SET task_id=? WHERE id=?", artifact.id, "other", task_id),
                ("UPDATE job_runs SET status=? WHERE id=?", outer.id, "interrupted", "succeeded"),
            ]
            for statement, key, invalid, original in mismatches:
                with repo.connection_factory() as conn:
                    conn.execute(statement, (invalid, key))
                read(None)
                with repo.connection_factory() as conn:
                    conn.execute(statement, (original, key))
            read(published)
            repo.set_asset_visibility(ws, asset.id, "private")
            assert client.get(url).status_code == 404
            assert client.get(by_request).status_code == 404
            assert client.get(f"{url}/outputs/1").status_code == 404
        assert repo.task_records.get_creation_task(ws, task_id).current_timeline_version_id == later.id
        assert repo.timeline_records.get_timeline_version(ws, child.id) == child
        assert len(repo.job_records.list_job_runs(ws, task_id)) == 2


def _resource_api_case(tmp_path, monkeypatch):
    _result_read_guards(monkeypatch)
    from test_host_resource_probes import _render_resources
    repo, actor, state, factory, build, media = case(tmp_path)
    resources = {**_render_resources(), 'private_payload':'PRIVATE_INPUT', 'secret':'PRIVATE_KEY'}
    media.facts = lambda *args: ({'base_version_id':None, 'revision':state['revision']}, resources)
    runtime = build(media)  # Constructs real scheduler/owners only; start/run_once are forbidden.
    values = (repo, actor, state, factory, build, media, runtime, {})
    monkeypatch.setattr(main, 'production_repo', repo)
    monkeypatch.setattr(main, '_creation_runtime', lambda:runtime)
    monkeypatch.setattr(main, 'device_runtime', runtime)
    monkeypatch.setattr(main, '_require_permit_actor', lambda *args:actor)
    monkeypatch.setattr(main, 'current_workspace_id', lambda request:'local')
    return values, TestClient(main.app)


def test_resource_wait_get_list_missing_cancel_stale_and_actor_scope(tmp_path, monkeypatch):
    from dataclasses import replace
    (repo, actor, state, _, _, media, runtime, _), client = _resource_api_case(tmp_path, monkeypatch)
    try:
        job = media.submit(runtime, actor, 'task', 'visual_edit_preview', {}, 'edit_preview')
        url = f'/api/creation-tasks/task/media-jobs/{job.id}'
        assert client.get(url).json()['resource_wait'] is None
        _declared_resource_refusal(repo, media, runtime, job)
        pending = TaskMediaJobResponse.model_validate(client.get(url).json())
        assert pending.status == 'queued' and pending.waiting_reason == 'resource_busy'
        assert pending.resource_wait.context == 'pending_request'
        assert pending.resource_wait.job_id == job.id and pending.resource_wait.input_digest == job.input_digest
        assert pending.resource_wait.last_grant_generation is None
        request_view = runtime.scheduler.view_for(pending.device_request_id, actor)
        assert request_view['resource_wait']['context'] == 'pending_request'
        assert request_view['resource_wait']['device_request_id'] == pending.device_request_id
        assert request_view['resource_wait']['checks'] == pending.resource_wait.model_dump(mode='json')['checks']
        page = client.get('/api/creation-tasks/task/media-jobs').json()
        assert page['items'][0]['resource_wait']['observation_id'] == pending.resource_wait.observation_id
        assert 'PRIVATE' not in client.get(url).text and str(tmp_path) not in client.get(url).text
        with monkeypatch.context() as summary:
            summary.setattr(runtime.scheduler.owners, 'can_view_detail', lambda *args:False)
            summary.setattr(runtime.scheduler.owners, 'can_view_device_summary', lambda *args:True)
            assert runtime.scheduler.task_media_result_request('local', job.id, job.input_digest, actor) == (None, {})
            summary_view = runtime.scheduler.view_for(pending.device_request_id, actor)
            assert 'resource_wait' not in summary_view
            summary_receipt = client.get(url).json()
            assert summary_receipt['device_request_id'] is None and summary_receipt['resource_wait'] is None
            assert pending.device_request_id not in str(summary_receipt)
        state['revision'] += 1
        second = media.submit(runtime, actor, 'task', 'visual_edit_preview', {}, 'edit_preview')
        assert second.id != job.id
        assert client.get(f'/api/creation-tasks/task/media-jobs/{second.id}').json()['resource_wait'] is None
        # A queued retry is rejected before any scheduler retry/wake or durable write.
        with monkeypatch.context() as rejected_retry:
            def forbidden_retry(*args, **kwargs):
                pytest.fail('queued retry must reject before scheduler retry or wake')
            rejected_retry.setattr(runtime.scheduler, 'retry_existing', forbidden_retry)
            rejected_retry.setattr(runtime, 'wake', forbidden_retry)
            with repo._connect() as conn:
                before_retry = list(conn.iterdump())
            retry = client.post(f'/api/creation-tasks/task/media-jobs/{second.id}/retry')
            assert retry.status_code == 409
            assert retry.json()['detail'] == '只有失败或已取消的媒体作业可以显式重试'
            with repo._connect() as conn:
                assert list(conn.iterdump()) == before_retry
        stale = client.get(url).json()
        assert stale['status'] == 'stale' and stale['resource_wait']['context'] == 'history'
        calls = []
        original_runtime = main._creation_runtime
        original_cancel = runtime.scheduler.cancel
        original_notify = runtime.registrations['creation_job'].executor.request_cancel

        def ensure_runtime():
            calls.append(('ensure', None))
            return original_runtime()

        def cancel_request(request_id, who):
            calls.append(('scheduler', request_id))
            return original_cancel(request_id, who)

        def notify_request(request_id):
            calls.append(('executor', request_id))
            return original_notify(request_id)

        with monkeypatch.context() as active_cancel:
            active_cancel.setattr(main, '_creation_runtime', ensure_runtime)
            active_cancel.setattr(runtime.scheduler, 'cancel', cancel_request)
            active_cancel.setattr(runtime.registrations['creation_job'].executor, 'request_cancel', notify_request)
            cancelled = client.post(url+'/cancel').json()
        assert calls == [('ensure', None), ('scheduler', pending.device_request_id),
                         ('executor', pending.device_request_id)]
        assert cancelled['status'] == 'cancelled' and cancelled['failure_reason'] == 'user_cancelled'
        assert cancelled['resource_wait']['context'] == 'history'
        assert cancelled['resource_wait']['checked_at'] == pending.resource_wait.checked_at.isoformat().replace('+00:00','Z')
        history_view = runtime.scheduler.view_for(pending.device_request_id, actor)
        assert history_view['resource_wait']['context'] == 'history'
        assert history_view['resource_wait']['observation_id'] == pending.resource_wait.observation_id
        stored = repo.job_records.get_job_run('local', job.id)
        assert stored.status == 'cancelled' and stored.failure_reason == 'user_cancelled'
        with repo._connect() as conn:
            requests = [dict(row) for row in conn.execute(
                "SELECT id,state,wait_reason FROM device_work_requests WHERE workspace_id=? AND owner_id=?",
                ('local', job.id)).fetchall()]
            before_repeat = list(conn.iterdump())
        assert requests and all(row['state'] == 'cancelled' and row['wait_reason'] == 'user_cancelled'
                                for row in requests)
        before_repeat_tree = {str(path.relative_to(tmp_path)): path.read_bytes() if path.is_file() else None
                              for path in tmp_path.rglob('*')}
        with monkeypatch.context() as terminal_cancel:
            def forbidden_runtime():
                pytest.fail('terminal cancel without active requests must not ensure a runtime')
            terminal_cancel.setattr(main, '_creation_runtime', forbidden_runtime)
            repeated = client.post(url+'/cancel')
        assert {str(path.relative_to(tmp_path)): path.read_bytes() if path.is_file() else None
                for path in tmp_path.rglob('*')} == before_repeat_tree
        assert repeated.status_code == 200 and repeated.json() == cancelled
        with repo._connect() as conn:
            assert list(conn.iterdump()) == before_repeat
        assert repo.job_records.get_job_run('local', job.id).status == 'cancelled'
        # Declared terminal Job with its original waiting request: it must retain the old ensure path.
        repo.job_records.finish_job_run('local', second.id, status='cancelled', failure_reason='declared-terminal',
            impact='Historical metadata; the original request still exists', repair_action='Read the original request')
        active_rows = repo.job_records.list_creation_job_request_states('local', second.id)
        assert any(row['state'] == 'waiting' for row in active_rows)
        with repo._connect() as conn:
            before_active_terminal = list(conn.iterdump())
        before_active_tree = {str(path.relative_to(tmp_path)): path.read_bytes() if path.is_file() else None
                              for path in tmp_path.rglob('*')}
        unavailable = main.HTTPException(status_code=503, detail='controlled original runtime unavailable')
        attempts = []

        def unavailable_runtime():
            attempts.append(unavailable)
            raise unavailable

        with monkeypatch.context() as pending_terminal:
            pending_terminal.setattr(main, '_creation_runtime', unavailable_runtime)
            blocked = client.post(f'/api/creation-tasks/task/media-jobs/{second.id}/cancel')
        assert blocked.status_code == 503 and blocked.json()['detail'] == unavailable.detail
        assert attempts == [unavailable]
        with repo._connect() as conn:
            assert list(conn.iterdump()) == before_active_terminal
        assert {str(path.relative_to(tmp_path)): path.read_bytes() if path.is_file() else None
                for path in tmp_path.rglob('*')} == before_active_tree
        assert repo.job_records.get_job_run('local', second.id).status == 'cancelled'
        monkeypatch.setattr(main, '_require_permit_actor', lambda *args:replace(actor,member_id='other'))
        assert client.get(url).status_code == 404
    finally:
        runtime.stop(0)


def test_terminal_conversation_uses_same_resource_history_without_changing_cancel_status(tmp_path, monkeypatch):
    import json
    from dataclasses import asdict
    from types import SimpleNamespace
    from app.conversation_repository import ConversationRepository
    (repo, actor, _, _, _, media, runtime, _), client = _resource_api_case(tmp_path, monkeypatch)
    conversations = ConversationRepository(repo.database_path)
    monkeypatch.setattr(main, 'conversation_repo', conversations)
    monkeypatch.setattr(main, '_verify_creation_identity', lambda *args:'ready')
    monkeypatch.setattr(main, '_goal_service', lambda:SimpleNamespace(observe_business_result=lambda *args:False))
    # Fixture ownership belongs to the same synthetic member; no user/app database.
    task = repo.task_records.get_creation_task('local','task')
    task.owner_user_id = actor.member_id
    with repo._connect() as conn:
        conn.execute("UPDATE creation_tasks SET payload=? WHERE workspace_id='local' AND id='task'",
                     (json.dumps(asdict(task),default=str),))
    conversation = conversations.create('local',actor.member_id,'task','task')
    draft = conversations.save_draft(conversation['id'], 'local', actor.member_id,
        'fixture original instruction', conversation['draft_version'])
    turn, _ = conversations.create_turn_idempotent(conversation['id'],'local',actor.member_id,
        'fixture original instruction','fixture-request',draft['draft_version'],
        {'kind':'task','task_id':'task','target_snapshot':{'timeline_version_id':None,'timeline_sequence':0}})
    source = {'workspace_id':'local','task_id':'task','member_id':actor.member_id,
        'actor_identity':actor.identity_payload(), 'assistant_turn_id':turn['id'],
        'conversation_id':conversation['id'],'expected_timeline_version_id':None,'expected_timeline_sequence':0}
    try:
        job = media.submit(runtime, actor, 'task', 'visual_edit_preview', {'_typed_source':source}, 'edit_preview')
        _declared_resource_refusal(repo, media, runtime, job)
        before = client.get(f'/api/creation-tasks/task/media-jobs/{job.id}').json()['resource_wait']
        conversations.finish_turn(turn['id'],'completed',result={'kind':'task_turn','response':{}})
        client.post(f'/api/creation-tasks/task/media-jobs/{job.id}/cancel')
        candidate = next(item for item in repo.execution_records.assistant_business_candidates() if item['id']==job.id)
        assert main._assistant_business_projector()(candidate)
        saved = conversations.get_turn(turn['id'])
        assert saved['status'] == 'completed' and saved['result']['continuation']['status'] == 'cancelled'
        projected = saved['result']['response']['media_job']
        assert projected['status'] == 'cancelled' and projected['failure_reason'] == 'user_cancelled'
        assert projected['resource_wait']['context'] == 'history'
        assert projected['resource_wait']['observation_id'] == before['observation_id']
        assert projected['resource_wait']['checked_at'] == before['checked_at']
    finally:
        runtime.stop(0)


def test_real_upload_uses_measured_source_specs_and_fixed_receipt(tmp_path, monkeypatch):
    import io
    import wave
    import shutil
    from dataclasses import asdict, replace
    from app.artifact_store import ArtifactStore
    from app.host_resource_probes import HostProcessProbe
    from test_cpu_audio_budget import audio_budget
    if not shutil.which('ffprobe'):
        pytest.skip('FFprobe required for synthetic audio verification')
    repo, actor, state, factory, build, media = case(tmp_path)
    monkeypatch.setattr(main, 'production_repo', repo)
    monkeypatch.setattr(main, 'artifact_store', ArtifactStore(tmp_path/'output'))
    monkeypatch.setattr(main, 'settings', replace(main.settings,temporary_root_path=str(tmp_path/'temporary'),video_output_path=str(tmp_path/'output')))
    monkeypatch.setattr(main, '_require_permit_actor', lambda *args: actor)
    monkeypatch.setattr(main, 'current_workspace_id', lambda request: 'local')
    for field, value in asdict(audio_budget()).items():
        monkeypatch.setenv('DEVICE_CPU_AUDIO_'+field.upper(), str(value))
    from test_member_permits import _HOST_ENV
    for name, value in _HOST_ENV.items():
        monkeypatch.setenv(name, value)
    media.facts = main._task_media_facts
    media.audio_ingress = main._audio_ingress_use_case()
    media.audio_edit = main._audio_edit_use_case()
    runtime = build(media)
    runtime.scheduler.processes = HostProcessProbe()
    monkeypatch.setattr(main, '_creation_runtime', lambda: runtime)
    monkeypatch.setattr(main, '_media_result_read_components',
        lambda: (runtime.registrations['creation_job'].owner.task_media, runtime.scheduler))
    buffer = io.BytesIO()
    with wave.open(buffer,'wb') as source:
        source.setnchannels(1)
        source.setsampwidth(2)
        source.setframerate(24000)
        source.writeframes(b'\0\0'*2400)
    client = TestClient(main.app)
    response = client.post('/api/creation-tasks/task/audio/import', files={'audio':('synthetic.wav',buffer.getvalue(),'audio/wav')})
    assert response.status_code == 202, response.text
    receipt = response.json()
    duplicate = client.post('/api/creation-tasks/task/audio/import', files={'audio':('synthetic.wav',buffer.getvalue(),'audio/wav')})
    assert duplicate.status_code == 202 and duplicate.json()['job_id'] == receipt['job_id']
    assert len(repo.job_records.list_job_runs('local','task')) == 1
    assert not list((tmp_path/'temporary').rglob('*.part'))
    rejected = client.post('/api/creation-tasks/task/audio/import', files={'audio':('empty.wav',b'','audio/wav')})
    assert rejected.status_code == 422 and not list((tmp_path/'temporary').rglob('*.part'))
    before_files = set((tmp_path/'temporary').rglob('*.wav'))
    original_submit = media.submit
    def reject_submit(*args, **kwargs):
        raise PermissionError('synthetic submit rejection')
    monkeypatch.setattr(media,'submit',reject_submit)
    rejected = client.post('/api/creation-tasks/task/audio/import', files={'audio':('rejected.wav',buffer.getvalue()+b'x','audio/wav')})
    assert rejected.status_code == 403
    assert set((tmp_path/'temporary').rglob('*.wav')) == before_files
    monkeypatch.setattr(media,'submit',original_submit)
    _, event = media.read('local', receipt['job_id'])
    assert event['resources']['input_policy'] == 'probe_then_bounded_decode'
    assert event['resources']['inputs'][0]['sample_rate'] is None
    assert event['resources']['inputs'][0]['channels'] is None
    assert runtime.run_once()
    result = client.get(receipt['result_url']).json()
    assert result['status'] == 'succeeded', result
    assert result['result']['duration_ms'] == 100
    transform = repo.lineage_records.list_transform_runs('local','task')[0]
    assert transform.parameters['sample_rate'] == 24000 and transform.parameters['channels'] == 1
    assert client.get('/api/creation-tasks/task/media-jobs').json()['items'][0]['job_id'] == receipt['job_id']
    # The imported source survives later timeline edits; drafts stay synchronous and do no DSP.
    import json
    from app.audio_timeline import narration_audio_timeline
    from app.montage import CreationTaskMontagePlan, creation_task_montage_plan_to_payload
    from app.creation.contracts import TimelineVersion
    graph = narration_audio_timeline(result['result']['source_ref'], .1)
    plan = CreationTaskMontagePlan(id='montage',workspace_id='local',task_id='task',script_id='script',
        script_title='fixture',status='ready',cues=[],clips=[],duration_seconds=.1,low_confidence_clip_count=0,
        audio_timeline=graph)
    with repo._connect() as conn:
        task = repo.task_records.get_creation_task('local','task')
        task.montage_plan_id='montage'
        conn.execute("UPDATE creation_tasks SET payload=? WHERE workspace_id='local' AND id='task'",(json.dumps(asdict(task),default=str),))
        conn.execute("INSERT INTO creation_task_montage_plans (id,workspace_id,task_id,payload,updated_at) VALUES (?,?,?,?,?)",
            ('montage','local','task',json.dumps(creation_task_montage_plan_to_payload(plan)),task.updated_at.isoformat()))
    repo.timeline_records.create_timeline_version(TimelineVersion('timeline','local','task',None,1,
        {'montage':creation_task_montage_plan_to_payload(plan)},None))
    before = len(repo.job_records.list_job_runs('local','task'))
    draft = client.post('/api/creation-tasks/task/audio/preview?draft=true', json={
        'base_version_id':'timeline','action':'update','target_id':graph.tracks[0].clips[0].id,'values':{'gain_db':-3}})
    assert draft.status_code == 200, draft.text
    assert draft.json()['proposal']['operation']['operation_type'] == 'EditAudioTimeline'
    assert len(repo.job_records.list_job_runs('local','task')) == before
    listen = client.post('/api/creation-tasks/task/audio/listen',json={
        'base_version_id':'timeline','start_seconds':0,'end_seconds':.1,'solo_track_ids':[]})
    assert listen.status_code == 202, listen.text
    assert runtime.run_once()
    listened = client.get(listen.json()['result_url']).json()
    assert listened['status'] == 'succeeded', listened
    played = client.get(listened['result']['audio_url'])
    assert played.status_code == 200 and played.content[:4] == b'RIFF'
    with wave.open(io.BytesIO(played.content)) as output:
        assert output.getframerate() == 48000 and output.getnchannels() == 2
    from fastapi import HTTPException
    from uuid import uuid4
    turn={'status':'running','calls':0}
    selected=f"audio:{graph.tracks[0].clips[0].id}"
    def bind(request, task, payload):
        if payload.assistant_turn_id is not None:
            turn['calls']+=1
            if turn['status'] != 'running':
                raise HTTPException(status_code=409,detail='completed public turn')
            return payload.model_copy(update={'raw_command':'当前配音音量降低3分贝'})
        return payload
    monkeypatch.setattr(main,'_bind_assistant_edit_instruction',bind)
    queued=client.post('/api/creation-tasks/task/edits/preview',json={'assistant_turn_id':str(uuid4()),
        'raw_command':'model text','context_stage':'montage','selected_object_refs':[selected]})
    assert queued.status_code == 202, queued.text
    turn['status']='completed'
    assert runtime.run_once()
    assert client.get(queued.json()['result_url']).json()['status']=='succeeded'
    assert queued.json()['target_refs']==[selected]
    assert turn['calls']==2  # Public submission validation only; no running-turn replay.
    _, frozen=media.read('local',queued.json()['job_id'])
    assert frozen['arguments']['payload']['raw_command']=='当前配音音量降低3分贝'
    # A fresh public call using a completed turn remains rejected.
    assert client.post('/api/creation-tasks/task/edits/preview',json=frozen['arguments']['payload']).status_code==409
    # A changed committed output cannot be called success or regenerated by replay/retry.
    listened_job=repo.job_records.get_job_run('local',listen.json()['job_id'])
    damaged=main.artifact_store.resolve_file(listened_job.output_refs[0])
    with damaged.open('ab') as output:
        output.write(b'changed')
    invalid=client.get(listen.json()['result_url']).json()
    assert invalid['status']=='failed' and invalid['failure_reason']=='result_invalid' and invalid['result'] is None
    replay=client.post('/api/creation-tasks/task/audio/listen',json={
        'base_version_id':'timeline','start_seconds':0,'end_seconds':.1,'solo_track_ids':[]})
    assert replay.json()['job_id']==listened_job.id and replay.json()['result'] is None
    assert client.post(listen.json()['result_url']+'/retry').status_code==202
    assert runtime.run_once()
    assert repo.job_records.get_job_run('local',listened_job.id).status=='failed'
    assert main.artifact_store.resolve_file(listened_job.output_refs[0]).stat().st_size==damaged.stat().st_size
    runtime.stop(0)


def test_list_is_bounded_member_filtered_and_restores_same_jobs(tmp_path, monkeypatch):
    from dataclasses import replace
    _result_read_guards(monkeypatch)
    repo, actor, state, factory, build, media = case(tmp_path)
    runtime = build(media)
    own = [media.submit(runtime, actor, 'task','audio_listen', {'position':i},'audio_listen') for i in range(3)]
    other = replace(actor, member_id='other')
    media.verify_identity = lambda actor: 'ready'
    media.submit(runtime, other, 'task','audio_listen', {'position':99},'audio_listen')
    monkeypatch.setattr(main,'production_repo',repo)
    monkeypatch.setattr(main,'_creation_runtime',lambda:runtime)
    monkeypatch.setattr(main, '_media_result_read_components',
        lambda: (runtime.registrations['creation_job'].owner.task_media, runtime.scheduler))
    monkeypatch.setattr(main,'_require_permit_actor',lambda *args:actor)
    monkeypatch.setattr(main,'current_workspace_id',lambda request:'local')
    client=TestClient(main.app)
    first=client.get('/api/creation-tasks/task/media-jobs?limit=2').json()
    assert len(first['items']) == 2 and first['next_cursor']
    second=client.get('/api/creation-tasks/task/media-jobs',params={'cursor':first['next_cursor'],'limit':2}).json()
    assert len(second['items']) == 1 and second['next_cursor'] is None
    assert {item['job_id'] for item in first['items']+second['items']} == {job.id for job in own}
    assert client.get('/api/creation-tasks/task/media-jobs?limit=41').status_code == 422
    runtime.stop(0)


def test_owner_media_pages_reject_foreign_cursor_without_execution(tmp_path):
    from dataclasses import replace
    from app.creation.contracts import JobRun,TaskEvent
    from app.creation_execution import CreationExecutionActor
    from app.task_audio import TaskMediaJobs,TASK_MEDIA_KIND
    from test_metadata_edit_use_case import metadata_state
    s=metadata_state(tmp_path)
    actor=CreationExecutionActor('ws',s.member.member_id)
    media=TaskMediaJobs(s.repo,facts=lambda *args:None,verify_identity=lambda actor:'ready')
    def add(job_id,who,task_id=s.task.id):
        s.repo.job_records.create_job_run(JobRun(job_id,'ws',task_id,TASK_MEDIA_KIND,job_id,'fixture'))
        s.repo.execution_records.append_task_event(TaskEvent('event_'+job_id+'_start','ws',task_id,job_id,'task_media_started',who.identity_payload()))
    for n in range(3):
        add('own-'+str(n),actor)
    other=replace(actor,member_id='other')
    add('foreign',other)
    foreign_plan=replace(s.repo.plan_records.get_creation_plan('ws',s.task.plan_id),id='other-plan')
    foreign_task=replace(s.task,id='other-task',plan_id=foreign_plan.id)
    s.repo.plan_confirmation.confirm_creation_plan(foreign_plan,foreign_task,verified_owner_user_id=s.member.member_id)
    add('foreign-task',actor,foreign_task.id)
    first,cursor=media.list('ws',s.task.id,actor,limit=2)
    second,end=media.list('ws',s.task.id,actor,cursor=cursor,limit=2)
    assert {job.id for job in first+second}=={'own-0','own-1','own-2'}
    assert end is None
    for bad in ['foreign','foreign-task','missing']:
        with pytest.raises(KeyError):
            media.list('ws',s.task.id,actor,cursor=bad,limit=2)
    with pytest.raises(ValueError):
        media.list('ws',s.task.id,actor,limit=41)
