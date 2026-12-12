from dataclasses import replace
import json
from pathlib import Path
import platform
import shutil
import sys
import time
from uuid import uuid4

import psutil
import pytest

from app.audio_timeline import audio_mix_output_bounds
from app.config import Settings
from app.cpu_preparation_video import PRESENTER_DELIVERY_CONTRACT, LEGACY_PRESENTER_DELIVERY_CONTRACT
from app.montage import y4m_picture_bytes
from app.creation_execution import CreationExecutionActor
from app.device_resource_preparation import DeviceResourcePreparation, CpuPreparationShape, FILE_AUDIO_MIX_PROBE
from app.device_resource_profile import DeviceProfileIdentity, DeviceProfileUnavailable
from app.device_runtime import build_device_runtime
from app.host_resource_probes import HostResourceProbe, HostProcessProbe, Y4M_SERIAL_PICTURE_FORMAT
from app.local_members import LocalMemberService
from app.member_permits import MemberDeviceAccess
from app.production import ProductionRepository


def preparation(tmp_path, *, device_platform=sys.platform):
    repository = ProductionRepository(tmp_path / 'db' / 'production.sqlite', tmp_path / 'library')
    members = LocalMemberService(repository.database_path)
    member, _ = members.join(members.create_invite_code(), 'CPU preparation fixture')
    actor = CreationExecutionActor('local', member.member_id)
    access = MemberDeviceAccess(members)
    owner = tmp_path / 'device'
    settings = Settings(device_resource_profile_path=str(owner / 'device-resource-profile.json'))
    device = DeviceProfileIdentity('fixture-device', device_platform, platform.machine(), psutil.virtual_memory().total)
    paths = {'database': repository.database_path.parent, 'output': tmp_path / 'output', 'temporary': tmp_path / 'temporary'}
    service = DeviceResourcePreparation(profile_path=settings.device_resource_profile_path, device=device,
        settings=settings, write_paths=paths, verify_identity=access.verify_identity)
    return repository, actor, access, service, paths


def metadata_preparation(tmp_path, monkeypatch):
    """Exercise the Mac policy with declared observations; no native work runs."""
    from types import SimpleNamespace
    import subprocess
    from app.device_runtime import DeviceRuntime
    import app.device_resource_preparation as preparation_module
    def forbidden(*args, **kwargs):
        raise AssertionError('preparation metadata must not run native work or a device driver')
    monkeypatch.setattr(subprocess, 'Popen', forbidden)
    monkeypatch.setattr(DeviceRuntime, 'start', forbidden)
    monkeypatch.setattr(preparation_module, 'sample_host_memory', lambda: SimpleNamespace(
        pressure='normal', available_bytes=4 * 1024**3))
    return preparation(tmp_path, device_platform='darwin')


@pytest.mark.skipif(sys.platform != 'darwin' or not shutil.which('ffmpeg') or not shutil.which('ffprobe'), reason='macOS CPU preparation backend unavailable')
@pytest.mark.parametrize('clip_count,overlay_count,presenter_clip_count,audio_input_count',
                         [(2, 0, 0, 2), (6, 2, 0, 2), (3, 0, 1, 2), (2, 0, 0, 36)])
def test_real_granted_cpu_preparation_publishes_bound_profile_and_can_finalize_without_rerun(
        tmp_path, clip_count, overlay_count, presenter_clip_count, audio_input_count):
    repository, actor, access, service, paths = preparation(tmp_path)
    treatment = ({'source_width_px': 128, 'source_height_px': 72,
        'visual_effects': {'exposure': .15}} if overlay_count or presenter_clip_count else {})
    shape = CpuPreparationShape(64, 64, 30 if presenter_clip_count else 24,
        1.0, clip_count, audio_input_count, 8000, 1, source_bytes=1024**2 if presenter_clip_count else None,
        overlay_count=overlay_count, presenter_clip_count=presenter_clip_count, **treatment)
    plan_id, budget = service.prepare(shape, actor, request_id=str(uuid4()))
    assert budget.max_disk_io_bytes_per_second is None
    assert not service.profile_path.exists()
    resources = HostResourceProbe(repository.database_path, disk_paths=paths, budget=budget)
    runtime = build_device_runtime(database_path=repository.database_path,
        device_lock_path=service.profile_path.parent / 'device-permit.lock', device_access=access,
        registrations={'device_preparation': service.registration()}, resources=resources,
        processes=HostProcessProbe(), host_observer=resources)
    request = runtime.scheduler.submit(service.intent(plan_id, actor), actor)
    try:
        with pytest.raises(DeviceProfileUnavailable, match='完成回执'):
            service.finalize(database_path=repository.database_path, request_id=request.id, actor=actor)
        runtime.start()
        deadline = time.monotonic() + service.policy.timeout_seconds + 5
        while time.monotonic() < deadline:
            with repository._connect() as connection:
                row = connection.execute('SELECT state,wait_reason FROM device_work_requests WHERE id=?', (request.id,)).fetchone()
            if row['state'] in {'done', 'failed'} or runtime.last_error is not None:
                break
            time.sleep(.1)
        assert row['state'] == 'done', (dict(row), runtime.last_error)
        result = service.finalize(database_path=repository.database_path, request_id=request.id, actor=actor)
        operation = 'presenter_cpu_render' if presenter_clip_count else 'cpu_render'
        render = getattr(result.budget, operation)
        assert result.revision == 1 and render.max_clip_count == clip_count
        assert render.max_overlay_count == overlay_count
        if presenter_clip_count:
            assert render.max_input_bytes == shape.source_bytes
            assert result.budget.cpu_render is None and result.budget.cpu_audio is None
        else:
            assert result.budget.presenter_cpu_render is None
            assert result.budget.cpu_audio.max_input_count == audio_input_count
            assert result.budget.cpu_audio.max_output_bytes >= 32000
        assert result.budget.narration is None and result.budget.presenter is None
        assert result.budget.max_disk_io_bytes_per_second is None
        assert result.evidence[operation]['status'] == 'recorded'
        assert result.evidence[operation]['verification_status'] == 'unknown'
        again = service.finalize(database_path=repository.database_path, request_id=request.id, actor=actor)
        assert again.digest == result.digest and again.revision == 1
        assert list(Path(paths['temporary']).iterdir()) == []
        with repository._connect() as connection:
            assert connection.execute('SELECT count(*) FROM device_work_requests').fetchone()[0] == 1
        # A modified receipt cannot be adopted just because a caller supplies facts.
        receipt_path = next((service.root / 'receipts').glob('*.json'))
        receipt = json.loads(receipt_path.read_bytes())
        delivery = receipt['delivery_probe']
        assert delivery['bytes'] > 0 and len(delivery['sha256']) == 64
        if presenter_clip_count:
            assert delivery['contract'] == PRESENTER_DELIVERY_CONTRACT
            assert delivery['serial_picture_format'] == render.serial_picture_format == Y4M_SERIAL_PICTURE_FORMAT
            assert [delivery['codec'], delivery['serial_codec'], delivery['audio_codec']] == ['h264', 'rawvideo', 'aac']
            assert delivery['frames'] == 30 and delivery['presenter_clip_count'] == presenter_clip_count
            assert delivery['inputs']['presenter']['width_px'] == 64
            assert delivery['inputs']['material']['width_px'] == 128
            assert delivery['inputs']['presenter']['frame_rate'] == 25
            assert delivery['inputs']['material']['frame_rate'] == 30
            assert delivery['picture_bytes'] + delivery['auxiliary_bytes'] == delivery['temporary_bytes']
            assert delivery['picture_bytes'] <= y4m_picture_bytes(64, 64, 30, clip_count)
            picture_limit = y4m_picture_bytes(64, 64, 30, clip_count)
            mix_limit = audio_mix_output_bounds(None, (), shape.duration_seconds,
                normalize_voice_sources=False)['mix_output_bytes']
            assert render.additional_disk_bytes >= picture_limit + mix_limit + clip_count * 64 * 64 * 4
            assert render.max_output_bytes == delivery['bytes'] * service.policy.measured_margin
        else:
            assert delivery['contract'] == 'montage-picture-audio-caption/v1'
            assert delivery['observed_resources']['threads_sample_complete']
            assert render.max_process_threads >= delivery['observed_resources']['peak_threads']
            mix = receipt['audio_mix_probe']
            assert mix['contract'] == FILE_AUDIO_MIX_PROBE and mix['input_count'] == audio_input_count
            assert mix['observed_resources']['threads_sample_complete']
            assert result.budget.cpu_audio.max_process_threads >= mix['observed_resources']['peak_threads']
        receipt_path.write_text('{}')
        original_profile = service.profile_path.read_bytes()
        with pytest.raises(DeviceProfileUnavailable, match='检查点不匹配'):
            service.finalize(database_path=repository.database_path, request_id=request.id, actor=actor)
        assert service.profile_path.read_bytes() == original_profile
    finally:
        assert runtime.stop(2)


def test_normal_device_lock_is_independent_of_workspace_database(tmp_path):
    from app.bootstrap import device_lock_path
    settings = Settings(device_resource_profile_path=str(tmp_path / 'device' / 'device-resource-profile.json'))
    assert device_lock_path(settings=settings, database_path=tmp_path / 'a.sqlite') == device_lock_path(settings=settings, database_path=tmp_path / 'b.sqlite')
    another = Settings(device_resource_profile_path=str(tmp_path / 'other-profile' / 'profile.json'))
    assert device_lock_path(settings=settings, database_path=tmp_path / 'a.sqlite') == device_lock_path(settings=another, database_path=tmp_path / 'b.sqlite')


def test_prepare_normal_pressure_uses_available_headroom_not_fraction_of_physical_memory(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import app.device_resource_preparation as preparation_module
    repository, actor, access, service, paths = metadata_preparation(tmp_path, monkeypatch)
    available, host_rss = 2 * 1024**3, 100 * 1024**2
    monkeypatch.setattr(preparation_module, 'sample_host_memory', lambda: SimpleNamespace(pressure='normal', available_bytes=available))
    monkeypatch.setattr(preparation_module.psutil, 'Process', lambda: SimpleNamespace(memory_info=lambda: SimpleNamespace(rss=host_rss)))
    plan_id, budget = service.prepare(CpuPreparationShape(64, 64, 24, 1, 2, 2, 8000, 1), actor, request_id=str(uuid4()))
    assert budget.min_available_memory_bytes == host_rss
    assert budget.cpu_render.additional_memory_bytes == (available - host_rss) // 2
    assert service._plan(plan_id)['host_observation']['scope'] == 'observation_at_prepare_not_future_capacity'
    assert not service.profile_path.exists()


def test_prepare_critical_pressure_does_not_start_work_or_publish_profile(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import app.device_resource_preparation as preparation_module
    repository, actor, access, service, paths = metadata_preparation(tmp_path, monkeypatch)
    monkeypatch.setattr(preparation_module, 'sample_host_memory', lambda: SimpleNamespace(pressure='critical', available_bytes=12 * 1024**3))
    with pytest.raises(DeviceProfileUnavailable, match='内存压力过高'):
        service.prepare(CpuPreparationShape(64, 64, 24, 1, 2, 2, 8000, 1), actor, request_id=str(uuid4()))
    assert not service.profile_path.exists()
    assert list((service.root / 'plans').glob('*.json')) == []
    with repository._connect() as connection:
        assert connection.execute('SELECT count(*) FROM device_work_requests').fetchone()[0] == 0


def test_incomplete_resource_sample_records_an_actionable_failure_without_publishing(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import app.device_resource_preparation as module
    from _media_preview_test_fixtures import ControlledResources, ControlledProcesses
    repository, actor, access, service, paths = metadata_preparation(tmp_path, monkeypatch)
    plan_id, _ = service.prepare(CpuPreparationShape(64, 64, 30, 42.827, 1, 1, 48000, 2),
        actor, request_id=str(uuid4()))
    runtime = build_device_runtime(database_path=repository.database_path,
        device_lock_path=tmp_path / 'permit.lock', device_access=access,
        registrations={'device_preparation': service.registration()},
        resources=ControlledResources(), processes=ControlledProcesses())
    monkeypatch.setattr(module, 'run_granted_command', lambda *args, **kwargs: SimpleNamespace(
        returncode=0, observed_resources=SimpleNamespace(rss_sample_complete=True,
            threads_sample_complete=False, peak_rss_bytes=1024**2, peak_threads=4)))
    request = runtime.scheduler.submit(service.intent(plan_id, actor), actor)
    try:
        assert runtime.run_once()
        result = service.status(database_path=repository.database_path, request_id=request.id, actor=actor)
        assert result['state'] == 'failed' and result['wait_reason'] == 'device_preparation_sampling_incomplete'
        assert '完整' in result['failure_reason'] and '相同规格' in result['repair_action']
        assert not service.profile_path.exists()
        with repository._connect() as connection:
            assert connection.execute('SELECT state FROM device_permit WHERE id=1').fetchone()[0] == 'free'
        with pytest.raises(DeviceProfileUnavailable, match='完成回执'):
            service.finalize(database_path=repository.database_path, request_id=request.id, actor=actor)
    finally:
        runtime.stop(0)


def test_held_legacy_lock_or_uncertain_receipt_prevents_lock_root_change(tmp_path):
    import fcntl
    from app.device_paths import require_legacy_locks_released
    path = tmp_path / 'old-device-permit.lock'
    with path.open('wb') as old:
        fcntl.flock(old, fcntl.LOCK_EX)
        with pytest.raises(RuntimeError, match='仍被持有'):
            require_legacy_locks_released([path])
        fcntl.flock(old, fcntl.LOCK_UN)
    ledger = Path(str(path) + '.state')
    ledger.write_text(json.dumps({'state': 'held'}))
    with pytest.raises(RuntimeError, match='尚未确认释放'):
        require_legacy_locks_released([path])
    ledger.write_text(json.dumps({'state': 'free'}))
    require_legacy_locks_released([path])


def _synthetic_publication(service, plan_id):
    """Writer failure fixture only; never accepted by public finalize without DB proof."""
    plan = service._plan(plan_id)
    receipt = {'observed_resources': [{'peak_rss_bytes': 1024**2, 'peak_threads': 2,
        'rss_sample_complete': True, 'threads_sample_complete': True}],
        'elapsed_seconds': 1.0, 'request_id': 'writer-fixture', 'generation': 1,
        'input_digest': plan['input_digest'], 'media': {'audio': {'bytes': 32114}, 'fixture': 'no-media-executed'}}
    if plan.get('audio_mix_probe') == FILE_AUDIO_MIX_PROBE:
        receipt['audio_mix_probe'] = {'contract': FILE_AUDIO_MIX_PROBE, 'input_count': plan['shape']['audio_input_count'],
                                     'observed_resources': receipt['observed_resources'][0]}
    return plan, receipt


def test_new_audio_profile_requires_a_complete_multi_file_probe(tmp_path, monkeypatch):
    _, actor, _, service, _ = metadata_preparation(tmp_path, monkeypatch)
    plan_id, _ = service.prepare(CpuPreparationShape(64, 64, 24, 2, 2, 36, 48000, 2),
                                 actor, request_id=str(uuid4()))
    plan, receipt = _synthetic_publication(service, plan_id)
    receipt['audio_mix_probe']['input_count'] = 1
    with pytest.raises(DeviceProfileUnavailable, match='多文件混音'):
        service._publish(plan, receipt, plan['backends'])
    assert not service.profile_path.exists()


@pytest.mark.parametrize('legacy', [False, True])
def test_presenter_preparation_requires_its_own_full_shape_receipt_and_keeps_normal_budgets(tmp_path, monkeypatch, legacy):
    _, actor, _, service, _ = metadata_preparation(tmp_path, monkeypatch)
    shape = CpuPreparationShape(64, 64, 30, 151, 8, 2, 8000, 1, source_bytes=1234567)
    normal_plan_id, _ = service.prepare(shape, actor, request_id='normal')
    normal_plan, normal_receipt = _synthetic_publication(service, normal_plan_id)
    assert 'presenter_clip_count' not in normal_plan['request_binding']['shape']
    normal = service._publish(normal_plan, normal_receipt, normal_plan['backends'])
    original = json.loads(service.profile_path.read_bytes())
    plan_id, bootstrap = service.prepare(replace(shape, presenter_clip_count=2), actor, request_id='person')
    plan, receipt = _synthetic_publication(service, plan_id)
    assert plan['probe_seconds'] == 151
    assert bootstrap.cpu_render is None and bootstrap.presenter_cpu_render.max_clip_count == 8
    assert service._resources(plan)['kind'] == 'creation_presenter_render'
    with pytest.raises(DeviceProfileUnavailable, match='样片缺少'):
        service._publish(plan, receipt, plan['backends'])
    assert json.loads(service.profile_path.read_bytes()) == original
    # A v1 receipt cannot publish a v2 plan. A persisted v1 plan can still
    # publish its own receipt using the original format and capacity rule.
    receipt['delivery_probe'] = {'contract': LEGACY_PRESENTER_DELIVERY_CONTRACT,
        'inputs': {'presenter': {'codec': 'h264', 'frame_rate': 25},
                   'material': {'codec': 'h264', 'frame_rate': 30}},
        'codec': 'h264', 'serial_codec': 'ffv1', 'audio_codec': 'aac', 'frames': 4530,
        'clip_count': 8, 'presenter_clip_count': 2, 'temporary_bytes': 100000, 'bytes': 50000}
    with pytest.raises(DeviceProfileUnavailable, match='样片缺少'):
        service._publish(plan, receipt, plan['backends'])
    if legacy:
        from app.device_resource_preparation import _atomic_json, _digest
        plan.pop('presenter_delivery_probe')
        plan['bootstrap_budget']['presenter_cpu_render'].pop('serial_picture_format')
        plan['input_digest'] = _digest({key: value for key, value in plan.items() if key != 'input_digest'})
        _atomic_json(service.root / 'plans' / f'{plan_id}.json', plan)
    else:
        picture_bytes = y4m_picture_bytes(64, 64, 4530, 8)
        receipt['delivery_probe'].update(contract=PRESENTER_DELIVERY_CONTRACT, serial_codec='rawvideo',
            serial_picture_format=Y4M_SERIAL_PICTURE_FORMAT, picture_bytes=picture_bytes,
            auxiliary_bytes=1000, temporary_bytes=picture_bytes + 1000)
    result = service._publish(plan, receipt, plan['backends'])
    updated = json.loads(service.profile_path.read_bytes())
    assert result.revision == normal.revision + 1 and result.budget.presenter_cpu_render.max_duration_seconds == 151
    assert result.budget.presenter_cpu_render.serial_picture_format == (None if legacy else Y4M_SERIAL_PICTURE_FORMAT)
    for key in ('cpu_render', 'cpu_audio', 'clip_preview'):
        for section in ('budget', 'backends', 'evidence'):
            assert updated[section].get(key) == original[section].get(key)
    assert 'clip_preview' not in original['backends'] and original['budget'].get('clip_preview') is None


def test_writer_rejects_stale_revision_and_failure_preserves_existing_profile(tmp_path, monkeypatch):
    import app.device_resource_preparation as module
    repository, actor, access, service, paths = metadata_preparation(tmp_path, monkeypatch)
    from test_device_resource_profile import profile_document
    original = profile_document()
    original['device'] = __import__('dataclasses').asdict(service.device)
    service.profile_path.parent.mkdir(parents=True, exist_ok=True)
    service.profile_path.write_text(json.dumps(original))
    plan_id, _ = service.prepare(CpuPreparationShape(64, 64, 24, 1, 2, 2, 8000, 1), actor, request_id=str(uuid4()))
    plan, receipt = _synthetic_publication(service, plan_id)
    changed = dict(original, revision=original['revision'] + 1)
    service.profile_path.write_text(json.dumps(changed))
    with pytest.raises(DeviceProfileUnavailable, match='不能覆盖更新版本'):
        service._publish(plan, receipt, plan['backends'])
    assert json.loads(service.profile_path.read_bytes()) == changed
    service.profile_path.write_text(json.dumps(original))
    before = service.profile_path.read_bytes()
    real_write = module._atomic_json
    def fail_candidate(path, document):
        if str(path).endswith('.candidate.json'):
            raise OSError('isolated-disk-write-failure')
        return real_write(path, document)
    monkeypatch.setattr(module, '_atomic_json', fail_candidate)
    with pytest.raises(OSError, match='isolated-disk-write-failure'):
        service._publish(plan, receipt, plan['backends'])
    assert service.profile_path.read_bytes() == before
    history = list((service.profile_path.parent / 'resource-profile-history').glob('*.json'))
    assert len(history) == 1 and json.loads(history[0].read_bytes()) == original


def test_twenty_inputs_are_prepared_as_unit_shape_not_rejected_by_cpu_core_count(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import app.device_resource_preparation as module
    repository, actor, access, service, paths = metadata_preparation(tmp_path, monkeypatch)
    monkeypatch.setattr(module, 'sample_host_memory', lambda: SimpleNamespace(pressure='normal', available_bytes=2 * 1024**3))
    monkeypatch.setattr(module.psutil, 'Process', lambda: SimpleNamespace(memory_info=lambda: SimpleNamespace(rss=100 * 1024**2)))
    monkeypatch.setattr(module.psutil, 'cpu_count', lambda: 4)
    plan_id, budget = service.prepare(CpuPreparationShape(64, 64, 24, 1, 20, 20, 8000, 1), actor, request_id=str(uuid4()))
    assert budget.cpu_render.max_clip_count == 20
    assert budget.cpu_render.max_process_threads >= 20
    assert service._plan(plan_id)['shape']['audio_input_count'] == 20
    assert not service.profile_path.exists()  # Preparing an envelope is not measuring it.


def test_published_audio_budget_covers_measured_container_and_known_source_bytes(tmp_path, monkeypatch):
    repository, actor, access, service, paths = metadata_preparation(tmp_path, monkeypatch)
    plan_id, _ = service.prepare(CpuPreparationShape(64, 64, 24, 1, 2, 2, 8000, 1, source_bytes=1000000), actor, request_id=str(uuid4()))
    plan, receipt = _synthetic_publication(service, plan_id)
    result = service._publish(plan, receipt, plan['backends'])
    assert result.budget.cpu_audio.max_output_bytes >= receipt['media']['audio']['bytes']
    assert result.budget.cpu_audio.max_input_bytes == 1000000
    assert result.budget.cpu_render.max_input_bytes == 1000000


@pytest.mark.parametrize('apply_master', [True, False])
@pytest.mark.parametrize('normalize', [True, False])
@pytest.mark.parametrize('duration', [9.167, 42.827])
def test_prepared_audio_envelope_admits_the_requested_mix_with_its_container_allowance(tmp_path, monkeypatch, apply_master, duration, normalize):
    from fractions import Fraction
    from app.audio_timeline import narration_audio_timeline
    from app.task_audio import audio_mix_resources
    repository, actor, access, service, paths = metadata_preparation(tmp_path, monkeypatch)
    plan_id, _ = service.prepare(CpuPreparationShape(64, 64, 30, duration, 1, 1, 48000, 2),
        actor, request_id=str(uuid4()))
    plan, receipt = _synthetic_publication(service, plan_id)
    # A short measured WAV has a smaller header than the declared mix envelope.
    receipt['media']['audio']['bytes'] = round(48000 * 2 * 4 * plan['probe_seconds']) + 114
    result = service._publish(plan, receipt, plan['backends'])
    picture = result.budget.cpu_render
    frame_capacity = min(picture.max_duration_seconds,
        picture.max_pixel_seconds / (picture.max_width_px * picture.max_height_px))
    assert int(Fraction(str(frame_capacity)) * 30) >= round(Fraction(str(duration)) * 30)
    sample_count = round(duration * 30) * 1600
    master = {'reference': 'artifacts/task/prepared-master.wav', 'path': '/prepared-master.wav', 'uses': 1, 'size_bytes': sample_count * 4,
        'duration_seconds': sample_count / 48000, 'sample_rate': 48000, 'channels': 2}
    resources = audio_mix_resources([master], [narration_audio_timeline('artifacts/task/prepared-master.wav', sample_count / 48000)], duration,
        normalize_voice_sources=normalize, budget=result.budget.cpu_audio,
        apply_master=apply_master, output_sample_count=sample_count)
    assert resources['max_output_bytes'] <= result.budget.cpu_audio.max_output_bytes
    assert resources['output_sample_count'] == round(duration * 30) * 1600
    assert result.budget.cpu_audio.additional_disk_bytes >= resources['temporary_output_bytes']


def test_cpu_preparation_preserves_existing_host_policy_and_unrelated_capacity(tmp_path, monkeypatch):
    from dataclasses import asdict
    from types import SimpleNamespace
    import app.device_resource_preparation as module
    from test_device_resource_profile import profile_document
    repository, actor, access, service, paths = metadata_preparation(tmp_path, monkeypatch)
    original = profile_document()
    original['device'] = asdict(service.device)
    original['budget'].update(sample_seconds=.2, max_swap_used_bytes=1234)
    service.profile_path.parent.mkdir(parents=True, exist_ok=True)
    service.profile_path.write_text(json.dumps(original))
    monkeypatch.setattr(module, 'sample_host_memory', lambda: SimpleNamespace(pressure='normal', available_bytes=4 * 1024**3))
    monkeypatch.setattr(module.psutil, 'Process', lambda: SimpleNamespace(memory_info=lambda: SimpleNamespace(rss=100 * 1024**2)))
    plan_id, bootstrap = service.prepare(CpuPreparationShape(64, 64, 24, 1, 2, 2, 8000, 1), actor, request_id='retain-host-policy')
    for name in ('max_cpu_percent', 'min_available_memory_bytes', 'min_free_disk_bytes',
                 'max_disk_io_bytes_per_second', 'max_swap_used_bytes', 'sample_seconds', 'max_unit_input_bytes'):
        assert getattr(bootstrap, name) == original['budget'][name]
    assert bootstrap.cpu_render.additional_memory_bytes == (4 * 1024**3 - original['budget']['min_available_memory_bytes']) // 2
    plan, receipt = _synthetic_publication(service, plan_id)
    service._publish(plan, receipt, plan['backends'])
    published = json.loads(service.profile_path.read_bytes())
    for name, value in original['budget'].items():
        if name != 'cpu_render':
            assert published['budget'][name] == value
    host_evidence = published['evidence']['host']
    record = json.loads((service.profile_path.parent / 'resource-profile-evidence' / (host_evidence['record_id'] + '.json')).read_bytes())
    assert record['input_range']['host_policy_source']['profile_digest'] == module._digest(original)
    assert record['input_range']['host_policy_source']['max_unit_input_bytes_scope'] == 'per_unit_input_capacity_not_cumulative_authorization'


def test_prepare_request_key_reuses_original_plan_without_remeasuring_and_rejects_changed_input(tmp_path, monkeypatch):
    import app.device_resource_preparation as module
    repository, actor, access, service, paths = metadata_preparation(tmp_path, monkeypatch)
    shape = CpuPreparationShape(64, 64, 24, 1, 2, 2, 8000, 1)
    plan_id, budget = service.prepare(shape, actor, request_id='stable-request')
    monkeypatch.setattr(module, 'sample_host_memory', lambda: pytest.fail('replayed preparation must not measure again'))
    replay_id, replay_budget = service.prepare(shape, actor, request_id='stable-request')
    assert replay_id == plan_id and replay_budget == budget
    with pytest.raises(ValueError, match='输入已变化'):
        service.prepare(replace(shape, width_px=128), actor, request_id='stable-request')
    assert len(list((service.root / 'plans').glob('*.json'))) == 1


def test_preparation_keeps_account_actor_identity_during_admission_recheck(tmp_path, monkeypatch):
    from types import SimpleNamespace
    repository, local_actor, access, service, paths = metadata_preparation(tmp_path, monkeypatch)
    actor = CreationExecutionActor.account(str(uuid4()), str(uuid4()), str(uuid4()))
    observed = []
    def verify(candidate):
        observed.append(candidate)
        return 'ready' if candidate == actor else 'unauthorized'
    service.verify_identity = verify
    plan_id, budget = service.prepare(CpuPreparationShape(64, 64, 24, 1, 2, 2, 8000, 1), actor, request_id='cloud-request')
    plan = service._plan(plan_id)
    assert plan['actor_identity'] == actor.identity_payload()
    work = service.verify_submission(service.intent(plan_id, actor), actor)
    request = SimpleNamespace(**vars(work))
    assert service.check_current(request, None) == 'ready'
    assert all(item == actor for item in observed)


def test_plan_write_failure_retries_same_identity_without_duplicate_plan(tmp_path, monkeypatch):
    import app.device_resource_preparation as module
    repository, actor, access, service, paths = metadata_preparation(tmp_path, monkeypatch)
    shape = CpuPreparationShape(64, 64, 24, 1, 2, 2, 8000, 1)
    original = module._atomic_json
    attempted = []
    def uncertain_write(path, payload):
        attempted.append(Path(path))
        original(path, payload)
        raise OSError('reply lost after durable write')
    monkeypatch.setattr(module, '_atomic_json', uncertain_write)
    with pytest.raises(OSError, match='reply lost'):
        service.prepare(shape, actor, request_id='uncertain-request')
    monkeypatch.setattr(module, 'sample_host_memory', lambda: pytest.fail('unknown write must be reconciled first'))
    plan_id, _ = service.prepare(shape, actor, request_id='uncertain-request')
    assert attempted == [service.root / 'plans' / f'{plan_id}.json']
    assert len(list((service.root / 'plans').glob('*.json'))) == 1


def test_status_is_read_only_after_service_recreation_and_rejects_other_owner_or_member(tmp_path, monkeypatch):
    repository, actor, access, service, paths = metadata_preparation(tmp_path, monkeypatch)
    plan_id, budget = service.prepare(CpuPreparationShape(64, 64, 24, 1, 2, 2, 8000, 1), actor, request_id='status-request')
    resources = HostResourceProbe(repository.database_path, disk_paths=paths, budget=budget)
    runtime = build_device_runtime(database_path=repository.database_path,
        device_lock_path=service.profile_path.parent / 'device-permit.lock', device_access=access,
        registrations={'device_preparation': service.registration()}, resources=resources, processes=HostProcessProbe())
    request = runtime.scheduler.submit(service.intent(plan_id, actor), actor)
    assert runtime.stop(0)
    recreated = DeviceResourcePreparation(profile_path=service.profile_path, device=service.device,
        settings=service.settings, write_paths=paths, verify_identity=access.verify_identity)
    result = recreated.status(database_path=repository.database_path, request_id=request.id, actor=actor)
    assert result == {'id': request.id, 'plan_id': plan_id, 'state': 'waiting', 'wait_reason': None,
                      'mp4_cut_measurement': 'not_requested'}
    with repository._connect() as connection:
        connection.execute("UPDATE device_work_requests SET state='failed',wait_reason='device_preparation_failed' WHERE id=?",
                           (request.id,))
    failed = recreated.status(database_path=repository.database_path, request_id=request.id, actor=actor)
    assert failed['failure_code'] == 'device_preparation_failed'
    assert '未启用新的资源档' in failed['failure_reason']
    assert '新的 request_id' in failed['repair_action']
    with pytest.raises(PermissionError):
        recreated.status(database_path=repository.database_path, request_id=request.id,
            actor=CreationExecutionActor('local', 'other-member'))
    with pytest.raises(KeyError):
        recreated.status(database_path=repository.database_path, request_id='missing-request', actor=actor)
    with repository._connect() as connection:
        assert connection.execute('SELECT count(*) FROM device_work_requests').fetchone()[0] == 1
        connection.execute("UPDATE device_work_requests SET owner_type='creation_job' WHERE id=?", (request.id,))
    with pytest.raises(PermissionError):
        recreated.status(database_path=repository.database_path, request_id=request.id, actor=actor)


def test_request_kind_uses_original_unit_and_rejects_other_identity_without_writes(tmp_path):
    import sqlite3
    from app.device_resource_preparation import request_kind
    path = tmp_path / 'requests.sqlite'
    with sqlite3.connect(path) as connection:
        connection.execute('CREATE TABLE device_work_requests '
            '(id TEXT PRIMARY KEY, owner_type TEXT, workspace_id TEXT, member_id TEXT, unit_key TEXT)')
        connection.executemany('INSERT INTO device_work_requests VALUES (?,?,?,?,?)', [
            ('cpu', 'device_preparation', 'workspace', 'member', 'cpu-prepare:v1'),
            ('voice', 'device_preparation', 'workspace', 'member', 'narration-prepare:v1'),
            ('storyboard', 'device_preparation', 'workspace', 'member', 'montage-prepare:v1'),
            ('unknown', 'device_preparation', 'workspace', 'member', 'unknown:v1'),
            ('other-owner', 'creation_job', 'workspace', 'member', 'cpu-prepare:v1')])
    before = path.read_bytes()
    actor = CreationExecutionActor('workspace', 'member')
    assert request_kind(database_path=path, request_id='cpu', actor=actor) == 'cpu'
    assert request_kind(database_path=path, request_id='voice', actor=actor) == 'narration'
    assert request_kind(database_path=path, request_id='storyboard', actor=actor) == 'montage'
    with pytest.raises(ValueError, match='Unknown'):
        request_kind(database_path=path, request_id='unknown', actor=actor)
    with pytest.raises(KeyError):
        request_kind(database_path=path, request_id='missing', actor=actor)
    for identity, request_id in ((actor, 'other-owner'),
            (CreationExecutionActor('other-workspace', 'member'), 'cpu'),
            (CreationExecutionActor('workspace', 'other-member'), 'voice')):
        with pytest.raises(PermissionError):
            request_kind(database_path=path, request_id=request_id, actor=identity)
    assert path.read_bytes() == before
    absent = tmp_path / 'absent.sqlite'
    with pytest.raises(sqlite3.OperationalError):
        request_kind(database_path=absent, request_id='cpu', actor=actor)
    assert not absent.exists()


def test_repeated_source_reads_report_the_total_bytes_without_claiming_an_input_count_failure(tmp_path, monkeypatch):
    from app.audio_timeline import AudioTimeline
    from app.task_audio import audio_mix_resources
    _, actor, _, service, _ = metadata_preparation(tmp_path, monkeypatch)
    plan_id, _ = service.prepare(CpuPreparationShape(64, 64, 30, 1, 1, 2, 48000, 2,
        source_bytes=1000000), actor, request_id=str(uuid4()))
    plan, receipt = _synthetic_publication(service, plan_id)
    budget = service._publish(plan, receipt, plan['backends']).budget.cpu_audio
    source = {'reference': 'master', 'uses': 2, 'size_bytes': 1000000,
        'duration_seconds': 1, 'sample_rate': 48000, 'channels': 2}
    with pytest.raises(ValueError, match='输入累计字节需要 2000000，已准备 1000000') as rejected:
        audio_mix_resources([source], [AudioTimeline()], 1, normalize_voice_sources=False, budget=budget)
    assert '输入路数' not in str(rejected.value)
    actual = audio_mix_resources([source], [AudioTimeline()], 1, normalize_voice_sources=False,
        budget=replace(budget, max_input_bytes=2000000))
    assert actual['input_count'] == 2 and actual['input_bytes'] == 2000000


@pytest.mark.parametrize('field', ['beauty_strength', 'skin_exposure'])
def test_cpu_video_probe_does_not_claim_unmeasured_portrait_processing(field):
    with pytest.raises(ValueError, match='人像局部处理'):
        CpuPreparationShape(64, 64, 30, 1, 1, 1, 48000, 2, visual_effects={field: .1})
