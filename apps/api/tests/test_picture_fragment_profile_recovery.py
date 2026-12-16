from contextlib import closing, contextmanager
from dataclasses import asdict, replace
import json
from types import SimpleNamespace

import pytest

from app.creation.picture_fragment_assembly import PictureFragmentAssembly
from app.creation_execution import CreationExecutionActor, CreationJobOwnerVerifier
from app.device_scheduler import SchedulePolicy, SubmissionIntent
from app.host_resource_probes import HostBudget, HostResourceProbe
from app.montage import MontageClip
from test_device_scheduler import Owners, Resources, _complete, _scheduler
from test_host_resource_probes import _render_budget, render_metadata_host  # noqa: F401


@pytest.mark.usefixtures('render_metadata_host')
@pytest.mark.parametrize('profile_change', [
    'larger', 'output', 'temporary', 'deadline', 'threads', 'proven_threads_up', 'proven_threads_down',
])
def test_queued_picture_uses_sealed_limits_under_current_profile(tmp_path, monkeypatch, profile_change):
    from app import creation_execution
    from app.creation import picture_fragment_assembly

    actor = CreationExecutionActor('local', 'member-a')
    job = SimpleNamespace(id='job', kind='creation_task_execution', status='queued',
                          workspace_id='local', input_digest='input')
    unit = {
        'id': 'leaf', 'artifact_id': 'picture-leaf', 'recipe': {'digest': 'recipe'},
        'window': {'id': 'window', 'clip_json': 'null', 'source_identity_json': 'null',
                   'aspect_ratio': '16:9', 'first_frame_in_clip': 0, 'last_frame_in_clip': 6,
                   'timeline_start_frame': 0, 'timeline_end_frame': 6, 'filter_recipe': 'fixture'},
        'decode_seconds': .2, 'input_bytes': 100, 'overlay_count': 0, 'layers': [],
        'subtitle_bytes': 32, 'subtitle_sha256': 'subtitle',
    }
    manifest = {'units': [unit], 'picture_recipe': 'picture', 'digest': 'manifest'}
    original_budget = replace(_render_budget(), max_width_px=1920, max_height_px=1080,
                              max_pixel_seconds=1920*1080,
                              max_threads=2 if profile_change == 'proven_threads_down' else 1)
    has_thread_proof = profile_change in {'proven_threads_up', 'proven_threads_down'}
    if has_thread_proof:
        unit['window']['clip_json'] = json.dumps(asdict(MontageClip(
            'clip', None, 'source', None, 'workspace://source.mp4', 0, .2, 0, .2, 1, [], False)))
        unit['source'] = {'file_identity': 'original'}
        unit['reuse_basis'] = {'recipe': unit['recipe'], 'threads': original_budget.max_threads,
                               'backend_identity': 'original-backend'}

        def local_basis(_window, _layers, recipe, _asset, *, threads, backend_identity):
            return {'recipe': recipe, 'threads': threads, 'backend_identity': backend_identity}

        monkeypatch.setattr(picture_fragment_assembly, 'picture_basis', local_basis)

    def absent(*args, **kwargs):
        raise KeyError('no published fragment')

    picture = PictureFragmentAssembly(None, None, tmp_path, metadata=None, picture_renderer=None,
        render_budget=original_budget, packet_copy_assembly=SimpleNamespace(
            _parent=absent, budget=SimpleNamespace(backend_identity='original-backend')))
    snapshot = SimpleNamespace(task=object(), plan=object(), script_header=None, input_digest='unchanged')
    owner = SimpleNamespace(picture_fragments=picture, repository=None, source_verifier=None,
        _snapshot_facts=lambda *_: (job, snapshot, actor.identity_payload()),
        _check_facts=lambda *a, **kw: 'ready', _resumable_montage_request=lambda *_: False,
        authorization_verdict=lambda *a, **kw: 'ready',
        render_facts=lambda conn, _task, _plan, *, request, actor:
            picture._next_from_manifest(job, manifest, request=request, connection=conn))
    owner.check_current = lambda request, conn: CreationJobOwnerVerifier.check_current(owner, request, conn)
    monkeypatch.setattr(creation_execution, '_unsettled_media_unit', lambda *_: None)
    monkeypatch.setattr(creation_execution, '_verify_edit_origin', lambda *a, **kw: None)
    key, sealed = picture._next_from_manifest(job, manifest, connection=None)

    class QueueOwner(Owners):
        def verify_submission(self, intent, member):
            return replace(super().verify_submission(intent, member), resources=sealed)

        def check_current(self, request, conn):
            return owner.check_current(request, conn)

        def check_local(self, *_):
            return 'ready'

    admissions = []

    class DeviceResources(Resources):
        def admit(self, request):
            decision = probe.admit(request)
            admissions.append(decision)
            return decision

    scheduler = _scheduler(tmp_path, owners=QueueOwner(), resources=DeviceResources())

    @contextmanager
    def execution_read():
        with closing(scheduler._connect()) as conn:
            conn.execute('BEGIN')
            yield conn

    owner.repository = SimpleNamespace(execution_inputs=SimpleNamespace(creation_execution_read=execution_read),
                                       get_asset=lambda *a, **kw: object())
    old = scheduler.submit(SubmissionIntent('local', 'creation_job', job.id, job.input_digest,
                                            key, SchedulePolicy()), actor.member_id)
    with execution_read() as conn:
        assert owner.check_current(old, conn) == 'ready'

    changes = {
        'larger': {'max_output_bytes': 2_000_000, 'additional_disk_bytes': 128*1024**2, 'max_timeout_seconds': 10},
        'output': {'max_output_bytes': original_budget.max_output_bytes - 1},
        'temporary': {'additional_disk_bytes': original_budget.additional_disk_bytes - 1},
        'deadline': {'max_timeout_seconds': original_budget.max_timeout_seconds - 1},
        'threads': {'max_threads': original_budget.max_threads + 1},
        'proven_threads_up': {'max_threads': original_budget.max_threads + 1},
        'proven_threads_down': {'max_threads': original_budget.max_threads - 1},
    }
    picture.budget = replace(original_budget, **changes[profile_change])
    probe = HostResourceProbe(scheduler.database_path, disk_paths=(tmp_path,), budget=HostBudget(
        100, 0, None, 0, None, 1024, cpu_render=picture.budget))

    try:
        result = scheduler.pick_and_grant()
        observed = scheduler._get(old.id)
        assert observed.resources == sealed
        if profile_change in {'larger', 'proven_threads_up'}:
            assert result is not None and result.request_id == old.id
            assert admissions[0].verdict is True
            assert picture._next_from_manifest(job, manifest, request=observed, connection=None) == (key, sealed)
            with execution_read() as conn:
                for changed in ({'picture_video_output_bytes': sealed['picture_video_output_bytes'] + 1},
                                {'picture_generated_bytes_limit': sealed['picture_generated_bytes_limit'] + 1},
                                {'picture_fragment_recipe': {'digest': 'other-recipe'}},
                                {'threads': sealed['threads'] + 1}):
                    assert owner.check_current(replace(observed, resources={**sealed, **changed}), conn) == 'stale'
                with monkeypatch.context() as revoked:
                    revoked.setattr(owner, 'authorization_verdict', lambda *a, **kw: 'unauthorized')
                    assert owner.check_current(observed, conn) == 'unauthorized'

            class BeforeOutput(Exception):
                pass

            def stop_at_output(*_):
                raise BeforeOutput

            monkeypatch.setattr(picture, 'repository', owner.repository)
            monkeypatch.setattr(picture, 'manifest', lambda *a, **kw: manifest)
            monkeypatch.setattr(picture, '_layout', stop_at_output)
            context = SimpleNamespace(scheduler=scheduler, grant=result, threads=sealed['threads'])
            if has_thread_proof:
                assert picture._next_from_manifest(job, manifest, connection=None)[1]['threads'] == sealed['threads']
                reused = {**unit, 'reuse': {'artifact_id': 'old-leaf'}}
                with execution_read() as conn:
                    facts = []
                    picture._reused(job, reused, lambda *args: facts.append(args), connection=conn)
                    assert facts == [(reused['reuse'], unit['reuse_basis'], unit['source'])]
                with monkeypatch.context() as changed_backend:
                    changed_backend.setattr(picture.packet.budget, 'backend_identity', 'changed-backend')
                    with pytest.raises(ValueError, match='原执行后端'):
                        picture.execute(job, actor=actor, context=context, publication_guard=None)
            with pytest.raises(BeforeOutput):
                picture.execute(job, actor=actor, context=context, publication_guard=None)
            _complete(scheduler, result)
        elif profile_change == 'threads':
            assert result is None and observed.wait_reason == 'input_stale'
            assert admissions == []
        else:
            assert result is None and observed.last_grant_generation is None
            assert admissions[0].verdict is False
            assert admissions[0].reason == 'declared_resources_exceed_budget'
    finally:
        scheduler.close()
