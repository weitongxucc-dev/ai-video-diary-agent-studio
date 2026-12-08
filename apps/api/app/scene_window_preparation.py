"""Prepare exactly one pending H.264 scene request on the device scheduler."""
from dataclasses import asdict, dataclass, replace
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import threading
import time

import psutil

from app.creation_execution import CreationExecutionActor
from app.device_resource_configuration import backend_identity
from app.device_resource_preparation import (
    DeviceResourcePreparation, OWNER_TYPE, PreparationSamplingIncomplete,
    _atomic_json, _profile_lock, _profile_state, _read,
)
from app.device_resource_profile import (
    DeviceProfileUnavailable, _digest, host_budget_from_payload, load_device_resource_profile,
)
from app.device_resource_volumes import sample_write_volumes
from app.device_scheduler import RecoveryBlocked, SchedulePolicy, SubmissionIntent, VerifiedWork
from app.granted_subprocess import GrantedCommandError, GrantedCommandTimeout, run_granted_command
from app.host_memory import sample_host_memory
from app.host_resource_probes import SCENE_PREPARATION_UNIT, SceneWindowBudget, scene_resources_digest
from app.material_probe import MaterialProbeFacts
from app.material_scene import (
    SCENE_MAX_SAMPLED_FRAMES, SCENE_MAX_WIDTH, SCENE_SAMPLE_FPS,
    SCENE_STDERR_LIMIT_BYTES, SCENE_STDOUT_LIMIT_BYTES, SCENE_TIMEOUT_SECONDS,
    parse_scene_showinfo, scene_command,
)


METHOD = 'registered-h264-scene-window/v1'
CHECKPOINT = 'scene-window-preparation:'
SAMPLE_SECONDS = .02
MEMORY_FRACTION = .5
MEASURED_MARGIN = 2


@dataclass(frozen=True)
class SceneWindowPreparationShape:
    scene_request_id: str

    def __post_init__(self):
        if not isinstance(self.scene_request_id, str) or not re.fullmatch(r'[0-9a-f]{32}', self.scene_request_id):
            raise ValueError('请选择已有的场景窗请求进行准备')


class SceneWindowPreparation(DeviceResourcePreparation):
    def __init__(self, *, repository, **kwargs):
        super().__init__(**kwargs)
        self.repository = repository
        self.root = self.root / 'scene-window'
        self.cancel = threading.Event()

    def request_stop(self):
        self.cancel.set()

    def _shape_payload(self, shape):
        return asdict(shape)

    def _backend(self, name='scene_window', operation=None):
        return backend_identity(name, operation, settings=self.settings)

    def _load(self, path=None):
        return load_device_resource_profile(path or self.profile_path, device=self.device,
                                            backend_identities=self._backend)

    def _target(self, conn, request_id, actor):
        row = conn.execute("""SELECT owner_id, input_digest, unit_key, resources_json, state, member_id
                            FROM device_work_requests
                            WHERE id=? AND workspace_id=? AND owner_type='material_asset'""",
                           (request_id, actor.workspace_id)).fetchone()
        if row is None or row[5] is not None or not row[2].startswith('scene-window:v1:'):
            raise PermissionError('当前工作区未找到原场景窗请求')
        asset_id, source_sha256, unit_key, resource_json, state, _ = row
        candidate = self.repository.scene_records.material_scene_candidate(
            actor.workspace_id, asset_id, source_sha256, unit_key, conn)
        if state not in {'waiting', 'blocked'} or candidate is None:
            raise ValueError('原场景窗或媒体检查点已变化')
        asset = self.repository.get_asset(actor.workspace_id, asset_id, connection=conn)
        if (asset.owner_user_id != (actor.user_id or actor.member_id)
                or asset.use_state != 'available' or asset.review_status == 'rejected'):
            raise PermissionError('当前成员没有为该原片准备场景窗的权限')
        if candidate.video_codec != 'h264' or Path(candidate.file_path).suffix.lower() != '.mp4':
            raise ValueError('场景窗准备需要 H.264 MP4，请选择符合格式的素材。')
        if candidate.source_frame_rate_fps is None:
            raise ValueError('原探测未核实固定帧率。请改用平均帧率与标称帧率一致的 H.264 MP4。')
        if (candidate.window.scan_start_seconds != 0
                or candidate.window.scan_seconds != candidate.duration_seconds):
            raise ValueError('原片超出本次单窗口准备范围，请选择能在一个窗口内完整扫描的素材。')
        probe = conn.execute("""SELECT result_json FROM material_analysis_checkpoints
                              WHERE workspace_id=? AND asset_id=? AND source_sha256=?
                              AND provisional_revision=? AND result_ref=? AND unit_key LIKE 'probe-meta:v%:%'""",
                             (actor.workspace_id, asset_id, source_sha256,
                              candidate.provisional_revision, candidate.probe_result_ref)).fetchone()
        if not probe or 'mp4' not in MaterialProbeFacts.from_checkpoint_json(probe[0]).format_name.split(','):
            raise ValueError('原探测未核实 MP4 媒体容器')
        resources = {
            'kind': 'material_scene_window', 'size_bytes': candidate.size_bytes,
            'source_codec': candidate.video_codec, 'source_width_px': candidate.video_width_px,
            'source_height_px': candidate.video_height_px,
            'source_frame_rate_fps': candidate.source_frame_rate_fps,
            'scan_seconds': candidate.window.scan_seconds, 'output_sample_fps': SCENE_SAMPLE_FPS,
            'output_max_width_px': SCENE_MAX_WIDTH, 'output_max_frames': SCENE_MAX_SAMPLED_FRAMES,
            'ffmpeg_threads': 1, 'timeout_seconds': SCENE_TIMEOUT_SECONDS,
        }
        if json.loads(resource_json) != resources:
            raise ValueError('原场景窗的资源声明与当前检查点不一致')
        return candidate, resources

    def _prepare_new(self, shape, actor, *, plan_id, request_binding):
        with self.repository._connect() as conn:
            candidate, resources = self._target(conn, shape.scene_request_id, actor)
        with _profile_lock(self.profile_path):
            profile = self._load()
            profile_state = _profile_state(self.profile_path)
        budget = profile.budget
        if candidate.size_bytes > budget.max_unit_input_bytes:
            raise DeviceProfileUnavailable('原片超过当前整份输入字节上限')
        if budget.scene_window is not None and budget.scene_window.bound_request_id is None:
            raise DeviceProfileUnavailable('设备已有有效的非单次场景窗准备档')
        memory = sample_host_memory()
        if memory.pressure != 'normal' or memory.available_bytes is None:
            raise DeviceProfileUnavailable('当前内存压力未满足场景窗测量条件')
        memory_limit = math.floor((memory.available_bytes - budget.min_available_memory_bytes) * MEMORY_FRACTION)
        if memory_limit <= 0:
            raise DeviceProfileUnavailable('当前内存余量不足，未开始场景窗测量')
        disk_limit = candidate.size_bytes + SCENE_STDOUT_LIMIT_BYTES + SCENE_STDERR_LIMIT_BYTES
        disks = sample_write_volumes(self.write_paths, {'database': 0, 'output': 0, 'temporary': disk_limit},
                                    reserve_bytes=budget.min_free_disk_bytes, verify_writable=True)
        if not all(item['passed'] for item in disks.values()):
            raise DeviceProfileUnavailable('临时卷没有足够空间保存场景窗测量副本')
        identity = self._backend()
        ffmpeg = shutil.which('ffmpeg')
        if not ffmpeg or not identity:
            raise DeviceProfileUnavailable('场景窗媒体工具身份不可核验')
        scene = SceneWindowBudget(
            allowed_source_codecs=('h264',), max_source_bytes=candidate.size_bytes,
            max_source_width_px=candidate.video_width_px, max_source_height_px=candidate.video_height_px,
            max_source_frame_rate_fps=candidate.source_frame_rate_fps, max_scan_seconds=candidate.window.scan_seconds,
            max_output_sample_fps=SCENE_SAMPLE_FPS, max_output_width_px=SCENE_MAX_WIDTH,
            max_output_frames=SCENE_MAX_SAMPLED_FRAMES, max_threads=1, max_timeout_seconds=SCENE_TIMEOUT_SECONDS,
            max_process_rss_bytes=memory_limit, max_process_threads=(psutil.cpu_count() or 1) + 2,
            runtime_sample_seconds=SAMPLE_SECONDS, additional_memory_bytes=memory_limit,
            additional_disk_bytes=disk_limit, bootstrap_plan_id=plan_id,
            bound_resources_digest=scene_resources_digest(resources),
        )
        bootstrap = replace(budget, scene_window=scene)
        plan = {'id': plan_id, 'request_binding': request_binding, 'shape': asdict(shape),
                'workspace_id': actor.workspace_id, 'member_id': actor.member_id,
                'actor_identity': actor.identity_payload(), 'device': asdict(self.device),
                'expected_revision': profile_state[0], 'expected_profile_digest': profile_state[1],
                'write_paths': self.write_paths, 'candidate': asdict(candidate), 'resources': resources,
                'bootstrap_budget': asdict(bootstrap), 'backend': identity, 'ffmpeg': ffmpeg,
                'host_available_memory_bytes': memory.available_bytes, 'method': METHOD}
        plan['input_digest'] = _digest(plan)
        _atomic_json(self._plan_path(plan_id), plan)
        return plan_id, bootstrap

    def bootstrap_budget(self, plan_id):
        return host_budget_from_payload(self._plan(plan_id)['bootstrap_budget'])

    def intent(self, plan_id, actor):
        plan = self._plan(plan_id)
        if not self._can_access(plan, actor):
            raise PermissionError('场景窗准备属于另一成员')
        return SubmissionIntent(plan['workspace_id'], OWNER_TYPE, plan_id, plan['input_digest'],
                                SCENE_PREPARATION_UNIT, SchedulePolicy())

    def verify_submission(self, intent, actor):
        plan = self._plan(intent.owner_id)
        if intent != self.intent(plan['id'], actor):
            raise PermissionError('场景窗准备并非原封存计划')
        with self.repository._connect() as conn:
            self._verify_target(plan, actor, conn)
        return VerifiedWork(plan['workspace_id'], OWNER_TYPE, plan['id'], plan['input_digest'],
                            SCENE_PREPARATION_UNIT, plan['member_id'], 'normal_make', plan['resources'])

    def scene_request_for_preparation(self, row):
        """Read the sealed target of one persisted preparation queue entry."""
        plan = self._plan(row['owner_id'])
        if (row['owner_id'], row['workspace_id'], row['member_id'], row['input_digest']) != (
                plan['id'], plan['workspace_id'], plan['member_id'], plan['input_digest']):
            raise ValueError('场景窗准备与原计划不一致')
        return SceneWindowPreparationShape(**plan['shape']).scene_request_id

    def _verify_target(self, plan, actor, conn):
        if not self._can_access(plan, actor):
            raise PermissionError('原场景窗准备权限已变化')
        candidate, resources = self._target(conn, plan['shape']['scene_request_id'], actor)
        if (asdict(candidate) != plan['candidate'] or resources != plan['resources']
                or plan['device'] != asdict(self.device) or plan['write_paths'] != self.write_paths
                or _profile_state(self.profile_path) != (plan['expected_revision'], plan['expected_profile_digest'])
                or shutil.which('ffmpeg') != plan['ffmpeg'] or self._backend() != plan['backend']):
            raise ValueError('场景窗输入、设备、工具或资源档已变化')
        return candidate

    def check_current(self, request, conn):
        try:
            plan = self._plan(request.owner_id)
            if (request.workspace_id, request.member_id, request.owner_type, request.unit_key, request.input_digest,
                    request.resources) != (plan['workspace_id'], plan['member_id'], OWNER_TYPE,
                                            SCENE_PREPARATION_UNIT, plan['input_digest'], plan['resources']):
                return 'stale'
            actor = CreationExecutionActor.from_event(plan['workspace_id'], plan['actor_identity'])
            self._verify_target(plan, actor, conn)
            return 'ready'
        except PermissionError:
            return 'unauthorized'
        except (KeyError, ValueError):
            return 'stale'
        except OSError:
            return 'dependency'

    def capture_local(self, request, conn):
        return None

    def check_local(self, request, conn, observed):
        return self.check_current(request, conn)

    @staticmethod
    def _copy(candidate, target, check):
        source_path = Path(candidate.file_path)
        digest = hashlib.sha256()
        with os.fdopen(os.open(source_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as source, \
                target.open('xb') as output:
            before = os.fstat(source.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_size != candidate.size_bytes:
                raise ValueError('原片与封存尺寸不一致')
            remaining = candidate.size_bytes
            while remaining:
                check()
                chunk = source.read(min(remaining, 1024 * 1024))
                if not chunk:
                    raise ValueError('原片长度已变化')
                digest.update(chunk)
                output.write(chunk)
                remaining -= len(chunk)
            if source.read(1) or digest.hexdigest() != candidate.source_sha256:
                raise ValueError('原片摘要已变化')
        check()

    def execute(self, grant, scheduler):
        plan = self._plan(grant.owner_id)
        deadline = time.monotonic() + SCENE_TIMEOUT_SECONDS
        try:
            check_dependencies = scheduler.capture_dependency_check(grant)

            def check():
                check_dependencies()
                if self.cancel.is_set() or time.monotonic() >= deadline:
                    raise GrantedCommandTimeout('场景窗准备已停止或超过期限')

            with self.repository._connect() as conn:
                actor = CreationExecutionActor.from_event(plan['workspace_id'], plan['actor_identity'])
                candidate = self._verify_target(plan, actor, conn)
            with tempfile.TemporaryDirectory(prefix='scene-window-', dir=self.write_paths['temporary']) as directory:
                fixture = Path(directory) / 'source.mp4'
                self._copy(candidate, fixture, check)
                measured = run_granted_command(scheduler, grant,
                    scene_command(plan['ffmpeg'], str(fixture), candidate.video_stream_index, candidate.window),
                    timeout_seconds=deadline - time.monotonic(),
                    max_stdout_bytes=SCENE_STDOUT_LIMIT_BYTES, max_stderr_bytes=SCENE_STDERR_LIMIT_BYTES,
                    cancel_event=self.cancel)
                if measured.returncode != 0:
                    raise ValueError('场景窗测量命令失败')
                facts = parse_scene_showinfo(measured.stderr, candidate.window)
                sample = measured.observed_resources
                if (sample is None or not sample.rss_sample_complete or not sample.threads_sample_complete
                        or not sample.peak_rss_bytes or not sample.peak_threads):
                    raise PreparationSamplingIncomplete('场景窗测量未取得完整进程采样')
                check()
                staged_bytes = fixture.stat().st_size
            receipt = {'request_id': grant.request_id, 'generation': grant.generation, 'plan_id': plan['id'],
                       'input_digest': grant.input_digest, 'method': METHOD, 'backend': plan['backend'],
                       'scene_request_id': plan['shape']['scene_request_id'], 'source_sha256': candidate.source_sha256,
                       'probe_result_ref': candidate.probe_result_ref, 'resources': plan['resources'],
                       'scene': json.loads(facts.checkpoint_json()), 'staged_bytes': staged_bytes,
                       'stdout_bytes': len(measured.stdout), 'stderr_bytes': len(measured.stderr),
                       'elapsed_seconds': SCENE_TIMEOUT_SECONDS - (deadline - time.monotonic()),
                       'sample': asdict(sample)}
            digest = _atomic_json(self.root / 'receipts' / f'{grant.request_id}-{grant.generation}.json', receipt)
        except RecoveryBlocked:
            raise
        except (GrantedCommandError, ValueError, OSError, KeyError) as exc:
            scheduler.fail_unit(grant, reason=('device_preparation_sampling_incomplete'
                if isinstance(exc, PreparationSamplingIncomplete) else 'device_preparation_failed'),
                failure_write=lambda conn, current: None)
            return
        scheduler.complete_unit(grant, checkpoint_database_path=scheduler.database_path,
                                checkpoint_write=lambda conn, current: CHECKPOINT + digest)

    def finalize(self, *, database_path, request_id, actor):
        row, plan = self._request(database_path=database_path, request_id=request_id, actor=actor)
        if (row['state'] != 'done' or row['unit_key'] != SCENE_PREPARATION_UNIT
                or row['input_digest'] != plan['input_digest'] or json.loads(row['resources_json']) != plan['resources']):
            raise DeviceProfileUnavailable('场景窗准备尚无匹配的完成回执')
        raw = (self.root / 'receipts' / f"{request_id}-{row['last_grant_generation']}.json").read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        receipt = json.loads(raw)
        if (row['checkpoint_ref'] != CHECKPOINT + digest
                or (receipt['request_id'], receipt['generation'], receipt['plan_id'], receipt['input_digest'],
                    receipt['backend'], receipt['source_sha256'], receipt['resources'], receipt['scene_request_id'])
                != (request_id, row['last_grant_generation'], plan['id'], plan['input_digest'], plan['backend'],
                    plan['candidate']['source_sha256'], plan['resources'], plan['shape']['scene_request_id'])):
            raise DeviceProfileUnavailable('场景窗准备回执与许可检查点不匹配')
        sample = receipt['sample']
        if (not sample['rss_sample_complete'] or not sample['threads_sample_complete']
                or not sample['peak_rss_bytes'] or not sample['peak_threads']):
            raise DeviceProfileUnavailable('场景窗准备回执缺少完整资源观察')
        bootstrap = self.bootstrap_budget(plan['id']).scene_window
        rss = min(bootstrap.max_process_rss_bytes, sample['peak_rss_bytes'] * MEASURED_MARGIN)
        threads = min(bootstrap.max_process_threads, sample['peak_threads'] * MEASURED_MARGIN)
        prepared = replace(bootstrap, bootstrap_plan_id=None, bound_request_id=receipt['scene_request_id'],
                           max_process_rss_bytes=rss, max_process_threads=threads, additional_memory_bytes=rss)
        with _profile_lock(self.profile_path):
            document = _read(self.profile_path)
            if document['profile_id'] == plan['id']:
                return self._load()
            with self.repository._connect() as conn:
                self._verify_target(plan, actor, conn)
            _atomic_json(self.profile_path.parent / 'resource-profile-history' / f'{_digest(document)}.json', document)
            document.update(profile_id=plan['id'], revision=document['revision'] + 1)
            document['budget']['scene_window'] = asdict(prepared)
            document['backends']['scene_window'] = plan['backend']
            evidence = {'format_version': 1, 'device': plan['device'], 'backend_identity': plan['backend'],
                        'budget_digest': _digest(asdict(prepared)), 'method': METHOD,
                        'input_range': {'scope': 'one_persisted_scene_request', 'request_id': receipt['scene_request_id'],
                                        'source_sha256': receipt['source_sha256'], 'receipt_sha256': digest,
                                        'measured_margin': MEASURED_MARGIN, 'sample_interval_seconds': SAMPLE_SECONDS,
                                        'host_available_memory_bytes': plan['host_available_memory_bytes']},
                        'observations': receipt}
            record_id = plan['id'] + '_scene_window'
            evidence_digest = _atomic_json(self.profile_path.parent / 'resource-profile-evidence' /
                                          f'{record_id}.json', evidence)
            document['evidence']['scene_window'] = {'record_id': record_id, 'sha256': evidence_digest}
            candidate_path = self.profile_path.with_name('.' + plan['id'] + '.candidate.json')
            try:
                _atomic_json(candidate_path, document)
                self._load(candidate_path)
                with self.repository._connect() as conn:
                    conn.execute('BEGIN IMMEDIATE')
                    self._verify_target(plan, actor, conn)
                    _atomic_json(self.profile_path, document)
            finally:
                candidate_path.unlink(missing_ok=True)
        return self._load()
