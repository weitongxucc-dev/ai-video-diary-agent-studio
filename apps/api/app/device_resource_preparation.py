"""Prepare CPU policy through the existing device permit, then atomically publish it.

This owner measures synthetic CPU work only. The policy is a bounded engineering
starting point, not an estimate of model memory or a promise about a whole film.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time

import psutil

from app.audio_timeline import PCM_CONTAINER_ALLOWANCE_BYTES, audio_mix_output_bounds
from app.clip_preview_resource_contract import CLIP_PREVIEW_PREPARATION_UNIT
from app.cpu_preparation_video import (LEGACY_PRESENTER_DELIVERY_CONTRACT, PRESENTER_DELIVERY_CONTRACT, PRESENTER_SOURCE_FRAME_RATE, measure_presenter_delivery,
    preparation_video_command, preparation_delivery_command)
from app.artwork_resource_preparation import (extend_render_budget, measure_template_inputs,
    measure_native_inputs, extend_native_budget)
from app.device_resource_configuration import _hash_file, backend_identity
from app.device_resource_profile import (
    PROFILE_OPERATION_NAMES, DeviceProfileIdentity, DeviceProfileUnavailable, _digest, load_device_resource_profile,
)
from app.device_resource_volumes import sample_write_volumes
from app.device_scheduler import RecoveryBlocked, SubmissionIntent, SchedulePolicy, VerifiedWork, cancel_ungranted_preparation
from app.device_runtime import OwnerRegistration
from app.host_memory import MemoryPolicy, sample_host_memory
from app.host_resource_probes import HostBudget, CpuRenderBudget, CpuAudioBudget, RuntimeCpuPolicy, Y4M_SERIAL_PICTURE_FORMAT, SCENE_PREPARATION_UNIT
from app.granted_subprocess import run_granted_command, GrantedCommandError, GrantedCommandTimeout
from app.media_execution.adapter import FfmpegAdapter
from app.media_execution.contracts import MediaExecutionError
from app.media_execution.cut_measurement import Mp4CutLimits, measure_mp4_cut
from app.visual_effects import VisualEffects


OWNER_TYPE = 'device_preparation'
POLICY_ID = 'interactive-cpu-preparation/v1'
FILE_AUDIO_MIX_PROBE = 'concurrent-pcm-file-inputs/v1'
MP4_CUT_PROBE = 'bounded-h264-aac-mp4-cut/v1'
MEDIA_SCRIPT_PREPARATION_UNIT = 'media-script-prepare:v1'
PREPARATION_PIPE_BYTES = 64 * 1024


class PreparationSamplingIncomplete(ValueError):
    """The original run did not establish a complete resource observation."""


@dataclass(frozen=True)
class CpuPreparationShape:
    width_px: int
    height_px: int
    frame_rate: int
    duration_seconds: float
    clip_count: int
    audio_input_count: int
    sample_rate: int
    channels: int
    source_bytes: int | None = None
    overlay_count: int = 0
    template_count: int = 0
    native_command: bool = False
    source_width_px: int | None = None
    source_height_px: int | None = None
    visual_effects: dict | None = None
    presenter_clip_count: int = 0
    measure_mp4_cut: bool = False

    def __post_init__(self):
        if any(type(value) is not int or value <= 0 for value in (
                self.width_px, self.height_px, self.frame_rate, self.clip_count,
                self.audio_input_count, self.sample_rate, self.channels)):
            raise ValueError('CPU preparation shape needs positive integer dimensions/counts')
        if type(self.overlay_count) is not int or self.overlay_count < 0:
            raise ValueError('Overlay count must be a nonnegative integer')
        if type(self.template_count) is not int or not 0 <= self.template_count <= self.overlay_count:
            raise ValueError('HTML动画图层数必须属于总叠加图层数')
        if type(self.native_command) is not bool:
            raise ValueError('程序化执行准备需要明确的布尔选择')
        if type(self.measure_mp4_cut) is not bool:
            raise ValueError('MP4 截取测量需要明确的布尔选择')
        if type(self.presenter_clip_count) is not int or not 0 <= self.presenter_clip_count < self.clip_count:
            raise ValueError('人物组合准备需要保留至少一个素材镜头，人物镜头数必须小于总镜头数')
        if self.presenter_clip_count and (self.frame_rate != 30 or self.overlay_count or self.native_command):
            raise ValueError('人物组合准备覆盖30帧、带字幕的直接切换，不包含额外图层或原生程序')
        if self.measure_mp4_cut and self.presenter_clip_count:
            raise ValueError('MP4 截取测量只支持普通 CPU 准备')
        if self.presenter_clip_count and self.source_bytes is None:
            raise ValueError('人物组合准备需要已知的生产输入总字节数')
        if self.source_bytes is not None and (type(self.source_bytes) is not int or self.source_bytes <= 0):
            raise ValueError('Known source bytes must be a positive exact file size')
        if (self.source_width_px, self.source_height_px) != (None, None) and any(
                type(value) is not int or value <= 0 or value % 2
                for value in (self.source_width_px, self.source_height_px)):
            raise ValueError('Source dimensions must be a complete even YUV width/height pair')
        if self.visual_effects is not None:
            effects = VisualEffects.model_validate(self.visual_effects)
            if effects.beauty_strength or effects.skin_exposure:
                raise ValueError('人像局部处理需要对应模型许可，不能用基础CPU准备代替')
        if (type(self.duration_seconds) not in (float, int) or not math.isfinite(self.duration_seconds)
                or self.duration_seconds <= 0 or self.width_px % 2 or self.height_px % 2):
            raise ValueError('CPU preparation needs finite duration and even YUV dimensions')


@dataclass(frozen=True)
class CpuPreparationPolicy:
    """Versioned, adjustable probe cost and sharing policy; no business size limit.

    One encoder thread and nice 10 yield CPU priority to interactive work.
    Available memory already excludes current resident usage. One host-process
    RSS worth of additional future growth is retained as recovery allowance;
    a probe can request half of the remaining currently available headroom.
    Twofold measured margins are declared engineering allowance, not measured
    capacity. Probe duration/timeout bound preparation cost, not the target film.
    """
    id: str = POLICY_ID
    recovery_rss_multiplier: float = 1.0
    probe_headroom_fraction: float = .5
    measured_margin: float = 2.0
    probe_seconds: float = 2.0
    timeout_seconds: float = 30.0
    sample_seconds: float = .1
    poll_seconds: float = 1.0
    cpu_nice: int = 10
    encoder: str = "libx264"
    encoder_preset: str = "fast"
    encoder_crf: int = 20
    probe_threads_per_input: int = 2
    probe_controller_threads: int = 4
    probe_output_stream_threads: int = 4

    def __post_init__(self):
        if (self.id != POLICY_ID or not math.isfinite(self.recovery_rss_multiplier) or self.recovery_rss_multiplier <= 0
                or not 0 < self.probe_headroom_fraction < 1 or not math.isfinite(self.measured_margin) or self.measured_margin < 1
                or not all(math.isfinite(v) and v > 0 for v in
                    (self.probe_seconds, self.timeout_seconds, self.sample_seconds, self.poll_seconds))):
            raise ValueError('Invalid CPU preparation policy')

    @property
    def memory_policy(self):
        cadence = self.poll_seconds + self.sample_seconds
        return MemoryPolicy('darwin', cadence * 3, cadence * 2, self.id)


def _read(path):
    return json.loads(Path(path).read_bytes())


def _atomic_json(path, document):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    descriptor, temporary = tempfile.mkstemp(prefix='.' + path.name + '-', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'wb') as output:
            output.write(raw)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return hashlib.sha256(raw).hexdigest()


@contextmanager
def _profile_lock(path):
    import fcntl
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix('.lock').open('a+b') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _profile_state(path):
    document = _read(path) if path.exists() else None
    return (document["revision"], _digest(document)) if document else (None, None)


def _mp4_cut_plan(shape, probe_seconds, budget, ffmpeg, ffprobe):
    seconds = min(2, math.floor(probe_seconds))
    render = budget.cpu_render
    if render.running_cpu_policy is None:
        raise DeviceProfileUnavailable('MP4 截取测量需要已配置的 CPU 运行策略')
    # Limit the synthetic sample in both orientations. The caller's preparation
    # shape and output allowance remain authoritative for smaller runs.
    width_cap, height_cap = (720, 1280) if shape.height_px > shape.width_px else (1280, 720)
    width, height = min(shape.width_px, width_cap), min(shape.height_px, height_cap)
    decode_pixels = math.ceil(width / 32) * math.ceil(height / 32) * 32**2
    rate, sample_rate = 30, 48000
    limits = Mp4CutLimits(width, height, decode_pixels, seconds, render.max_output_bytes // 3,
                          render.max_output_bytes, seconds * rate + math.ceil(seconds * sample_rate / 1024) + 1)
    tools = {}
    for name, path in (('ffmpeg', ffmpeg), ('ffprobe', ffprobe)):
        resolved = Path(path).resolve(strict=True)
        tools[name] = {'path': str(resolved), 'sha256': _hash_file(resolved)}
    return {'contract': MP4_CUT_PROBE, 'tools': tools, 'limits': asdict(limits),
            'frame_rate': rate, 'sample_rate': sample_rate, 'channels': 2,
            'selection': [0.25, 0.25 + seconds / 2], 'pipe_limit_bytes': PREPARATION_PIPE_BYTES,
            'cpu_policy': asdict(render.running_cpu_policy), 'sample_interval_seconds': budget.sample_seconds}


def request_kind(*, database_path, request_id, actor, queue_cancel=False):
    """Select the original service; ordinary device requests use their own cancellation route."""
    with closing(sqlite3.connect(Path(database_path).resolve().as_uri() + '?mode=ro', uri=True)) as connection:
        row = connection.execute('SELECT owner_type, workspace_id, member_id, unit_key '
            'FROM device_work_requests WHERE id=?', (request_id,)).fetchone()
    if queue_cancel and (row is None or row[0] != OWNER_TYPE):
        return None
    if row is None:
        raise KeyError(request_id)
    if row[:3] != (OWNER_TYPE, actor.workspace_id, actor.member_id):
        raise PermissionError('Preparation request belongs to another owner, workspace or member')
    kinds = {'cpu-prepare:v1': 'cpu', 'narration-prepare:v1': 'narration', 'montage-prepare:v1': 'montage',
             'presenter-prepare:v1': 'presenter', SCENE_PREPARATION_UNIT: 'scene_window',
             MEDIA_SCRIPT_PREPARATION_UNIT: 'media_script', CLIP_PREVIEW_PREPARATION_UNIT: 'clip_preview'}
    if row[3] not in kinds:
        raise ValueError('Unknown device preparation execution unit')
    return kinds[row[3]]


class DeviceResourcePreparation:
    """One narrow device owner; caller supplies existing identity and scheduler.

    prepare() does bounded filesystem/host reads and records the server-owned
    plan. registration() belongs in the existing scheduler with bootstrap_budget;
    it does not start it. finalize() accepts a completed scheduler receipt, never
    caller-provided measurement facts. The main composition controls lifecycle.
    """
    unit_key = "cpu-prepare:v1"

    def __init__(self, *, profile_path, device: DeviceProfileIdentity, settings, write_paths,
                 verify_identity, policy=CpuPreparationPolicy()):
        self.profile_path = Path(profile_path)
        if not self.profile_path.is_absolute():
            raise ValueError('Device resource profile path must be absolute')
        self.root = self.profile_path.parent / 'resource-preparations'
        self.device, self.settings = device, settings
        self.write_paths = {name: str(Path(path).resolve()) for name, path in write_paths.items()}
        if set(self.write_paths) != {'database', 'output', 'temporary'}:
            raise ValueError('Preparation needs actual database/output/temporary locations')
        self.verify_identity, self.policy = verify_identity, policy

    def _shape_payload(self, shape):
        values = asdict(shape)
        # Zero remains the original durable request shape.
        if shape.overlay_count == 0:
            values.pop('overlay_count')
        if shape.template_count == 0:
            values.pop('template_count')
        if not shape.native_command:
            values.pop('native_command')
        if not shape.presenter_clip_count:
            values.pop('presenter_clip_count')
        if not shape.measure_mp4_cut:
            values.pop('measure_mp4_cut')
        for key in ('source_width_px', 'source_height_px', 'visual_effects'):
            if values[key] is None:
                values.pop(key)
        return values

    def prepare(self, shape: CpuPreparationShape, actor, *, request_id: str):
        if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 200:
            raise ValueError('Preparation needs a bounded stable request identity')
        if self.verify_identity(actor) != 'ready':
            raise PermissionError('Device preparation needs a current authorized member')
        identity = actor.identity_payload()
        key = {'workspace_id': actor.workspace_id, 'actor_identity': identity, 'request_id': request_id}
        plan_id = _digest(key)[:32]
        binding = {**key, 'shape': self._shape_payload(shape), 'device': asdict(self.device), 'write_paths': self.write_paths}
        path = self.root / 'plans' / f'{plan_id}.json'
        with _profile_lock(path):
            if path.exists():
                plan = self._plan(plan_id)
                if plan.get('request_binding') != binding:
                    raise ValueError('同一准备请求键的输入已变化；请读取原结果，不复用旧键改写请求。')
                return plan_id, self.bootstrap_budget(plan_id)
            return self._prepare_new(shape, actor, plan_id=plan_id, request_binding=binding)

    def _prepare_new(self, shape: CpuPreparationShape, actor, *, plan_id, request_binding):
        if self.verify_identity(actor) != 'ready':
            raise PermissionError('Device preparation needs a current authorized local member')
        if self.device.platform != 'darwin':
            raise DeviceProfileUnavailable('当前CPU准备策略支持macOS；其他平台需要对应系统压力适配。')
        if shape.measure_mp4_cut and min(shape.duration_seconds, self.policy.probe_seconds) < 1:
            raise DeviceProfileUnavailable('MP4 截取测量需要至少 1 秒的准备样片')
        with _profile_lock(self.profile_path):
            previous = _read(self.profile_path) if self.profile_path.exists() else None
            resolved = (load_device_resource_profile(self.profile_path, device=self.device,
                backend_identities=lambda name, operation: backend_identity(name, operation, settings=self.settings))
                if previous else None)
            expected_revision = previous['revision'] if previous else None
            expected_digest = _digest(previous) if previous else None
        # Preparation owns CPU operation budgets, not existing host-wide policy.
        # Missing fields receive the versioned baseline; declared values retain
        # their original meaning, including an explicit observation-only IO None.
        inherited = ({name: getattr(resolved.budget, name) for name, value in previous['budget'].items()
            if name not in PROFILE_OPERATION_NAMES and (name != 'memory_policy' or value is not None)}
            if previous else {})
        ffmpeg, ffprobe = shutil.which('ffmpeg'), shutil.which('ffprobe')
        if not ffmpeg or not ffprobe:
            raise DeviceProfileUnavailable('请先修复应用附带的 FFmpeg/FFprobe，再准备基础媒体能力。')
        memory = sample_host_memory()
        host_rss = psutil.Process().memory_info().rss
        # This is additional future-growth headroom, not a second subtraction of
        # the running host's occupancy (already reflected in available_bytes).
        reserve = math.ceil(host_rss * self.policy.recovery_rss_multiplier)
        if memory.pressure == 'unknown' or memory.available_bytes is None:
            raise DeviceProfileUnavailable('无法读取系统内存压力；请恢复系统资源观察后重新准备。')
        preparation_reserve = max(reserve, inherited.get('min_available_memory_bytes', 0))
        if memory.pressure == 'critical' or memory.available_bytes <= preparation_reserve:
            raise DeviceProfileUnavailable('当前内存压力过高；请等待或关闭占用较大的应用后重新准备。')
        memory_limit = math.floor((memory.available_bytes - preparation_reserve) * self.policy.probe_headroom_fraction)
        presenter = bool(shape.presenter_clip_count)
        probe_seconds = (max(1, round(shape.duration_seconds * 30)) / 30 if presenter
                         else min(shape.duration_seconds, self.policy.probe_seconds))
        frames = round(probe_seconds * 30) if presenter else math.ceil(probe_seconds * shape.frame_rate)
        if shape.clip_count > frames:
            raise DeviceProfileUnavailable('本次单位包含的镜头多于有限小样本帧数；请拆小执行单元或选择成本更高的准备策略。')
        # Raw RGBA and float PCM bytes provide a declared finite output envelope.
        # Encoded output is still checked; this formula is not an encoder guarantee.
        raw_video = math.ceil(shape.width_px * shape.height_px * 4 * shape.frame_rate * probe_seconds)
        raw_audio = math.ceil(shape.sample_rate * shape.channels * 4 * probe_seconds)
        audio_fixture_bytes = (0 if presenter else
            math.ceil(shape.sample_rate * shape.channels * 2 * probe_seconds) + 2 * PCM_CONTAINER_ALLOWANCE_BYTES)
        output_limit = raw_video + raw_audio + audio_fixture_bytes
        # The production presenter render uses the dedicated FFmpeg execution
        # class. Measure its full frame clock in that same class.
        timeout = self.policy.timeout_seconds * (max(1, probe_seconds / self.policy.probe_seconds) if presenter else 1)
        cpu = None if presenter else RuntimeCpuPolicy(
            mode='darwin_nice', nice=self.policy.cpu_nice, evidence_reference=self.policy.id)
        render = CpuRenderBudget(probe_seconds, shape.width_px * shape.height_px * probe_seconds,
            shape.width_px, shape.height_px, output_limit, shape.clip_count, shape.overlay_count, output_limit, 1,
            timeout, memory_limit, output_limit, max((psutil.cpu_count() or 1) + 2,
                max(3, shape.clip_count, shape.audio_input_count, shape.overlay_count) * self.policy.probe_threads_per_input
                + self.policy.probe_controller_threads + self.policy.probe_output_stream_threads), cpu)
        if presenter:
            render = replace(render, serial_picture_format=Y4M_SERIAL_PICTURE_FORMAT)
        render = extend_render_budget(shape, render, output_limit)
        budget = HostBudget(100, reserve, None, output_limit, None, output_limit,
            sample_seconds=self.policy.sample_seconds, cpu_render=None if presenter else render,
            presenter_cpu_render=render if presenter else None,
            memory_policy=self.policy.memory_policy)
        try:
            budget = replace(budget, **inherited)
        except ValueError as exc:
            raise DeviceProfileUnavailable('现设备策略与CPU准备不兼容；请先调整设备策略后重新准备。') from exc
        disks = sample_write_volumes(self.write_paths,
            {'database': 0, 'output': output_limit, 'temporary': 2 * output_limit},
            reserve_bytes=budget.min_free_disk_bytes, verify_writable=True)
        if not all(item['passed'] for item in disks.values()):
            raise DeviceProfileUnavailable('实际输出卷或临时卷空间不足；请释放对应卷空间或更改该目录后重新准备。')
        operations = ('presenter_cpu_render',) if presenter else ('cpu_render', 'cpu_audio')
        identities = {name: backend_identity(name, render, settings=self.settings) for name in operations}
        if shape.native_command:
            from app.native_preparation_probe import require_native_dependencies
            require_native_dependencies(self.settings)
            identities['native_command'] = backend_identity('native_command', None, settings=self.settings)
        if not all(identities.values()):
            raise DeviceProfileUnavailable('基础媒体工具身份无法核验；请修复应用工具后重新准备。')
        planned_shape = asdict(shape)
        if not presenter:
            planned_shape.pop('presenter_clip_count')
        if not shape.measure_mp4_cut:
            planned_shape.pop('measure_mp4_cut')
        plan = {'format_version': 1, 'id': plan_id, 'device': asdict(self.device),
            'request_binding': request_binding, 'actor_identity': actor.identity_payload(),
            'workspace_id': actor.workspace_id, 'member_id': actor.member_id,
            'shape': planned_shape, 'policy': asdict(self.policy), 'bootstrap_budget': asdict(budget),
            'backends': identities, 'write_paths': self.write_paths, 'ffmpeg': ffmpeg, 'ffprobe': ffprobe,
            'host_observation': {'pressure': memory.pressure, 'available_bytes': memory.available_bytes,
                'host_rss_bytes': host_rss, 'recovery_allowance_bytes': reserve,
                'preparation_headroom_reserve_bytes': preparation_reserve,
                'scope': 'observation_at_prepare_not_future_capacity'},
            'host_policy_source': {'profile_revision': expected_revision, 'profile_digest': expected_digest,
                'evidence_reference': previous.get('evidence', {}).get('host') if previous else None,
                'preserved_fields': sorted(inherited),
                'new_fields_source': self.policy.id,
                'max_unit_input_bytes_scope': 'per_unit_input_capacity_not_cumulative_authorization'},
            'expected_revision': expected_revision, 'expected_profile_digest': expected_digest,
            'build_identity': os.environ.get('YAOHE_BUILD_IDENTITY'), 'probe_seconds': probe_seconds}
        if presenter:
            plan['presenter_delivery_probe'] = PRESENTER_DELIVERY_CONTRACT
        else:
            plan['audio_mix_probe'] = FILE_AUDIO_MIX_PROBE
        if shape.measure_mp4_cut:
            plan['mp4_cut_probe'] = _mp4_cut_plan(shape, probe_seconds, budget, ffmpeg, ffprobe)
        plan['input_digest'] = _digest(plan)
        _atomic_json(self.root / 'plans' / f'{plan_id}.json', plan)
        return plan_id, budget

    def _plan_path(self, plan_id):
        if not isinstance(plan_id, str) or len(plan_id) != 32 or any(c not in '0123456789abcdef' for c in plan_id):
            raise ValueError('Invalid preparation identity')
        return self.root / 'plans' / f'{plan_id}.json'

    def _plan(self, plan_id):
        plan = _read(self._plan_path(plan_id))
        if _digest({key: value for key, value in plan.items() if key != 'input_digest'}) != plan['input_digest']:
            raise ValueError('Preparation plan changed')
        return plan

    def intent(self, plan_id, actor):
        plan = self._plan(plan_id)
        if not self._can_access(plan, actor):
            raise PermissionError('Preparation belongs to another local member')
        return SubmissionIntent(plan['workspace_id'], OWNER_TYPE, plan_id, plan['input_digest'],
            self.unit_key, SchedulePolicy())

    def registration(self):
        return OwnerRegistration(self, self)

    def _can_access(self, plan, actor):
        return (getattr(actor, 'workspace_id', None), getattr(actor, 'member_id', None)) == (
            plan['workspace_id'], plan['member_id']) and actor.identity_payload() == plan['actor_identity'] and self.verify_identity(actor) == 'ready'

    def _resources(self, plan):
        shape = plan['shape']
        operation = self._render_operation(plan)
        limits = plan['bootstrap_budget'][operation]
        kind = 'creation_presenter_render' if operation == 'presenter_cpu_render' else 'creation_render'
        return {'kind': kind, 'execution_mode': 'cpu_ffmpeg', 'duration_seconds': plan['probe_seconds'],
            'width_px': shape['width_px'], 'height_px': shape['height_px'], 'input_bytes': 0,
            'clip_count': shape['clip_count'], 'overlay_count': shape.get('overlay_count', 0), 'max_output_bytes': limits['max_output_bytes'],
            'threads': limits['max_threads'], 'timeout_seconds': limits['max_timeout_seconds']}

    @staticmethod
    def _render_operation(plan):
        return 'presenter_cpu_render' if plan['shape'].get('presenter_clip_count') else 'cpu_render'

    def verify_submission(self, intent, actor):
        plan = self._plan(intent.owner_id)
        if not self._can_access(plan, actor) or intent != self.intent(plan['id'], actor):
            raise PermissionError('Preparation submission is not the server-owned plan')
        return VerifiedWork(plan['workspace_id'], OWNER_TYPE, plan['id'], plan['input_digest'],
            self.unit_key, plan['member_id'], 'normal_make', self._resources(plan))

    def check_current(self, request, conn):
        try:
            plan = self._plan(request.owner_id)
            if (plan['device'] != asdict(self.device) or plan['write_paths'] != self.write_paths
                    or _profile_state(self.profile_path) != (plan['expected_revision'], plan['expected_profile_digest'])
                    or (request.workspace_id, request.member_id, request.owner_type, request.unit_key) !=
                       (plan['workspace_id'], plan['member_id'], OWNER_TYPE, self.unit_key)
                    or request.input_digest != plan['input_digest'] or request.resources != self._resources(plan)):
                return 'stale'
            from app.creation_execution import CreationExecutionActor
            actor = CreationExecutionActor.from_event(plan['workspace_id'], plan['actor_identity'])
            if not self._can_access(plan, actor):
                return 'unauthorized'
            if any(backend_identity(name, None, settings=self.settings) != identity
                   for name, identity in plan['backends'].items()):
                return 'dependency'
            return 'ready'
        except (OSError, KeyError, ValueError):
            return 'dependency'

    def capture_local(self, request, conn):
        return lambda current: self.check_current(current, conn)

    def check_local(self, request, conn, observed):
        return observed(request)

    def can_manage(self, request, actor):
        return self._can_access(self._plan(request.owner_id), actor)

    can_view_detail = can_manage

    def cancel_if_plan_missing(self, *, database_path, lock_path, request_id, actor):
        from app.creation_execution import CreationExecutionActor

        def check_binding(request):
            if (not isinstance(actor, CreationExecutionActor)
                    or (request.owner_type, request.unit_key, request.workspace_id, request.member_id)
                    != (OWNER_TYPE, 'cpu-prepare:v1', actor.workspace_id, actor.member_id)
                    or actor.member_id.startswith('account:') != (actor.device_id is not None)
                    or (actor.device_id is not None and actor.device_id != self.device.device_id)):
                raise PermissionError('设备准备的原成员、工作区或设备身份不匹配')

        def plan_missing(request):
            try:
                self._plan_path(request.owner_id).lstat()
            except FileNotFoundError:
                return True
            except OSError as exc:
                raise RecoveryBlocked('原设备准备计划的位置不可核实') from exc
            return False

        def observe(request):
            check_binding(request)
            if not plan_missing(request):
                return False
            if self.verify_identity(actor) != 'ready':
                raise PermissionError('设备准备的原成员身份不可核验')
            return True

        def recheck(request, conn):
            check_binding(request)
            if not plan_missing(request):
                raise PermissionError('原设备准备计划已恢复，请按原计划处理')
            if actor.device_id is None and conn.execute(
                'SELECT 1 FROM local_members WHERE member_id=?', (actor.member_id,)
            ).fetchone() is None:
                raise PermissionError('原设备准备成员已失效')
            try:
                with os.scandir(self.root / 'receipts') as receipts:
                    if any(item.name.startswith(f'{request.id}-') and item.name.endswith('.json')
                           for item in receipts):
                        raise RecoveryBlocked('原设备准备已有回执，请按原许可核查')
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise RecoveryBlocked('原设备准备回执的位置不可核实') from exc

        return cancel_ungranted_preparation(database_path, lock_path, request_id,
            observe_owner=observe, recheck_owner=recheck)

    def can_wake(self, request, actor):
        return False

    def verify_retry(self, request, actor, reason, conn):
        raise PermissionError('请读取本次准备结果；失败后重新准备会保留原失败记录。')

    def bootstrap_budget(self, plan_id):
        from app.device_resource_profile import _budget
        plan = self._plan(plan_id)
        data = dict(plan['bootstrap_budget'])
        operation = self._render_operation(plan)
        data[operation] = _budget(CpuRenderBudget, data[operation])
        data['memory_policy'] = MemoryPolicy(**data['memory_policy'])
        return HostBudget(**data)

    def execute(self, grant, scheduler):
        plan = self._plan(grant.owner_id)
        shape = CpuPreparationShape(**plan['shape'])
        duration = plan['probe_seconds']
        started = time.monotonic()
        limits = plan['bootstrap_budget'][self._render_operation(plan)]
        deadline = started + limits['max_timeout_seconds']
        observations = []
        native_receipt = None
        audio_mix_probe = None
        limit = limits['max_output_bytes']
        def run(argv, paths=(), *, env=None, base_sample=True):
            result = run_granted_command(scheduler, grant, argv,
                timeout_seconds=deadline - time.monotonic(),
                max_stdout_bytes=PREPARATION_PIPE_BYTES, max_stderr_bytes=PREPARATION_PIPE_BYTES,
                output_paths=paths, max_output_file_bytes=limit, env=env)
            if result.returncode:
                raise ValueError('CPU preparation command failed')
            observed = result.observed_resources
            if (observed is None or not observed.rss_sample_complete or not observed.threads_sample_complete
                    or observed.peak_rss_bytes is None or observed.peak_threads is None):
                raise PreparationSamplingIncomplete('CPU preparation resource observation is incomplete')
            if base_sample:
                observations.append(asdict(observed))
            return result
        try:
            with tempfile.TemporaryDirectory(prefix='cpu-preparation-', dir=self.write_paths['temporary']) as temporary:
                video, audio = Path(temporary) / 'sample.mp4', Path(temporary) / 'sample.wav'
                presenter = bool(shape.presenter_clip_count)
                if not presenter:
                    command, graphic_paths = preparation_video_command(plan, shape, video)
                    measure_template_inputs(shape, video, duration, command, run)
                    run(command, (video, *graphic_paths))
                if plan.get('audio_mix_probe') == FILE_AUDIO_MIX_PROBE:
                    audio_mix_probe = self._measure_file_audio_mix(plan, shape, video, audio, run)
                else:
                    command = [plan['ffmpeg'], '-hide_banner', '-loglevel', 'error', '-y', '-filter_threads', '1', '-filter_complex_threads', '1']
                    graph = ''.join(f'sine=frequency={440 + index}:sample_rate={shape.sample_rate}:'
                        f'duration={duration}[a{index}];' for index in range(shape.audio_input_count))
                    graph += ''.join(f'[a{i}]' for i in range(shape.audio_input_count)) + f'amix=inputs={shape.audio_input_count}:normalize=0[a]'
                    command += ['-filter_complex', graph, '-map', '[a]', '-t', str(duration), '-ar', str(shape.sample_rate),
                        '-ac', str(shape.channels), '-threads', '1', '-c:a', 'pcm_f32le', str(audio)]
                    run(command, (audio,) if presenter else (video, audio))
                if presenter:
                    delivery_probe = measure_presenter_delivery(plan, shape, audio, run, max_bytes=limit)
                else:
                    command, delivery_paths = preparation_delivery_command(plan, shape, video, audio)
                    delivery = run(command, (video, audio, *graphic_paths, *delivery_paths))
                    delivery_probe = {'contract': 'montage-picture-audio-caption/v1',
                        'sha256': hashlib.sha256(delivery_paths[0].read_bytes()).hexdigest(),
                        'bytes': delivery_paths[0].stat().st_size,
                        'observed_resources': asdict(delivery.observed_resources)}
                    native_receipt = measure_native_inputs(shape, video, duration, self.settings, run)
                media = {}
                media_paths = (('audio', audio),) if presenter else (('video', video), ('audio', audio))
                for name, path in media_paths:
                    result = run([plan['ffprobe'], '-v', 'error', '-show_entries',
                        'format=duration:stream=codec_type,width,height,sample_rate,channels', '-of', 'json', str(path)])
                    payload = json.loads(result.stdout)
                    actual_duration = float(payload['format']['duration'])
                    if not math.isfinite(actual_duration) or abs(actual_duration - duration) > 1 / shape.frame_rate:
                        raise ValueError('CPU preparation output duration is invalid')
                    stream = next(item for item in payload['streams'] if item['codec_type'] == name)
                    if name == 'video' and (stream['width'], stream['height']) != (shape.width_px, shape.height_px):
                        raise ValueError('CPU preparation output dimensions changed')
                    if name == 'audio' and (int(stream['sample_rate']), stream['channels']) != (shape.sample_rate, shape.channels):
                        raise ValueError('CPU preparation audio shape changed')
                    media[name] = {'bytes': path.stat().st_size, 'duration_seconds': actual_duration,
                        'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
                if any(backend_identity(name, None, settings=self.settings) != identity for name, identity in plan['backends'].items()):
                    raise ValueError('CPU preparation backend changed during measurement')
                receipt = {'format_version': 1, 'plan_id': plan['id'], 'request_id': grant.request_id,
                    'generation': grant.generation, 'input_digest': grant.input_digest,
                    'device': plan['device'], 'backends': plan['backends'], 'shape': plan['shape'],
                    'policy': plan['policy'], 'probe_seconds': duration, 'media': media,
                    'elapsed_seconds': time.monotonic() - started, 'observed_resources': observations,
                    'delivery_probe': delivery_probe}
                if native_receipt is not None:
                    receipt['native_command'] = native_receipt
                if audio_mix_probe is not None:
                    receipt['audio_mix_probe'] = audio_mix_probe
            if cut_plan := plan.get('mp4_cut_probe'):
                check_dependencies = scheduler.capture_dependency_check(grant)
                def check():
                    check_dependencies()
                    if time.monotonic() >= deadline:
                        raise GrantedCommandTimeout('设备准备总时限已到，截取测量未完成')
                receipt['mp4_cut_probe'] = self._measure_mp4_cut(cut_plan, run, check)
            receipt_path = self.root / 'receipts' / f'{grant.request_id}-{grant.generation}.json'
            digest = _atomic_json(receipt_path, receipt)
            scheduler.complete_unit(grant, checkpoint_database_path=scheduler.database_path,
                checkpoint_write=lambda conn, current: 'device-resource-preparation:' + digest)
        except (GrantedCommandError, MediaExecutionError, ValueError, OSError, KeyError, StopIteration) as exc:
            # The broker preserves unknown child release by raising RecoveryBlocked,
            # which is deliberately not caught here. No profile is published on failure.
            reason = ('device_preparation_sampling_incomplete' if isinstance(exc, PreparationSamplingIncomplete)
                else 'device_preparation_failed')
            scheduler.fail_unit(grant, reason=reason, failure_write=lambda conn, current: None)

    def _measure_mp4_cut(self, plan, run, check):
        limits = Mp4CutLimits(**plan['limits'])
        tools = plan['tools']

        def check_tools():
            if any(_hash_file(tool['path']) != tool['sha256'] for tool in tools.values()):
                raise ValueError('截取样片测量期间媒体工具已变化')

        check()
        check_tools()
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix='cpu-preparation-cut-', dir=self.write_paths['temporary']) as temporary:
            work = Path(temporary)
            fixture = work / 'fixture.mp4'
            adapter = FfmpegAdapter(tools['ffmpeg']['path'], tools['ffprobe']['path'])
            seconds = limits.max_source_seconds
            # Like the base preparation, put the lavfi sources in one bounded
            # graph so each input cannot create its own automatic thread pool.
            graph = (f"testsrc2=size={limits.width}x{limits.height}:rate={plan['frame_rate']}:duration={seconds}[v];"
                     f"sine=frequency=523:sample_rate={plan['sample_rate']}:duration={seconds}[a]")
            command = [adapter.ffmpeg, '-v', 'error', '-filter_threads', '1', '-filter_complex_threads', '1',
                '-filter_complex', graph, '-map', '[v]', '-map', '[a]',
                '-c:v', 'libx264', '-threads:v', '1', '-preset', 'veryfast', '-pix_fmt', 'yuv420p',
                '-c:a', 'aac', '-threads:a', '1', '-ac', str(plan['channels']),
                '-fs', str(limits.max_source_bytes), '-movflags', '+faststart', str(fixture)]
            generated = run(command, (fixture,), env={}, base_sample=False)
            fixture_seconds = time.monotonic() - started
            source_bytes = fixture.stat().st_size
            if not 0 < source_bytes <= limits.max_source_bytes:
                raise ValueError('截取样片超出已封存字节数')
            check()
            with fixture.open('rb') as source:
                digest = hashlib.file_digest(source, 'sha256').hexdigest()
            check()

            def run_cut(argv, paths, *, env):
                # The fixture remains on disk alongside the measurement's
                # checked source copy and encoded output.
                return run(argv, (fixture, *paths), env=env, base_sample=False)

            start, end = plan['selection']
            measured = measure_mp4_cut(adapter, fixture, work, source_sha256=digest, source_bytes=source_bytes,
                start=start, duration=end - start, limits=limits, run=run_cut, check=check)
            evidence = measured['source']
            if (evidence['video_seconds'] != seconds or evidence['video_frames'] != seconds * plan['frame_rate']
                    or evidence['packets'] != limits.max_packets):
                raise ValueError('截取样片没有完成计划规定的全源帧、包和时长')
            check_tools()
            check()
        return {**measured, 'contract': plan['contract'], 'plan_digest': _digest(plan),
                'tools': tools, 'cpu_policy': plan['cpu_policy'], 'pipe_limit_bytes': plan['pipe_limit_bytes'],
                'sample_interval_seconds': plan['sample_interval_seconds'],
                'elapsed_seconds': time.monotonic() - started,
                'fixture': {'command': command, 'seconds': fixture_seconds,
                            'resources': asdict(generated.observed_resources)},
                # A returned granted command has verified its registered group
                # exit. Any uncertain release raises before reaching this receipt.
                'stages': {name: {**stage, 'group_released': True} for name, stage in measured['stages'].items()}}

    @staticmethod
    def _measure_file_audio_mix(plan, shape, video, audio, run):
        seconds = plan['probe_seconds']
        duration = str(seconds)
        count = shape.audio_input_count
        source = audio.with_name('mix-source.wav')
        ffmpeg = [plan['ffmpeg'], '-hide_banner', '-loglevel', 'error', '-y',
                  '-filter_threads', '1', '-filter_complex_threads', '1']
        run([*ffmpeg, '-f', 'lavfi', '-i',
            f'sine=frequency=440:sample_rate={shape.sample_rate}:duration={duration}',
            '-af', f'volume=1/{count}', '-ac', str(shape.channels),
            '-threads:a', '1', '-c:a', 'pcm_s16le', str(source)], (video, source))
        # Each -i starts an independent demuxer, even for this common synthetic
        # WAV. Pace all readers so periodic sampling sees them live together.
        rate = min(1, seconds / (4 * plan['policy']['sample_seconds']))
        inputs = ['-readrate', str(rate), '-protocol_whitelist', 'file,pipe',
                  '-threads', '1', '-i', str(source)] * count
        graph = ''.join(f'[{index}:a:0]' for index in range(count))
        graph += f'amix=inputs={count}:normalize=0:dropout_transition=0[a]'
        result = run([*ffmpeg, *inputs, '-filter_complex', graph, '-map', '[a]',
            '-t', duration, '-ar', str(shape.sample_rate), '-ac', str(shape.channels),
            '-threads:a', '1', '-c:a', 'pcm_f32le', str(audio)], (video, source, audio))
        source.unlink()
        return {'contract': FILE_AUDIO_MIX_PROBE, 'input_count': count,
                'observed_resources': asdict(result.observed_resources)}

    def _request(self, *, database_path, request_id, actor):
        with sqlite3.connect(Path(database_path).resolve().as_uri() + '?mode=ro', uri=True) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute('PRAGMA query_only=ON')
            row = connection.execute('SELECT * FROM device_work_requests WHERE id=?', (request_id,)).fetchone()
        if row is None:
            raise KeyError(request_id)
        if row['owner_type'] != OWNER_TYPE:
            raise PermissionError('Request is not a device preparation')
        plan = self._plan(row['owner_id'])
        if not self._can_access(plan, actor):
            raise PermissionError('Preparation result belongs to another member')
        return row, plan

    def status(self, *, database_path, request_id, actor):
        row, plan = self._request(database_path=database_path, request_id=request_id, actor=actor)
        result = {'id': row['id'], 'plan_id': plan['id'], 'state': row['state'], 'wait_reason': row['wait_reason']}
        if row['unit_key'] == 'cpu-prepare:v1':
            result['mp4_cut_measurement'] = self._mp4_cut_measurement_status(row, plan)
        if row['state'] == 'failed':
            result['failure_code'] = row['wait_reason'] or 'device_preparation_failed'
            if row['wait_reason'] == 'device_preparation_sampling_incomplete':
                result.update(failure_reason='本次准备未取得完整的资源采样，未启用新的资源档。',
                    repair_action='先核验并收束原准备，确认资源释放后重新准备相同规格。原失败记录保留。')
            else:
                result.update(failure_reason='本次设备准备未完成，未启用新的资源档。',
                    repair_action='读取并收束原准备请求，确认设备资源已释放后使用新的 request_id 重新准备。')
        return result

    def status_for_plan(self, *, database_path, plan_id, actor):
        if not self._can_access(self._plan(plan_id), actor):
            raise PermissionError('Preparation belongs to another member')
        with sqlite3.connect(Path(database_path).resolve().as_uri() + '?mode=ro', uri=True) as connection:
            connection.execute('PRAGMA query_only=ON')
            row = connection.execute('SELECT id FROM device_work_requests WHERE workspace_id=? '
                'AND owner_type=? AND owner_id=?', (actor.workspace_id, OWNER_TYPE, plan_id)).fetchone()
        return None if row is None else self.status(database_path=database_path, request_id=row[0], actor=actor)

    def _read_completed_receipt(self, row, plan):
        if row['state'] != 'done':
            raise DeviceProfileUnavailable('设备准备尚未取得完成回执；请读取原请求，不重复启动。')
        receipt_path = self.root / 'receipts' / f"{row['id']}-{row['last_grant_generation']}.json"
        raw = receipt_path.read_bytes()
        if row['checkpoint_ref'] != 'device-resource-preparation:' + hashlib.sha256(raw).hexdigest():
            raise DeviceProfileUnavailable('设备准备回执与许可检查点不匹配；保留原档供核查。')
        receipt = json.loads(raw)
        if ((row['workspace_id'], row['member_id'], row['unit_key']) != (plan['workspace_id'], plan['member_id'], self.unit_key)
                or row['owner_id'] != plan['id']
                or receipt['request_id'] != row['id'] or receipt['generation'] != row['last_grant_generation']
                or receipt['input_digest'] != row['input_digest'] or row['input_digest'] != plan['input_digest']
                or receipt['plan_id'] != plan['id'] or receipt['device'] != plan['device']
                or receipt['device'] != asdict(self.device)
                or receipt['backends'] != plan['backends'] or receipt['shape'] != plan['shape']
                or json.loads(row['resources_json']) != self._resources(plan)):
            raise DeviceProfileUnavailable('设备准备来源或设备已变化；保留原回执并重新准备。')
        return receipt

    def _completed_receipt(self, *, database_path, request_id, actor):
        row, plan = self._request(database_path=database_path, request_id=request_id, actor=actor)
        receipt = self._read_completed_receipt(row, plan)
        identities = {name: backend_identity(name, None, settings=self.settings) for name in plan['backends']}
        if identities != plan['backends']:
            raise DeviceProfileUnavailable('媒体工具已变化；需要重新准备对应能力，原记录保持。')
        return plan, receipt, identities, row['checkpoint_ref']

    @staticmethod
    def _archived_mp4_cut(plan, receipt):
        spec = plan.get('mp4_cut_probe', {})
        cut = receipt.get('mp4_cut_probe', {})
        stages = cut.get('stages') if isinstance(cut, dict) else None
        unavailable = '指定准备回执没有完整的三阶段 MP4 截取测量。'
        if (not isinstance(spec, dict) or not isinstance(stages, dict)
                or plan['shape'].get('measure_mp4_cut') is not True
                or spec.get('contract') != MP4_CUT_PROBE or cut.get('contract') != MP4_CUT_PROBE
                or spec.get('pipe_limit_bytes') != PREPARATION_PIPE_BYTES
                or cut.get('plan_digest') != _digest(spec)
                or any(cut.get(key) != spec.get(key)
                       for key in ('tools', 'limits', 'cpu_policy', 'pipe_limit_bytes', 'sample_interval_seconds'))
                or set(stages) != {'source_probe', 'encode', 'output_probe'}):
            raise DeviceProfileUnavailable(unavailable)
        for stage in stages.values():
            resources = stage.get('resources') if isinstance(stage, dict) else None
            if (not isinstance(resources, dict) or stage.get('group_released') is not True
                    or resources.get('rss_sample_complete') is not True
                    or resources.get('threads_sample_complete') is not True
                    or any(type(value) is not int or value <= 0 for value in
                           (resources.get('peak_rss_bytes'), resources.get('peak_threads')))):
                raise DeviceProfileUnavailable(unavailable)
        return spec, cut

    def _mp4_cut_measurement_status(self, row, plan):
        if (plan['shape'].get('measure_mp4_cut', False) is False and 'mp4_cut_probe' not in plan
                and row['input_digest'] == plan['input_digest']):
            return 'not_requested'
        if row['state'] != 'done':
            return 'unknown'
        try:
            self._archived_mp4_cut(plan, self._read_completed_receipt(row, plan))
        except (OSError, KeyError, TypeError, ValueError, DeviceProfileUnavailable):
            return 'unknown'
        return 'recorded'

    def read_mp4_cut_measurement(self, *, database_path, request_id, actor):
        plan, receipt, _, checkpoint = self._completed_receipt(
            database_path=database_path, request_id=request_id, actor=actor)
        spec, cut = self._archived_mp4_cut(plan, receipt)
        if any(_hash_file(tool['path']) != tool['sha256'] for tool in spec['tools'].values()):
            raise DeviceProfileUnavailable('截取测量绑定的 FFmpeg/FFprobe 已变化。')
        return {'request_id': request_id, 'generation': receipt['generation'], 'checkpoint': checkpoint,
                'measurement': cut, 'frame_rate': spec['frame_rate']}

    def finalize(self, *, database_path, request_id, actor):
        plan, receipt, identities, _ = self._completed_receipt(
            database_path=database_path, request_id=request_id, actor=actor)
        return self._publish(plan, receipt, identities)

    def _publish(self, plan, receipt, identities):
        shape, policy = CpuPreparationShape(**plan['shape']), CpuPreparationPolicy(**plan['policy'])
        original = self.bootstrap_budget(plan['id'])
        operation = self._render_operation(plan)
        bootstrap_render = getattr(original, operation)
        samples = receipt['observed_resources']
        if not samples or any(not item['rss_sample_complete'] or not item['threads_sample_complete'] for item in samples):
            raise DeviceProfileUnavailable('完整进程资源采样缺失；不能把未知值当作零。')
        if plan.get('audio_mix_probe') == FILE_AUDIO_MIX_PROBE:
            probe = receipt.get('audio_mix_probe', {})
            if (probe.get('contract') != FILE_AUDIO_MIX_PROBE
                    or probe.get('input_count') != shape.audio_input_count
                    or probe.get('observed_resources') not in samples):
                raise DeviceProfileUnavailable('多文件混音缺少同次准备的完整进程采样。')
        rss = min(bootstrap_render.additional_memory_bytes,
            math.ceil(max(item['peak_rss_bytes'] for item in samples) * policy.measured_margin))
        threads = min(bootstrap_render.max_process_threads,
            math.ceil(max(item['peak_threads'] for item in samples) * policy.measured_margin))
        if shape.presenter_clip_count:
            presenter = self._presenter_render_budget(plan, receipt, shape, policy, bootstrap_render, rss, threads)
            budget = replace(original, presenter_cpu_render=presenter,
                max_unit_input_bytes=max(original.max_unit_input_bytes, presenter.max_input_bytes))
            owned = {operation}
        else:
            budget = self._base_cpu_budget(plan, receipt, shape, policy, original, rss, threads)
            owned = {'cpu_render', 'cpu_audio'}
            # Old in-flight CPU plans may name this backend without measuring it.
            identities = {name: identity for name, identity in identities.items() if name != 'clip_preview'}
            if shape.native_command:
                owned.add('native_command')
        return self._publish_profile(plan, receipt, identities, budget, owned)

    @staticmethod
    def _presenter_render_budget(plan, receipt, shape, policy, bootstrap_render, rss, threads):
        delivery = receipt.get('delivery_probe', {})
        frames = round(plan['probe_seconds'] * 30)
        contract = plan.get('presenter_delivery_probe', LEGACY_PRESENTER_DELIVERY_CONTRACT)
        fixed_picture = contract == PRESENTER_DELIVERY_CONTRACT
        if (contract not in {PRESENTER_DELIVERY_CONTRACT, LEGACY_PRESENTER_DELIVERY_CONTRACT}
                or delivery.get('contract') != contract
                or delivery.get('clip_count') != shape.clip_count
                or delivery.get('presenter_clip_count') != shape.presenter_clip_count
                or delivery.get('frames') != frames
                or delivery.get('codec') != 'h264' or delivery.get('serial_codec') != ('rawvideo' if fixed_picture else 'ffv1')
                or delivery.get('audio_codec') != 'aac'
                or set(delivery.get('inputs', {})) != {'presenter', 'material'}
                or any(delivery['inputs'][kind].get('codec') != 'h264'
                       or delivery['inputs'][kind].get('frame_rate') != rate
                       for kind, rate in (('presenter', PRESENTER_SOURCE_FRAME_RATE), ('material', 30)))):
            raise DeviceProfileUnavailable('人物组合 CPU 样片缺少完整的解码、镜头或交付记录。')
        duration = max(shape.duration_seconds, frames / 30)
        if fixed_picture:
            from app.montage import y4m_picture_bytes
            picture_limit = y4m_picture_bytes(shape.width_px, shape.height_px, frames, shape.clip_count)
            picture_bytes, auxiliary_bytes = delivery.get('picture_bytes'), delivery.get('auxiliary_bytes')
            if (delivery.get('serial_picture_format') != Y4M_SERIAL_PICTURE_FORMAT
                    or bootstrap_render.serial_picture_format != Y4M_SERIAL_PICTURE_FORMAT
                    or type(picture_bytes) is not int or not 0 < picture_bytes <= picture_limit
                    or type(auxiliary_bytes) is not int or auxiliary_bytes <= 0
                    or picture_bytes + auxiliary_bytes != delivery.get('temporary_bytes')):
                raise DeviceProfileUnavailable('人物组合 CPU 样片的定长画面容量记录不完整。')
            # The probe repeats a synthetic subtitle bitmap. Reserve at least
            # one full-canvas RGBA raster per prepared shot for distinct real
            # captions. The renderer checks their actual on-disk size.
            caption_allowance = shape.clip_count * shape.width_px * shape.height_px * 4
            auxiliary_limit = max(caption_allowance, math.ceil(auxiliary_bytes * policy.measured_margin))
            mix_bytes = audio_mix_output_bounds(None, (), duration, normalize_voice_sources=False)['mix_output_bytes']
            temporary_bytes = picture_limit + mix_bytes + auxiliary_limit
        else:
            temporary_bytes = math.ceil((delivery['temporary_bytes'] + receipt['media']['audio']['bytes'])
                * policy.measured_margin)
        return replace(bootstrap_render, max_duration_seconds=duration,
            max_pixel_seconds=shape.width_px * shape.height_px * duration,
            max_input_bytes=shape.source_bytes,
            max_output_bytes=math.ceil(delivery['bytes'] * policy.measured_margin),
            max_timeout_seconds=math.ceil(receipt['elapsed_seconds'] * policy.measured_margin),
            additional_memory_bytes=rss, additional_disk_bytes=temporary_bytes,
            max_process_threads=threads)

    @staticmethod
    def _base_cpu_budget(plan, receipt, shape, policy, original, rss, threads):
        video_bytes = math.ceil(shape.width_px * shape.height_px * 4 * shape.frame_rate * shape.duration_seconds)
        # The CPU delivery contract rounds picture to whole 30fps frames; its
        # PCM master is also a later mix input. Prepare both sides of that clock.
        delivery_duration = max(shape.duration_seconds, round(Fraction(str(shape.duration_seconds)) * 30) / 30)
        # Admission declares the mix container allowance, even when this short
        # measured WAV happened to need a smaller header.
        container_bytes = max(PCM_CONTAINER_ALLOWANCE_BYTES, receipt['media']['audio']['bytes'] - math.ceil(
            shape.sample_rate * shape.channels * 4 * plan['probe_seconds']))
        audio_bytes = math.ceil(shape.sample_rate * shape.channels * 4 * delivery_duration) + container_bytes
        # Float PCM mix and normalized narration sources coexist on disk.
        # Each admitted input may span the full prepared source duration.
        normalization_bytes = shape.audio_input_count * (math.ceil(delivery_duration * 192000) + PCM_CONTAINER_ALLOWANCE_BYTES)
        audio_temporary_bytes = audio_bytes + normalization_bytes
        input_bytes = max(video_bytes + audio_bytes * shape.audio_input_count, shape.source_bytes or 0)
        output_bytes = video_bytes + audio_bytes
        timeout = max(receipt['elapsed_seconds'], receipt['elapsed_seconds'] * shape.duration_seconds / plan['probe_seconds']) * policy.measured_margin
        pixel_seconds = shape.width_px * shape.height_px * delivery_duration
        if shape.measure_mp4_cut:
            cut = receipt.get('mp4_cut_probe')
            if not isinstance(cut, dict):
                raise DeviceProfileUnavailable('MP4 截取准备回执缺少像素成本测量。')
            source_seconds = cut.get('source', {}).get('video_seconds')
            cut_duration = cut.get('output', {}).get('duration_seconds')
            if any(type(value) not in {int, float} or not math.isfinite(value) or value <= 0
                   for value in (source_seconds, cut_duration)):
                raise DeviceProfileUnavailable('MP4 截取准备回执的像素成本测量无效。')
            pixel_seconds = max(pixel_seconds, shape.width_px * shape.height_px
                * (2 * source_seconds + 2 * cut_duration))
        render = replace(original.cpu_render, max_duration_seconds=delivery_duration,
            max_pixel_seconds=pixel_seconds,
            max_input_bytes=input_bytes, max_output_bytes=output_bytes,
            max_timeout_seconds=timeout, additional_memory_bytes=rss, additional_disk_bytes=math.ceil(output_bytes * policy.measured_margin),
            max_process_threads=threads)
        if shape.template_count:
            raw_frames = math.ceil(shape.width_px*shape.height_px*4*30*delivery_duration)*shape.template_count
            render = replace(render, additional_disk_bytes=render.additional_disk_bytes+raw_frames)
        audio = CpuAudioBudget(shape.audio_input_count, max(audio_bytes * shape.audio_input_count, shape.source_bytes or 0), delivery_duration,
            delivery_duration, shape.sample_rate, shape.channels, audio_temporary_bytes, 1, timeout, rss, threads,
            policy.sample_seconds, rss, math.ceil(audio_temporary_bytes * policy.measured_margin))
        budget = replace(original, cpu_render=render, cpu_audio=audio,
            max_unit_input_bytes=max(original.max_unit_input_bytes, render.max_input_bytes))
        return extend_native_budget(shape, budget, receipt, plan, delivery_duration, original, policy)

    def _publish_profile(self, plan, receipt, identities, budget, owned, *, measurement_evidence=None):
        with _profile_lock(self.profile_path):
            old = _read(self.profile_path) if self.profile_path.exists() else None
            if old and old['profile_id'] == plan['id']:
                return load_device_resource_profile(self.profile_path, device=self.device,
                    backend_identities=lambda name, operation: backend_identity(name, operation, settings=self.settings))
            if (old['revision'] if old else None, _digest(old) if old else None) != (plan['expected_revision'], plan['expected_profile_digest']):
                raise DeviceProfileUnavailable('设备档已由另一次准备更新；本次回执已保留，不能覆盖更新版本。')
            if old and old['device'] != asdict(self.device):
                raise DeviceProfileUnavailable('原设备档属于另一设备；不能覆盖。')
            document = deepcopy(old) if old else {'format_version': 1, 'device': asdict(self.device), 'backends': {}, 'evidence': {}, 'budget': {}}
            document.update(profile_id=plan['id'], revision=(old['revision'] + 1 if old else 1))
            if plan.get('build_identity') is None:
                document.pop('build_identity', None)
            else:
                document['build_identity'] = plan['build_identity']
            prepared_budget = asdict(budget)
            # Only the prepared operation budgets and per-unit input capacity
            # change. Existing host policy is inherited before the probe itself;
            # no CPU sample calibrates unrelated declarations or host policy.
            for name, value in prepared_budget.items():
                if (name in owned or name == 'max_unit_input_bytes' or name not in document['budget']
                        or name == 'memory_policy' and document['budget'][name] is None):
                    document['budget'][name] = value
            document['backends'] = {**document.get('backends', {}), **identities}
            document['evidence'] = dict(document.get('evidence', {}))
            evidence_names = ('host', *sorted(owned))
            if measurement_evidence is not None and old is not None and 'host' in document['evidence']:
                old_host_budget = {key: value for key, value in old['budget'].items() if key not in PROFILE_OPERATION_NAMES}
                if old_host_budget == {key: value for key, value in document['budget'].items() if key not in PROFILE_OPERATION_NAMES}:
                    evidence_names = sorted(owned)
            for name in evidence_names:
                payload = ({key: value for key, value in document['budget'].items() if key not in PROFILE_OPERATION_NAMES}
                           if name == 'host' else document['budget'][name])
                if measurement_evidence is not None:
                    evidence = measurement_evidence(name, payload)
                else:
                    evidence = {'format_version': 1, 'device': asdict(self.device),
                        'backend_identity': None if name == 'host' else identities[name], 'budget_digest': _digest(payload),
                        'method': ('native-task-shell-preparation/v1' if name == 'native_command'
                            else receipt['delivery_probe']['contract'] if name == 'presenter_cpu_render'
                            else plan['policy']['id'] + ':synthetic-granted-cpu'),
                        'input_range': {'requested_unit': plan['shape'], 'sample_seconds': plan['probe_seconds'],
                            'scope': 'synthetic_cpu_only', 'policy': plan['policy'], 'host_observation': plan['host_observation'],
                            'host_policy_source': plan.get('host_policy_source')},
                        'observations': {'request_id': receipt['request_id'], 'permit_generation': receipt['generation'],
                            'input_digest': receipt['input_digest'], 'media': receipt['media'],
                            'elapsed_seconds': receipt['elapsed_seconds'], 'process_samples': receipt['observed_resources']}}
                    if name == 'native_command':
                        evidence['input_range']['scope'] = 'synthetic_native_task_shell'
                        evidence['observations']['native_command'] = receipt['native_command']
                    if name == 'presenter_cpu_render':
                        evidence['input_range']['scope'] = 'synthetic_presenter_h264_cpu'
                        evidence['observations']['delivery_probe'] = receipt['delivery_probe']
                    if name == 'cpu_audio' and 'audio_mix_probe' in receipt:
                        evidence['observations']['audio_mix_probe'] = receipt['audio_mix_probe']
                record_id = f"{plan['id']}_{name}"
                digest = _atomic_json(self.profile_path.parent / 'resource-profile-evidence' / f'{record_id}.json', evidence)
                document['evidence'][name] = {'record_id': record_id, 'sha256': digest}
            if old:
                _atomic_json(self.profile_path.parent / 'resource-profile-history' / f'{_digest(old)}.json', old)
            # Validate the exact candidate and evidence before replacing the active file.
            candidate = self.profile_path.with_name('.' + plan['id'] + '.candidate.json')
            try:
                _atomic_json(candidate, document)
                resolved = load_device_resource_profile(candidate, device=self.device,
                    backend_identities=lambda name, operation: backend_identity(name, operation, settings=self.settings))
                if measurement_evidence is not None and any(getattr(resolved.budget, name) is None for name in owned):
                    raise DeviceProfileUnavailable('本次测量的新能力身份无法核验，原资源档保持。')
                os.replace(candidate, self.profile_path)
                directory = os.open(self.profile_path.parent, os.O_RDONLY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            finally:
                if candidate.exists():
                    candidate.unlink()
        return load_device_resource_profile(self.profile_path, device=self.device,
            backend_identities=lambda name, operation: backend_identity(name, operation, settings=self.settings))
