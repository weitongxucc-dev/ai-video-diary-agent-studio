from dataclasses import asdict, replace
import json
from types import SimpleNamespace
from uuid import uuid4

from PIL import Image
import pytest

from app import media_script, media_script_jobs, media_script_preparation as preparation
from app.config import Settings
from app.creation_execution import CreationExecutionActor
from app.device_resource_configuration import backend_identity
from app.device_resource_preparation import request_kind
from app.device_resource_profile import DeviceProfileUnavailable, load_device_resource_profile
from app.device_runtime import build_device_runtime
from app.granted_subprocess import GrantedCommandResult, ObservedCommandResources
from app.host_resource_probes import HostBudget, HostProcessProbe, HostResourceDecision, HostResourceProbe
from app.schemas import DevicePreparationRequest
from test_device_resource_preparation import preparation as device_fixture


def descriptor(root, monkeypatch):
    root.mkdir()
    paths = {key: root / key for key in ('python', 'python_library', 'stdlib', 'pillow')}
    for name in ('python', 'python_library'):
        paths[name].write_bytes(name.encode())
    for name in ('stdlib', 'pillow'):
        paths[name].mkdir()
        (paths[name] / '__init__.py').write_text('# isolated test identity\n')
    monkeypatch.setattr(media_script, 'sys', SimpleNamespace(platform='darwin'))
    monkeypatch.setattr(media_script_jobs, 'sys', SimpleNamespace(platform='darwin'))
    toolchain = media_script.ScriptToolchain.from_paths(**paths, version='fixture')
    (root / 'media-script-runtime.json').write_text(json.dumps(asdict(toolchain), default=str))
    return toolchain


def test_image_preparation_requires_builtin_sample_and_verified_backend(tmp_path, monkeypatch):
    toolchain = descriptor(tmp_path / 'runtime', monkeypatch)
    settings = Settings(model_root_path=str(tmp_path / 'runtime'))
    stable = backend_identity('media_script', None, settings=settings)
    assert stable is not None
    monkeypatch.setenv('YAOHE_BUILD_IDENTITY', 'a' * 64)
    assert backend_identity('media_script', None, settings=settings) not in {None, stable}

    valid = {'request_id': str(uuid4()), 'kind': 'media_script', 'shape': {'scope': preparation.SCOPE}}
    assert DevicePreparationRequest.model_validate(valid).shape.scope == preparation.SCOPE
    for shape in ({'scope': 'network'}, {**valid['shape'], 'script_source': 'untrusted'}):
        with pytest.raises(ValueError):
            DevicePreparationRequest.model_validate({**valid, 'shape': shape})
    (toolchain.pillow / '__init__.py').write_text('# changed\n')
    assert backend_identity('media_script', None, settings=settings) is None


@pytest.mark.parametrize('complete_sample', [True, False])
def test_scoped_script_preparation_preserves_original_job_envelope(tmp_path, monkeypatch, complete_sample):
    toolchain = descriptor(tmp_path / 'runtime', monkeypatch)
    repo, actor, access, base_service, paths = device_fixture(tmp_path, device_platform='darwin')
    settings = replace(base_service.settings, model_root_path=str(tmp_path / 'runtime'))
    service = preparation.MediaScriptPreparation(
        profile_path=settings.device_resource_profile_path, device=base_service.device,
        settings=settings, write_paths=paths, verify_identity=access.verify_identity)
    for path in paths.values():
        path.mkdir(exist_ok=True)
    previous = asdict(HostBudget(95, 32 * 1024**2, None, 128 * 1024, None, 128 * 1024))
    service.profile_path.parent.mkdir()
    service.profile_path.write_text(json.dumps({'format_version': 1, 'profile_id': 'prior', 'revision': 4,
        'device': asdict(service.device), 'budget': previous, 'backends': {}}))
    original = service.profile_path.read_bytes()
    monkeypatch.setattr(preparation, 'sample_host_memory', lambda: SimpleNamespace(
        platform='darwin', pressure='normal', available_bytes=2 * 1024**3))
    plan_id, budget = service.prepare(preparation.MediaScriptPreparationShape(preparation.SCOPE), actor,
                                      request_id='script-prep')
    assert service.prepare(preparation.MediaScriptPreparationShape(preparation.SCOPE), actor,
                           request_id='script-prep')[0] == plan_id
    assert budget.memory_policy.platform == 'darwin' and budget.cpu_render is None
    assert service.profile_path.read_bytes() == original

    def execute(_scheduler, _grant, argv, **kwargs):
        assert tuple(argv[:4]) == (str(toolchain.python), '-I', '-B', '-S')
        output, = kwargs['output_paths']
        Image.new('RGBA', (16, 16), (1, 2, 3, 255)).save(output)
        return GrantedCommandResult(0, b'', b'',
            ObservedCommandResources(24 * 1024**2, 1, complete_sample, complete_sample))

    monkeypatch.setattr(preparation, 'run_granted_command', execute)
    resources = HostResourceProbe(repo.database_path, disk_paths=paths, budget=budget)
    monkeypatch.setattr(resources, '_sample', lambda facts, **_: HostResourceDecision(True, facts, {}))
    runtime = build_device_runtime(database_path=repo.database_path, device_lock_path=tmp_path / 'test-only.lock',
        device_access=access, registrations={'device_preparation': service.registration()},
        resources=resources, processes=HostProcessProbe(), dispatch_owner=('device_preparation', plan_id))
    try:
        request = runtime.scheduler.submit(service.intent(plan_id, actor), actor)
        assert request_kind(database_path=repo.database_path, request_id=request.id, actor=actor) == 'media_script'
        other = CreationExecutionActor(actor.workspace_id, str(uuid4()))
        with pytest.raises(PermissionError):
            service.status(database_path=repo.database_path, request_id=request.id, actor=other)
        assert runtime.run_once()
        status = service.status(database_path=repo.database_path, request_id=request.id, actor=actor)
        if not complete_sample:
            assert status['failure_code'] == 'device_preparation_sampling_incomplete'
            with pytest.raises(DeviceProfileUnavailable, match='完成回执'):
                service.finalize(database_path=repo.database_path, request_id=request.id, actor=actor)
            assert service.profile_path.read_bytes() == original
            return
        assert status['state'] == 'done'
        profile = service.finalize(database_path=repo.database_path, request_id=request.id, actor=actor)
        assert profile.revision == 5 and profile.budget.cpu_render is None
        assert profile.budget.max_cpu_percent == 95
        assert service.finalize(database_path=repo.database_path, request_id=request.id, actor=actor).digest == profile.digest
        script = profile.budget.media_script
        assert (script.max_process_rss_bytes, script.max_process_threads) == (48 * 1024**2, 2)
        assert (script.max_threads, script.max_timeout_seconds, script.max_stdout_bytes,
                script.max_stderr_bytes, script.max_input_count, script.max_input_bytes) == (1, 10.0, 1024, 1024, 0, 0)
        original_sealed = media_script.seal_media_script(
            script_source='from PIL import Image\nImage.new("RGB", (16,16)).save(outputs["proof.png"])',
            language='python', parameters={}, input_revisions=(),
            requested_outputs=(replace(preparation.OUTPUT, name='proof.png'),), toolchain=toolchain)
        recomputed = media_script.media_script_resource_facts(sealed=original_sealed,
            limits=media_script_jobs.script_limits(script), input_sizes={}, threads=script.max_threads)
        frozen = media_script.media_script_resource_facts(sealed=original_sealed,
            limits=media_script.ScriptExecutionLimits(10.0, 1024, 1024, 0), input_sizes={}, threads=1)
        assert recomputed == frozen
        assert profile.evidence['media_script']['status'] == 'recorded'
        evidence_path = next((service.profile_path.parent / 'resource-profile-evidence').glob('*_media_script.json'))
        evidence_path.unlink()
        without_evidence = load_device_resource_profile(service.profile_path, device=service.device,
            backend_identities=lambda name, operation: backend_identity(name, operation, settings=settings))
        assert without_evidence.budget.media_script is None
    finally:
        assert runtime.stop(2)
