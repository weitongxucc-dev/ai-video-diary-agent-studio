"""Scheduled material routes must never fall through to unscheduled heavy work."""

from app.materials.intake import MaterialIntakeUseCase

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException, Request

from app import main as main_module
from app.materials import intake_routes
from test_material_copy_confirmation_api import material_intake_no_execution
from app.member_permits import HostBudgetUncalibrated, cpu_render_budget_from_env, creation_stage_budgets_from_env, host_budget_from_env
from app.production import ProductionRepository

#: 有限隔离测试档；这些数值不是本机生产标定结果。
_CALIBRATED_ENV = {
    "DEVICE_HOST_MAX_CPU_PERCENT": "60",
    "DEVICE_HOST_MIN_AVAILABLE_MEMORY_BYTES": "1073741824",
    "DEVICE_HOST_MAX_SWAP_USED_BYTES": "1073741824",
    "DEVICE_HOST_MIN_FREE_DISK_BYTES": "21474836480",
    "DEVICE_HOST_MAX_DISK_IO_BYTES_PER_SECOND": "20971520",
    "DEVICE_HOST_MAX_UNIT_INPUT_BYTES": "268435456",
    "DEVICE_CPU_RENDER_MAX_DURATION_SECONDS": "300",
    "DEVICE_CPU_RENDER_MAX_PIXEL_SECONDS": "200000000",
    "DEVICE_CPU_RENDER_MAX_WIDTH_PX": "1920",
    "DEVICE_CPU_RENDER_MAX_HEIGHT_PX": "1080",
    "DEVICE_CPU_RENDER_MAX_INPUT_BYTES": "268435456",
    "DEVICE_CPU_RENDER_MAX_CLIP_COUNT": "60",
    "DEVICE_CPU_RENDER_MAX_OVERLAY_COUNT": "40",
    "DEVICE_CPU_RENDER_MAX_OUTPUT_BYTES": "8000000",
    "DEVICE_CPU_RENDER_MAX_THREADS": "2",
    "DEVICE_CPU_RENDER_MAX_PROCESS_THREADS": "16",  # Existing finite synthetic profile field.
    "DEVICE_CPU_RENDER_MAX_TIMEOUT_SECONDS": "900",
    "DEVICE_CPU_RENDER_ADDITIONAL_MEMORY_BYTES": "1073741824",
    "DEVICE_CPU_RENDER_ADDITIONAL_DISK_BYTES": "10737418240",
    "DEVICE_NARRATION_MAX_TEXT_CHARS": "1000",
    "DEVICE_NARRATION_MAX_SECTION_COUNT": "10",
    "DEVICE_NARRATION_MAX_REFERENCE_BYTES": "1000000",
    "DEVICE_NARRATION_MAX_DURATION_SECONDS": "300",
    "DEVICE_NARRATION_MAX_OUTPUT_BYTES": "8000000",
    "DEVICE_NARRATION_MAX_THREADS": "2",
    "DEVICE_NARRATION_MAX_TIMEOUT_SECONDS": "300",
    "DEVICE_NARRATION_MAX_PROCESS_RSS_BYTES": "1073741824",
    "DEVICE_NARRATION_MAX_PROCESS_THREADS": "16",
    "DEVICE_NARRATION_RUNTIME_SAMPLE_SECONDS": "0.1",
    "DEVICE_NARRATION_ADDITIONAL_MEMORY_BYTES": "1073741824",
    "DEVICE_NARRATION_ADDITIONAL_DISK_BYTES": "10000000",
    "DEVICE_MONTAGE_MAX_SECTION_COUNT": "10",
    "DEVICE_MONTAGE_MAX_ASSET_COUNT": "20",
    "DEVICE_MONTAGE_MAX_INPUT_BYTES": "1000000",
    "DEVICE_MONTAGE_MAX_OUTPUT_BYTES": "1000000",
    "DEVICE_MONTAGE_MAX_TIMEOUT_SECONDS": "10",
    "DEVICE_MONTAGE_ADDITIONAL_MEMORY_BYTES": "1073741824",
}


@pytest.fixture(autouse=True)
def material_processing_metadata_guard(request, monkeypatch, tmp_path):
    if request.node.originalname not in {
        "test_scheduled_material_routes_reject_missing_driver_before_heavy_work",
        "test_scheduled_scan_rejects_scheduler_from_another_database",
    }:
        return None
    from app.auth import SupabaseAuthContext
    from app.config import Settings
    from app.device_runtime import DeviceRuntime
    from app.device_scheduler import DeviceScheduler

    violations = []

    def forbidden(*args, **kwargs):
        violations.append("runtime, grant or scan outside rejection metadata scope")
        pytest.fail(violations[-1])

    for name in ("start", "run_once", "wake"):
        monkeypatch.setattr(DeviceRuntime, name, forbidden)
    monkeypatch.setattr(DeviceScheduler, "pick_and_grant", forbidden)
    monkeypatch.setattr(MaterialIntakeUseCase, "scan_library", forbidden)
    settings = Settings(database_path=str(tmp_path / "studio.sqlite3"),
        video_inbox_path=str(tmp_path / "library"), video_output_path=str(tmp_path / "output"),
        model_root_path=str(tmp_path / "models"), temporary_root_path=str(tmp_path / "temporary"),
        draft_output_path=str(tmp_path / "drafts"), jianying_draft_root_path=str(tmp_path / "jianying"),
        obsidian_vault_path=None, hermes_radar_path=None, local_whisper_python_path=None,
        local_whisper_cli_path=None, local_whisper_model_path=None, model_runtime_python_path=None,
        native_portrait_worker_path=None, supabase_url=None, supabase_publishable_key=None)
    monkeypatch.setattr(main_module, "settings", settings)
    monkeypatch.setattr(main_module, "auth_context", SupabaseAuthContext(settings))
    monkeypatch.setattr(main_module, "device_runtime", None)
    monkeypatch.setattr(main_module, "material_ingestion", None)
    request.addfinalizer(lambda: assert_no_execution())

    def assert_no_execution():
        assert violations == []


def _request() -> Request:
    return Request({"type": "http", "method": "POST", "path": "/api/production/materials", "headers": []})


def _material_routes(monkeypatch: pytest.MonkeyPatch, database_path=None) -> Mock:
    repository = Mock()
    repository.database_path = database_path
    repository.list_assets_page.return_value = ([], 0)
    monkeypatch.setattr(main_module, "production_repo", repository)
    monkeypatch.setattr(main_module, "current_workspace_id", lambda request: "workspace-one")
    monkeypatch.setattr(
        intake_routes, "material_binding_status",
        lambda workspace_id, repo: SimpleNamespace(
            bound_to_current_workspace=True, directory_state="ready", directory_message="",
        ),
    )
    monkeypatch.setattr(main_module, "material_execution_mode", "scheduled")
    return repository


def test_scheduled_material_routes_reject_missing_driver_before_heavy_work(monkeypatch: pytest.MonkeyPatch) -> None:
    violations = material_intake_no_execution(monkeypatch)
    repository = _material_routes(monkeypatch)
    monkeypatch.setattr(main_module, "device_runtime", None)
    monkeypatch.setattr(main_module, "material_ingestion", None)

    routes = (
        lambda: main_module._material_intake_http_adapter().scan_material_intake(_request()),
        lambda: main_module._material_intake_http_adapter().retry_material_intake("asset-one", _request()),
        lambda: next(route.endpoint for route in main_module.app.routes if route.name == "scan_production_materials")(_request()),
        lambda: next(route.endpoint for route in main_module.app.routes if route.name == "analyze_production_material")("asset-one", _request()),
    )
    for route in routes:
        with pytest.raises(HTTPException) as error:
            route()
        assert error.value.status_code == 503

    repository.material_intake.scan_library.assert_not_called()
    repository.analyze_asset.assert_not_called()
    repository.material_intake.retry_material_ingestion.assert_not_called()
    assert violations == []


def test_scheduled_scan_uses_discovery_and_manual_retry_wakes_ingestion(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    repository = _material_routes(monkeypatch, tmp_path / "task.sqlite")
    scheduler = SimpleNamespace(database_path=tmp_path / "task.sqlite")
    service = SimpleNamespace(
        repository=repository,
        execution_mode="scheduled",
        scheduler=scheduler,
        scan_once=Mock(return_value=[]),
        wake=Mock(),
    )
    runtime = SimpleNamespace(scheduler=scheduler, running=True, last_error=None)
    monkeypatch.setattr(main_module, "device_runtime", runtime)
    monkeypatch.setattr(main_module, "material_ingestion", service)

    result = next(route.endpoint for route in main_module.app.routes if route.name == "scan_production_materials")(_request())
    assert result.total_count == 0
    service.scan_once.assert_called_once_with()
    repository.material_intake.scan_library.assert_not_called()

    monkeypatch.setattr(main_module, "_material_asset_response", lambda asset: asset)
    assert main_module._material_intake_http_adapter().retry_material_intake("asset-one", _request()) is repository.get_asset.return_value
    repository.material_intake.retry_material_ingestion.assert_called_once_with("workspace-one", "asset-one")
    service.wake.assert_called_once_with()
    with pytest.raises(HTTPException) as error:
        next(route.endpoint for route in main_module.app.routes if route.name == "analyze_production_material")("asset-one", _request())
    assert error.value.status_code == 503
    repository.analyze_asset.assert_not_called()


def test_scheduled_scan_rejects_scheduler_from_another_database(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    violations = material_intake_no_execution(monkeypatch)
    repository = _material_routes(monkeypatch, tmp_path / "task.sqlite")
    scheduler = SimpleNamespace(database_path=tmp_path / "other.sqlite")
    service = SimpleNamespace(
        repository=repository,
        execution_mode="scheduled",
        scheduler=scheduler,
        scan_once=Mock(return_value=[]),
    )
    monkeypatch.setattr(main_module, "device_runtime", SimpleNamespace(scheduler=scheduler, running=True, last_error=None))
    monkeypatch.setattr(main_module, "material_ingestion", service)

    with pytest.raises(HTTPException) as error:
        next(route.endpoint for route in main_module.app.routes if route.name == "scan_production_materials")(_request())
    assert error.value.status_code == 503
    service.scan_once.assert_not_called()
    repository.material_intake.scan_library.assert_not_called()
    assert violations == []


def test_scheduled_mode_cannot_start_legacy_worker_or_stop_it_during_unwired_reload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(main_module, "material_execution_mode", "scheduled")
    new_legacy_service = Mock()
    stop_execution = Mock()
    stop_ingestion = Mock()
    monkeypatch.setattr(main_module, "_new_material_ingestion", new_legacy_service)
    monkeypatch.setattr(main_module, "_stop_device_runtime", stop_execution)
    monkeypatch.setattr(main_module, "_stop_material_ingestion", stop_ingestion)

    with pytest.raises(RuntimeError, match="尚未接入整机许可运行时"):
        main_module._start_material_ingestion()
    with pytest.raises(HTTPException) as error:
        main_module._reload_runtime_dependencies()
    assert error.value.status_code == 503 and "安全重载尚未接通" in error.value.detail
    new_legacy_service.assert_not_called()
    stop_execution.assert_not_called()
    stop_ingestion.assert_not_called()


def test_scheduled_material_worker_starts_bound_service(monkeypatch: pytest.MonkeyPatch) -> None:
    service = Mock()
    monkeypatch.setattr(main_module, "material_execution_mode", "scheduled")
    monkeypatch.setattr(main_module, "material_ingestion", service)

    main_module._start_material_ingestion()

    service.start.assert_called_once_with()


def test_one_runtime_carries_creation_job_and_scheduled_material_without_starting(
    tmp_path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """一把锁、一张队列、一个驱动线程；交互许可不因定时通道关闭而缺席。"""
    repository = ProductionRepository(tmp_path / "production.sqlite", tmp_path / "library")
    monkeypatch.setattr(main_module, "production_repo", repository)
    monkeypatch.setattr(main_module, "material_execution_mode", "scheduled")
    for name, value in _CALIBRATED_ENV.items():
        monkeypatch.setenv(name, value)

    from dataclasses import replace
    from app.audio_delivery_policy import AudioEncodeBudget, FinalMuxBudget
    from app.packet_copy_policy import PacketCopyBudget
    profile = main_module._device_resource_profile()
    packet_budget = PacketCopyBudget('a'*64, 1024**3, 1024**3, 32, 1, .1, 24576, 49152, 65536, 30)
    encode_budget = AudioEncodeBudget('b'*64, 1024**3, 1024**3, 32, 1, .1, 24576, 49152, 65536, 30)
    mux_budget = FinalMuxBudget('c'*64, 1024**3, 1024**3, 32, 1, .1, 24576, 49152, 65536, 30)
    profile = replace(profile, budget=replace(profile.budget, packet_copy=packet_budget,
        audio_encode=encode_budget, final_mux=mux_budget))
    monkeypatch.setattr(main_module, "_device_resource_profile", lambda: profile)

    runtime, service = main_module._build_device_components(repository=repository)

    # 只装好、不启动：驱动线程由生命周期统一启停，装配阶段不得自己起。
    assert runtime.running is False
    assert set(runtime.registrations) == {
        "creation_job", "media_preview", "platform_publish", "material_asset", "quality_check", "assistant_turn_video",
    }
    assert runtime.registrations["assistant_turn_video"].owner.database == runtime.scheduler.database_path
    # 素材服务拿的是同一个 runtime 的同一张队列，不是第二条。
    assert service is not None
    assert service.repository is repository
    assert service.execution_mode == "scheduled"
    assert service.scheduler is runtime.scheduler
    assert runtime.registrations["material_asset"].executor._service is service
    preview = runtime.registrations["media_preview"]
    assert type(preview.owner).__name__ == "ProfilePreviewOwner"
    assert preview.owner.repository is repository
    assert type(preview.executor).__name__ == "ProfilePreviewExecutor"
    assert runtime.scheduler.database_path == repository.database_path.resolve()
    from app.device_paths import device_lock_path
    assert runtime.scheduler.lock_path == device_lock_path()
    creation = runtime.registrations["creation_job"]
    assert creation.owner.audio_assembly is creation.executor.audio_assembly
    assert creation.executor.audio_assembly.repository is repository
    delivery = creation.owner.audio_delivery
    assert delivery is creation.executor.audio_delivery
    assert delivery.audio is creation.owner.audio_assembly
    assert delivery.picture is creation.owner.packet_copy_assembly is creation.executor.packet_copy_assembly
    assert delivery.repository is repository
    assert delivery.audio_budget is encode_budget and delivery.mux_budget is mux_budget
    assert delivery.reserve_bytes == profile.budget.min_free_disk_bytes
    fragments = creation.owner.picture_fragments
    assert fragments is creation.executor.picture_fragments
    assert fragments.repository is repository
    assert fragments.packet is delivery.picture
    assert fragments.budget is profile.budget.cpu_render
    assert fragments.metadata.audio_service is delivery.audio
    assert fragments.metadata.picture_renderer is fragments.renderer
    runtime_facts = Mock(return_value={"backend_identity": "actual-backend"})
    monkeypatch.setattr(main_module, "_narration_runtime_facts", runtime_facts)
    for consumer in (creation.owner, creation.owner.segments):
        assert consumer.narration_runtime_facts("workspace-one", "task-one") == {
            "backend_identity": "actual-backend"}
    assert runtime_facts.call_args_list == [
        (("workspace-one", "task-one"), {"repository": repository}),
        (("workspace-one", "task-one"), {"repository": repository}),
    ]


def test_interactive_permit_survives_when_scheduled_material_is_off(
    tmp_path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = ProductionRepository(tmp_path / "production.sqlite", tmp_path / "library")
    monkeypatch.setattr(main_module, "production_repo", repository)
    monkeypatch.setattr(main_module, "material_execution_mode", "legacy")
    for name, value in _CALIBRATED_ENV.items():
        monkeypatch.setenv(name, value)

    runtime, service = main_module._build_device_components(repository=repository)

    # 定时触发关着，交互式许可照样在，且仍然只有这一个运行时。
    assert set(runtime.registrations) == {
        "creation_job", "media_preview", "platform_publish", "quality_check", "assistant_turn_video", "material_asset",
    }
    assert runtime.registrations["material_asset"].owner.completed_only
    preview = runtime.registrations["media_preview"]
    assert type(preview.owner).__name__ == "ProfilePreviewOwner"
    assert preview.owner.repository is repository
    assert type(preview.executor).__name__ == "ProfilePreviewExecutor"
    assert service is None


def test_uncalibrated_budget_refuses_to_build_a_runtime(
    tmp_path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """没有真实标定值就明确拒绝建造，不猜预算、不放一个永远返回 None 的假探针。"""
    repository = ProductionRepository(tmp_path / "production.sqlite", tmp_path / "library")
    monkeypatch.setattr(main_module, "production_repo", repository)
    for name in _CALIBRATED_ENV:
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(HostBudgetUncalibrated, match="尚未标定"):
        main_module._build_device_components(repository=repository)


def test_explicit_device_binding_uses_supplied_repository_and_shared_material_scheduler(tmp_path, monkeypatch):
    from dataclasses import asdict, replace
    import json
    import os
    from pathlib import Path

    import app.device_runtime as device_module
    import app.member_permits as probe_module
    from app.bootstrap import bind_device_runtime
    from app.creation_execution import CreationExecutionActor
    from app.device_runtime import OwnerRegistration
    from app.local_members import LocalMemberService
    from app.material_ingestion import MaterialHashOwnerVerifier, MaterialHashUnitExecutor
    from app.member_permits import MemberDeviceAccess, creation_job_registration

    repository = ProductionRepository(tmp_path / 'explicit' / 'production.sqlite', tmp_path / 'explicit' / 'library')
    members = LocalMemberService(repository.database_path)
    member, _token = members.join(members.create_invite_code(), '显式构造 normal 合成成员')
    assert repository is not main_module.production_repo and members is not main_module.local_members_service
    assert repository.database_path.resolve() != Path(main_module.production_repo.database_path).resolve()
    settings = replace(main_module.settings, database_path=str(repository.database_path),
        video_inbox_path=str(repository.video_library_path), video_output_path=str(tmp_path / 'explicit-output'))
    for name, value in _CALIBRATED_ENV.items():
        monkeypatch.setenv(name, value)
    cpu_budget = cpu_render_budget_from_env()
    narration_budget, montage_budget = creation_stage_budgets_from_env()
    budget = replace(host_budget_from_env(cpu_render=cpu_budget),
        narration=narration_budget, montage=montage_budget)
    identity_access = MemberDeviceAccess(members)
    verify_identity = identity_access.verify_identity
    assert verify_identity(CreationExecutionActor('local', member.member_id)) == 'ready'
    media = main_module.TaskMediaJobs(repository, facts=main_module._task_media_facts,
        verify_identity=verify_identity, on_settled=main_module._wake_assistant_continuations)
    record_admission = media.record_admission
    material_executor = MaterialHashUnitExecutor()
    registrations = {
        'creation_job': creation_job_registration(repository,
            render_action=main_module._render_creation_stage_with_grant,
            render_is_valid=main_module._creation_stage_valid_with_grant,
            cpu_render_budget=cpu_budget, narration_budget=narration_budget, montage_budget=montage_budget,
            verify_identity=verify_identity, task_media=media),
        'material_asset': OwnerRegistration(MaterialHashOwnerVerifier(repository), material_executor),
    }
    observations = {}
    steps = []
    original_probes = probe_module.build_host_probes
    original_runtime = device_module.build_device_runtime
    original_bind = material_executor.bind

    def observe_probes(**kwargs):
        steps.append('host_probes')
        value = original_probes(**kwargs)
        observations['probe_arguments'] = kwargs
        observations['probes'] = value
        return value

    def observe_runtime(**kwargs):
        steps.append('device_runtime')
        value = original_runtime(**kwargs)
        observations['runtime_arguments'] = kwargs
        return value

    def observe_bind(service):
        steps.append('material_bind')
        return original_bind(service)

    monkeypatch.setattr(probe_module, 'build_host_probes', observe_probes)
    monkeypatch.setattr(device_module, 'build_device_runtime', observe_runtime)
    monkeypatch.setattr(material_executor, 'bind', observe_bind)
    runtime, service = bind_device_runtime(repository=repository, settings=settings, members=members,
        registrations=registrations, budget=budget, material_executor=material_executor,
        verify_identity=verify_identity, record_admission=record_admission)
    try:
        assert steps == ['host_probes', 'device_runtime', 'material_bind']
        probe_arguments = observations['probe_arguments']
        runtime_arguments = observations['runtime_arguments']
        assert probe_arguments['budget'] is budget
        assert probe_arguments['database_path'] == repository.database_path
        assert probe_arguments['disk_paths'] == {'database': repository.database_path.resolve().parent,
            'output': Path(settings.video_output_path).expanduser(), 'temporary': settings.effective_temporary_root_path}
        assert runtime_arguments['registrations'] is registrations
        assert runtime_arguments['resources'] is observations['probes'][0]
        assert runtime.host_observer is runtime_arguments['resources']
        assert runtime_arguments['host_observer'] is runtime.host_observer
        assert runtime.host_observer.memory_monitor is observations['probes'][0].memory_monitor
        assert runtime_arguments['poll_interval_seconds'] == probe_arguments['device_poll_interval_seconds'] == 1.0
        assert not runtime.host_observer.observing
        assert runtime_arguments['processes'] is observations['probes'][1]
        assert runtime_arguments['device_access']._members is members
        assert runtime_arguments['device_access']._identity_verifier is verify_identity
        assert runtime_arguments['admission_recorder'] is record_admission
        assert runtime_arguments['activity_source_reliable'] is True
        assert runtime.scheduler.database_path == repository.database_path.resolve()
        from app.device_paths import device_lock_path
        assert runtime.scheduler.lock_path == device_lock_path()
        assert not runtime.running
        assert service._thread is None
        assert all(runtime.registrations[name] is value for name, value in registrations.items())
        assert service.repository is repository and service.execution_mode == 'scheduled'
        assert service.scheduler is runtime.scheduler and material_executor._service is service
        assert service.scan_interval_seconds == 60 and service.stable_seconds == 10
        destination = os.environ.get('DEVICE_RUNTIME_ASSEMBLY_EVIDENCE_DIR')
        if destination:
            Path(destination, 'NORMAL_SUMMARY.json').write_text(json.dumps({
                'explicit_database': str(runtime.scheduler.database_path),
                'ambient_database': str(main_module.production_repo.database_path),
                'lock_path': str(runtime.scheduler.lock_path), 'steps': steps,
                'registered_roles': list(registrations), 'original_registration_objects': True,
                'explicit_member_identity_admission_budget_refs': True,
                'real_probe_types': [type(probe).__name__ for probe in observations['probes']],
                'runtime_type': type(runtime).__name__, 'material_type': type(service).__name__,
                'shared_scheduler': True, 'runtime_started': runtime.running,
                'existing_calibrated_environment': _CALIBRATED_ENV, 'parsed_host_budget': asdict(budget),
                'starts_dispatch_models_native_resource_samples': 0,
                'observations': 'Forward original constructors/bind; no fake construction, guard or success result.',
            }, ensure_ascii=False, indent=2) + '\n')
    finally:
        assert runtime.stop(1)
