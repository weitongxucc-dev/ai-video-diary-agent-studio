"""Measure one built-in no-input PNG in the production Seatbelt worker."""
from dataclasses import asdict, dataclass, replace
import math
import os
from pathlib import Path
import tempfile
import threading
import time

import psutil

from app.device_resource_configuration import backend_identity
from app.device_resource_preparation import (
    MEDIA_SCRIPT_PREPARATION_UNIT, DeviceResourcePreparation, PreparationSamplingIncomplete,
    _atomic_json, _profile_lock, _profile_state,
)
from app.device_resource_profile import DeviceProfileUnavailable, _digest, host_budget_from_payload, load_device_resource_profile
from app.device_resource_volumes import sample_write_volumes
from app.device_scheduler import RecoveryBlocked
from app.granted_subprocess import GrantedCommandError, run_granted_command
from app.host_memory import sample_host_memory, validate_observation_cadence
from app.host_resource_probes import HostBudget, MediaScriptBudget
from app.media_script import (
    PngOutputContract, ScriptExecutionLimits, media_script_resource_facts, prepare_media_script,
    seal_media_script, validate_prepared_media_script, verify_media_script_outputs,
)
from app.media_script_jobs import read_script_toolchain, script_limits


SCOPE = 'single_png_no_input'
METHOD = 'seatbelt-python-pillow-single-png/v1'
OUTPUT = PngOutputContract('probe.png', 64 * 1024, 16, 16)
# Keep Pillow resident long enough for the licensed process observer to sample.
# The program is only this host-owned sample and never reads caller data.
PROBE_SOURCE = """from PIL import Image
import time
Image.new("RGBA", (16, 16), (21, 60, 120, 255)).save(outputs["probe.png"])
time.sleep(0.2)
"""
COMMAND_LIMITS = ScriptExecutionLimits(10.0, 1024, 1024, 0)
SAMPLE_SECONDS = 0.02
TEMPORARY_BYTES = 256 * 1024
BOOTSTRAP_RSS_BYTES = 256 * 1024 * 1024
BOOTSTRAP_THREADS = 4
MEASURED_MARGIN = 2


@dataclass(frozen=True)
class MediaScriptPreparationShape:
    scope: str

    def __post_init__(self):
        if self.scope != SCOPE:
            raise ValueError('当前只支持准备单个无外部输入的 PNG 脚本预览')


class MediaScriptPreparation(DeviceResourcePreparation):
    unit_key = MEDIA_SCRIPT_PREPARATION_UNIT

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.root = self.root / 'media-script'
        self.cancel = threading.Event()

    def request_stop(self):
        self.cancel.set()

    def _shape_payload(self, shape):
        return asdict(shape)

    def _backend(self, name, budget):
        return backend_identity(name, budget, settings=self.settings)

    def _sealed_probe(self):
        toolchain = read_script_toolchain(Path(self.settings.model_root_path).expanduser())
        return seal_media_script(script_source=PROBE_SOURCE, language='python', parameters={},
                                 input_revisions=(), requested_outputs=(OUTPUT,), toolchain=toolchain)

    def _prepare_new(self, shape, actor, *, plan_id, request_binding):
        if self.device.platform != 'darwin':
            raise DeviceProfileUnavailable('图像脚本准备需要 macOS 的 Seatbelt 运行时')
        identity = self._backend('media_script', None)
        if identity is None:
            raise DeviceProfileUnavailable('请先安装并核验本设备的隔离 Python/Pillow 脚本运行时')
        with _profile_lock(self.profile_path):
            expected_revision, expected_digest = _profile_state(self.profile_path)
            previous = (load_device_resource_profile(self.profile_path, device=self.device,
                        backend_identities=self._backend) if expected_revision is not None else None)
        memory = sample_host_memory()
        rss = psutil.Process().memory_info().rss
        if memory.platform != 'darwin' or memory.pressure != 'normal' or memory.available_bytes is None or rss <= 0:
            raise DeviceProfileUnavailable('当前无法核验本机稳定的内存压力、可用内存或进程占用')
        budget = (previous.budget if previous is not None else
                  HostBudget(100, rss, None, TEMPORARY_BYTES, None, TEMPORARY_BYTES,
                             sample_seconds=self.policy.sample_seconds))
        policy = budget.memory_policy or self.policy.memory_policy
        validate_observation_cadence(policy, device_poll_interval_seconds=self.policy.poll_seconds,
                                     probe_seconds=budget.sample_seconds)
        remaining = memory.available_bytes - max(rss, budget.min_available_memory_bytes)
        memory_limit = min(BOOTSTRAP_RSS_BYTES, math.floor(remaining * self.policy.probe_headroom_fraction))
        if memory_limit <= 0:
            raise DeviceProfileUnavailable('可用内存不足，无法安排隔离脚本测量')
        if not all(item['passed'] for item in sample_write_volumes(self.write_paths,
                {'database': 0, 'output': OUTPUT.max_bytes, 'temporary': TEMPORARY_BYTES},
                reserve_bytes=budget.min_free_disk_bytes, verify_writable=True).values()):
            raise DeviceProfileUnavailable('产物或临时卷没有足够空间执行 PNG 脚本测量')
        if not budget.min_available_memory_bytes or not budget.min_free_disk_bytes:
            raise DeviceProfileUnavailable('现有设备档缺少可核验的内存或磁盘预留，请先准备基础能力')

        sealed = self._sealed_probe()
        resources = media_script_resource_facts(sealed=sealed, limits=COMMAND_LIMITS, input_sizes={}, threads=1)
        script = MediaScriptBudget(
            max_script_bytes=256, max_parameters_bytes=resources['parameters_bytes'],
            max_input_count=0, max_input_bytes=0, max_output_count=1,
            max_width_px=OUTPUT.max_width, max_height_px=OUTPUT.max_height,
            max_output_pixels=resources['output_pixels'], max_output_bytes=OUTPUT.max_bytes,
            max_stdout_bytes=COMMAND_LIMITS.max_stdout_bytes, max_stderr_bytes=COMMAND_LIMITS.max_stderr_bytes,
            max_threads=1, max_timeout_seconds=COMMAND_LIMITS.timeout_seconds,
            max_process_rss_bytes=memory_limit, max_process_threads=BOOTSTRAP_THREADS,
            runtime_sample_seconds=SAMPLE_SECONDS, additional_memory_bytes=memory_limit,
            additional_disk_bytes=TEMPORARY_BYTES,
        )
        bootstrap = replace(budget, memory_policy=policy, media_script=script)
        plan = {'format_version': 1, 'id': plan_id, 'device': asdict(self.device),
                'request_binding': request_binding, 'actor_identity': actor.identity_payload(),
                'workspace_id': actor.workspace_id, 'member_id': actor.member_id,
                'shape': asdict(shape), 'resources': resources, 'bootstrap_budget': asdict(bootstrap),
                'backends': {'media_script': identity}, 'write_paths': self.write_paths,
                'expected_revision': expected_revision, 'expected_profile_digest': expected_digest,
                'build_identity': os.environ.get('YAOHE_BUILD_IDENTITY'),
                'host_observation': {'pressure': memory.pressure, 'available_bytes': memory.available_bytes,
                    'host_rss_bytes': rss, 'memory_policy_inherited': budget.memory_policy is not None,
                    'memory_policy_source': policy.evidence_reference}}
        plan['input_digest'] = _digest(plan)
        _atomic_json(self._plan_path(plan_id), plan)
        return plan_id, bootstrap

    def _resources(self, plan):
        return plan['resources']

    def bootstrap_budget(self, plan_id):
        return host_budget_from_payload(self._plan(plan_id)['bootstrap_budget'])

    def execute(self, grant, scheduler):
        plan = self._plan(grant.owner_id)
        try:
            check = scheduler.capture_dependency_check(grant)
            check()
            started = time.monotonic()
            limits = script_limits(self.bootstrap_budget(plan['id']).media_script)
            sealed = self._sealed_probe()
            if media_script_resource_facts(sealed=sealed, limits=limits, input_sizes={}, threads=1) != plan['resources']:
                raise ValueError('脚本测量输入或工具链已变化')
            with tempfile.TemporaryDirectory(prefix='script-preparation-', dir=self.write_paths['temporary']) as directory:
                prepared = prepare_media_script(sealed=sealed, input_paths={},
                    job_directory=Path(directory) / 'probe', limits=limits)
                validate_prepared_media_script(prepared)
                check()
                result = run_granted_command(scheduler, grant, prepared.argv,
                    timeout_seconds=limits.timeout_seconds, max_stdout_bytes=limits.max_stdout_bytes,
                    max_stderr_bytes=limits.max_stderr_bytes, cancel_event=self.cancel, env=prepared.env,
                    output_paths=[prepared.directory / 'out' / OUTPUT.name], max_output_file_bytes=OUTPUT.max_bytes)
                if result.returncode != 0:
                    raise ValueError('隔离 Python/Pillow 测量退出失败')
                image, = verify_media_script_outputs(prepared)
                if (image.width, image.height) != (OUTPUT.max_width, OUTPUT.max_height):
                    raise ValueError('脚本测量没有生成声明的 PNG 规格')
                sample = result.observed_resources
                if (sample is None or not sample.rss_sample_complete or not sample.threads_sample_complete
                        or not sample.peak_rss_bytes or not sample.peak_threads):
                    raise PreparationSamplingIncomplete('隔离脚本测量缺少完整进程采样')
                check()
            receipt = {'request_id': grant.request_id, 'generation': grant.generation, 'plan_id': plan['id'],
                       'input_digest': grant.input_digest, 'device': plan['device'], 'backends': plan['backends'],
                       'shape': plan['shape'], 'method': METHOD, 'media': asdict(image),
                       'elapsed_seconds': time.monotonic() - started, 'observed_resources': asdict(sample),
                       'stdout_bytes': len(result.stdout), 'stderr_bytes': len(result.stderr)}
            digest = _atomic_json(self.root / 'receipts' / f'{grant.request_id}-{grant.generation}.json', receipt)
        except RecoveryBlocked:
            raise
        except (GrantedCommandError, ValueError, OSError, KeyError) as exc:
            scheduler.fail_unit(grant, reason=('device_preparation_sampling_incomplete'
                if isinstance(exc, PreparationSamplingIncomplete) else 'device_preparation_failed'),
                failure_write=lambda conn, current: None)
            return
        scheduler.complete_unit(grant, checkpoint_database_path=scheduler.database_path,
            checkpoint_write=lambda conn, current: 'device-resource-preparation:' + digest)

    def finalize(self, *, database_path, request_id, actor):
        plan, receipt, identities, checkpoint = self._completed_receipt(
            database_path=database_path, request_id=request_id, actor=actor)
        budget = self.bootstrap_budget(plan['id'])
        probe = budget.media_script
        measured = receipt['observed_resources']
        rss, threads = measured['peak_rss_bytes'], measured['peak_threads']
        if (receipt['method'] != METHOD or not measured['rss_sample_complete'] or not measured['threads_sample_complete']
                or type(rss) is not int or not 0 < rss <= probe.max_process_rss_bytes
                or type(threads) is not int or not 0 < threads <= probe.max_process_threads):
            raise DeviceProfileUnavailable('隔离脚本资源回执没有在准备上限内取得完整测量')
        published_rss = min(probe.max_process_rss_bytes, rss * MEASURED_MARGIN)
        published = replace(probe, max_process_rss_bytes=published_rss, additional_memory_bytes=published_rss,
                            max_process_threads=min(probe.max_process_threads, threads * MEASURED_MARGIN))

        def evidence(name, payload):
            return {'format_version': 1, 'device': plan['device'], 'backend_identity': identities.get(name),
                    'budget_digest': _digest(payload), 'method': METHOD,
                    'input_range': {'scope': SCOPE, 'probe_resources': plan['resources'],
                                    'host_observation': plan['host_observation'], 'measured_margin': MEASURED_MARGIN,
                                    'checkpoint_ref': checkpoint},
                    'observations': receipt}

        return self._publish_profile(plan, receipt, identities, replace(budget, media_script=published),
                                     {'media_script'}, measurement_evidence=evidence)
