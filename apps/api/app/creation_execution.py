"""Workspace-bound continuation of an explicitly started CreationTask."""

from __future__ import annotations

from app.lipsync_models import planned_lipsync_model_id
from app.creation.task_input_reads import creation_task_from_payload
from app.media.video_track_picture import render_overlay_count, render_picture_count
import hashlib
import json
import logging
import math
import os
import sqlite3
import threading
import time
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from app.canvas import canvas_size
from app.graphic_overlays import validate_overlays
from app.device_scheduler import DeviceScheduler, Grant, RecoveryBlocked, SchedulePolicy, SubmissionIntent, VerifiedRetry, VerifiedWork, WorkRequest
from app.host_resource_probes import (HostResourceRefusal, MontageBudget, NarrationBudget, PresenterBudget,
    Y4M_SERIAL_PICTURE_FORMAT, admit_resource, audio_resource_refusal, is_accelerated_export, presenter_render_total_timeout,
    sample_host_capacity)
from app.media_encoder import DIRECT_EXPORT, probe_export_hardware
from app.montage import creation_task_montage_plan_from_payload, creation_task_montage_plan_to_payload, probe_original_video_copy
from app.creation.presenter_selection import planned_presenter_sections
from app.avatar_lipsync import _authorization_failure, avatar_lipsync_cache_key
from app.creation.plan_contracts import CreationPlan
from app.creation.contracts import CreationTask
from app.creation.script_contracts import CreationTaskScript
from app.creation.contracts import (JobRun, TaskEvent)
from app.repository import reset_workspace_context, set_workspace_context
from app.creation.execution_budget import narration_limits, narration_remaining, finite_unit_limit, exhausted
from app.task_runtime import JobContext, JobFailure, JobResult, TaskRuntime
from app.task_audio import is_silent_source_render


KIND = "creation_task_execution"
PERSON_EDIT_KIND = "creation_task_person_edit"
NARRATION_EDIT_KIND = "creation_task_narration_edit"
STAGES = ("narration", "montage_plan", "render")
DEVICE_STAGES = ("narration", "person_render", "montage_plan", "render")
DEVICE_OWNER_TYPE = "creation_job"
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CreationExecutionActor:
    workspace_id: str
    member_id: str
    device_id: str | None = None
    user_id: str | None = None

    def __post_init__(self) -> None:
        if self.device_id is not None or self.user_id is not None:
            if (not self.device_id or not self.user_id
                    or str(UUID(self.device_id)) != self.device_id
                    or str(UUID(self.user_id)) != self.user_id
                    or str(UUID(self.workspace_id)) != self.workspace_id
                    or self.member_id != f"account:{self.device_id}:{self.user_id}"):
                raise ValueError("账号许可身份元组不完整或不一致")

    @classmethod
    def account(cls, workspace_id: str, device_id: str, user_id: str):
        return cls(workspace_id, f"account:{device_id}:{user_id}", device_id, user_id)

    def identity_payload(self) -> dict[str, str]:
        payload = {"member_id": self.member_id}
        if self.device_id is not None:
            payload.update(identity_kind="account", device_id=self.device_id, user_id=self.user_id)
        return payload

    @classmethod
    def from_event(cls, workspace_id: str, payload: dict):
        member_id = payload.get("member_id")
        if not isinstance(member_id, str) or not member_id:
            raise ValueError("制作作业缺少持久成员身份")
        if payload.get("identity_kind") == "account":
            original = cls.account(workspace_id, payload["device_id"], payload["user_id"])
            if original.member_id != member_id:
                raise ValueError("制作作业账号归属不一致")
            return original
        if (payload.get("identity_kind") is not None or member_id.startswith("account:")
                or payload.get("device_id") is not None or payload.get("user_id") is not None):
            raise ValueError("制作作业身份类型无法复核")
        return cls(workspace_id, member_id)


def _verify_edit_origin(job, task, event, actor, source_verifier, *, connection):
    if job.kind not in {PERSON_EDIT_KIND, NARRATION_EDIT_KIND}:
        return
    source = event.get('source')
    original = CreationExecutionActor.from_event(job.workspace_id, event)
    if (not isinstance(source, dict) or source_verifier is None
            or task.id != job.task_id or task.workspace_id != job.workspace_id
            or actor != original or actor.workspace_id != job.workspace_id
            or source.get('workspace_id') != job.workspace_id
            or source.get('task_id') != job.task_id
            or source.get('member_id') != (actor.user_id or actor.member_id)
            or source.get('actor_identity') != actor.identity_payload()):
        raise PermissionError('人物或配音编辑缺少可复验的原来源，禁止新执行或发布')
    source_verifier(source, actor, connection=connection)


@dataclass(frozen=True)
class CreationStageGrantContext:
    scheduler: DeviceScheduler
    grant: Grant
    deadline_monotonic: float
    max_output_bytes: int
    threads: int
    cancel_event: threading.Event | None = None
    started_monotonic: float = field(default_factory=time.monotonic)
    resource_purpose: str | None = None
    # Replaced views of this grant share one audio allowance; video wall time is separate.
    _audio_active_seconds: list[float] = field(default_factory=lambda: [0.0], repr=False, compare=False)
    narration_output_usage: list[int | None] | None = field(default=None, repr=False, compare=False)
    narration_reference_usage: list[int | None] | None = field(default=None, repr=False, compare=False)

    @property
    def command_deadline_monotonic(self) -> float:
        return self.deadline_monotonic

    def check_execution_limits(self) -> None:
        from app.granted_subprocess import GrantedCommandCancelled, GrantedCommandTimeout
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise GrantedCommandCancelled("制作阶段已取消")
        if time.monotonic() >= self.command_deadline_monotonic:
            raise GrantedCommandTimeout("制作阶段总时限已到")

    def check(self) -> None:
        self.check_execution_limits()
        self.scheduler.assert_grant(self.grant)

    def task_authorization_verdict(self, actor, task_id):
        owner = self.scheduler.owners
        if hasattr(owner, "registrations"):
            owner = owner.registrations[DEVICE_OWNER_TYPE].owner
        authorizations = owner.task_authorizations
        if authorizations is None:
            return None  # An explicitly configured diagnostic owner keeps its live verifier.
        job = owner.repository.job_records.get_job_run(self.grant.workspace_id,self.grant.owner_id)
        if job.task_id != task_id or actor.workspace_id != self.grant.workspace_id:
            return "unauthorized"
        operation = ("render" if self.grant.unit_key.startswith("render:") else
                     "narration" if self.grant.unit_key.startswith("narration:") else "task_media")
        return authorizations.verdict(actor,task_id,operation,check_scope=False)

    def run(self, command, *, env=None, output_paths=(), output_bytes=None):
        from app.granted_subprocess import run_granted_command, GrantedCommandOutputLimit, GrantedCommandTimeout
        self.check()
        limit = self.max_output_bytes if output_bytes is None else output_bytes
        if self.narration_output_usage is not None:
            if self.narration_output_usage[0] is None:
                raise RecoveryBlocked('配音临时产物消耗不可读取，不能按零继续')
            limit = min(limit, self.max_output_bytes - self.narration_output_usage[0])
            if limit <= 0:
                raise GrantedCommandOutputLimit('配音父阶段剩余输出额度已耗尽')
        try:
            deadline = self.command_deadline_monotonic
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise GrantedCommandTimeout("制作阶段总时限已到")
            return run_granted_command(
                self.scheduler, self.grant, command,
                timeout_seconds=remaining, deadline_monotonic=deadline,
                max_stdout_bytes=65536, max_stderr_bytes=65536, cancel_event=self.cancel_event,
                env=env, output_paths=output_paths, max_output_file_bytes=limit,
                resource_purpose=self.resource_purpose)
        finally:
            if self.narration_output_usage is not None and self.narration_output_usage[0] is not None:
                for path in output_paths:
                    try:
                        self.narration_output_usage[0] += Path(path).stat().st_size
                    except FileNotFoundError:
                        continue  # The worker's bounded temporary/final rename may remove either path.
                    except OSError:
                        self.narration_output_usage[0] = None
                        break

    def run_pcm_assembly(self, resources):
        """Run one original unit and charge only its verified append receipt."""
        import sys
        from app.creation.narration_pcm import read_receipt
        from app.granted_subprocess import run_granted_command
        baseline = resources['pcm_assembly']
        unit_id = f'{self.grant.request_id}:{self.grant.generation}'
        manifest = {'version': 1, 'operation': 'append', 'unit_id': unit_id,
            'job_id': self.grant.owner_id, 'source_digest': resources['merge_source_digest'],
            **baseline, 'expected_file_identity': baseline['file_identity'],
            'sources': resources['pcm_sources'], 'final': resources['merge_final'],
            'max_input_count': resources['input_count']}
        manifest.pop('file_identity')
        manifest.pop('header_bytes_allowance')
        work = Path(baseline['work_path'])
        try:
            work.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            receipt_path = Path(baseline['receipt_path'])
            seal_path = Path(str(work)+'.sealed.json')
            original_receipt = receipt_path if receipt_path.exists() else seal_path if seal_path.exists() else None
            if original_receipt is not None:
                receipt = read_receipt(original_receipt,unit_id=unit_id,job_id=self.grant.owner_id,
                    source_digest=resources['merge_source_digest'],baseline=baseline,
                    sources=resources['pcm_sources'],final=resources['merge_final'])
                self.narration_output_usage[0] += receipt['generated_bytes']
                return receipt
            manifest_path = Path(baseline['receipt_path'] + '.manifest.json')
            if manifest_path.exists():
                raise RecoveryBlocked('原PCM单元已有开始文件且没有成功回执，须先对账')
            with manifest_path.open('x') as stream:
                json.dump(manifest, stream, sort_keys=True)
            self.check()
            completed = run_granted_command(self.scheduler,self.grant,
                ([sys.executable] if getattr(sys,'frozen',False) else
                    [sys.executable,str(Path(__file__).resolve().parents[1]/'server.py')]) +
                    ['--pcm-assembly-worker','--manifest',str(manifest_path)],
                timeout_seconds=self.deadline_monotonic-time.monotonic(),
                max_stdout_bytes=16384,max_stderr_bytes=16384,cancel_event=self.cancel_event,
                output_paths=(work,receipt_path,seal_path),
                max_output_file_bytes=baseline['absolute_max_output_bytes'],resource_purpose='task_audio')
            if completed.returncode:
                raise RecoveryBlocked('原PCM追加未成功，须按原单元回执核对实际消耗')
            receipt = read_receipt(receipt_path if receipt_path.exists() else seal_path,
                unit_id=unit_id,job_id=self.grant.owner_id,
                source_digest=resources['merge_source_digest'],baseline=baseline,
                sources=resources['pcm_sources'],final=resources['merge_final'])
            self.narration_output_usage[0] += receipt['generated_bytes']
            return receipt
        except Exception:
            self.narration_output_usage[0] = None
            raise


@dataclass(frozen=True)
class CpuRenderGrantContext(CreationStageGrantContext):
    picture_timeout_seconds: float | None = None

    @property
    def command_deadline_monotonic(self) -> float:
        if self.picture_timeout_seconds is None or self.resource_purpose == "audio_mix":
            return self.deadline_monotonic
        # Only actual time charged to the independently bounded audio phase
        # can extend the picture clock. Unused audio time is never transferable.
        return min(self.deadline_monotonic,
            self.started_monotonic + self.picture_timeout_seconds + self._audio_active_seconds[0])


@dataclass(frozen=True)
class CpuRenderLimits:
    max_output_bytes: int
    threads: int
    timeout_seconds: float
    serial_picture_format: str | None = None

    def __post_init__(self) -> None:
        if (type(self.max_output_bytes) is not int or self.max_output_bytes <= 0
                or type(self.threads) is not int or self.threads <= 0
                or type(self.timeout_seconds) not in {int, float}
                or not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0):
            raise ValueError("CPU 成片必须显式配置正数输出、线程和总时限")


def presenter_inputs(repository, task, script, plan, models):
    """Compatibility list for existing person/render consumers."""
    if not plan.presenter_share_target:
        return []
    return list(iter_presenter_inputs(repository, task, script, plan, models))


def iter_presenter_inputs(repository, task, script, plan, models, *, connection=None):
    if not plan.presenter_share_target:
        return
    with repository.execution_inputs.creation_execution_read(connection) as conn:
        header, _ = repository.script_records.read_execution_script_metadata(conn, task.workspace_id, script.id)
        yield from _presenter_inputs_in_snapshot(repository, task, header, plan, models, connection=conn)


def _presenter_inputs_in_snapshot(repository, task, script, plan, models, *, connection):
    if not plan.presenter_share_target:
        return
    if plan.selected_voice is None or plan.lipsync_quality not in models:
        raise ValueError("人物模型或授权人物版本不可用")
    timings = []
    for section, segment in repository.section_inputs.iter_creation_narration_sections(task, script, connection=connection):
        if segment is None or segment.status != 'ready' or not segment.duration_seconds:
            raise ValueError("人物制作缺少当前文案的可用配音分段")
        timings.append((section.id, segment.duration_seconds))
    selected = planned_presenter_sections(plan, script, timings)
    if plan.selected_person is None:
        raise ValueError("请单独选择人物档案与固定版本后再制作人物段")
    person = repository.profile_records.get_person_profile(task.workspace_id, plan.selected_person.profile_id,
                                           plan.selected_person.version, connection=connection)
    for section_id in selected:
        segment = repository.section_inputs.read_creation_section_input(task, script, section_id, connection=connection)['audio']
        if (segment.voice_profile_id, segment.voice_version) != (plan.selected_voice.profile_id, plan.selected_voice.version):
            raise ValueError("人物配音版本与当前方案不一致")
        audio = repository.narration_artifacts.resolve_authorized_narration_audio_reference(
            task.workspace_id, segment.audio_reference, connection=connection)
        request = repository.profile_inputs.resolve_avatar_lipsync_request(
            workspace_id=task.workspace_id, person_id=person.id, person_version=person.version,
            voice_profile_id=segment.voice_profile_id, voice_version=segment.voice_version,
            audio_path=str(audio), audio_cache_key=segment.audio_reference, language=segment.language,
            motion="natural", expression="neutral", authorization_id=person.authorization.id if person.authorization else "",
            authorization_version=person.authorization.version if person.authorization else "",
            model_id=planned_lipsync_model_id(plan, models[plan.lipsync_quality]),
            viewer_user_id=task.owner_user_id, connection=connection)
        if _authorization_failure(request) is not None:
            raise PermissionError("人物或声音授权已失效，不能生成或复用")
        yield segment, request


def presenter_input_facts(request):
    """Local mutation facts sealed with the output's existing transform record."""
    facts = []
    for role, value in (("audio", request.audio_path), ("visual", request.visual_path)):
        path = Path(value).resolve()
        if not path.is_file():
            raise ValueError("人物输入文件缺失，不能生成或复用")
        stat = path.stat()
        if stat.st_size <= 0:
            raise ValueError("人物输入文件为空，不能生成或复用")
        facts.append({"role": role, "path": str(path), "size_bytes": stat.st_size,
                      "mtime_ns": stat.st_mtime_ns, "ctime_ns": stat.st_ctime_ns,
                      "inode": stat.st_ino, "device": stat.st_dev})
    return facts


def current_presenter_render(repository, task, segment, request, resolve_output, *, connection=None):
    input_facts = presenter_input_facts(request)
    key = avatar_lipsync_cache_key(request, input_facts=input_facts)
    render = next((item for item in repository.person_renders.list_person_renders(
                       task.workspace_id, task.id, connection=connection)
                   if item.cache_key == key and item.narration_segment_id == segment.id
                   and item.person_profile_id == request.person.id and item.person_version == request.person.version
                   and item.voice_profile_id == segment.voice_profile_id and item.voice_version == segment.voice_version
                   and item.model_id == request.model_id and item.status == "ready"), None)
    if render is None or not render.artifact_ref or not render.alignment_evidence or not render.duration_seconds:
        return None
    if render.duration_seconds + .001 < segment.duration_seconds:
        return None
    transforms = repository.lineage_records.list_transform_runs(task.workspace_id, task.id, connection=connection)
    if not any(item.transform_type == "person_render" and item.status == "succeeded"
               and item.input_digest == key and render.artifact_ref in item.output_refs
               and segment.audio_reference in item.input_refs
               and item.parameters.get("language") == segment.language
               and item.parameters.get("presenter_input_facts") == input_facts for item in transforms):
        return None
    path = resolve_output(render)
    if path is None or not path.is_file() or path.stat().st_size <= 0:
        return None
    return render


def presenter_stage_facts(repository, task, script, plan, budget, models, *, connection=None):
    if budget is None:
        raise ValueError("人物制作预算尚未标定，请配置 DEVICE_PRESENTER_* 标定值")
    if connection is None:
        with repository.execution_inputs.creation_execution_read() as conn:
            return presenter_stage_facts(repository, task, script, plan, budget, models, connection=conn)
    inputs, files, duration = [], {}, 0
    for segment, request in iter_presenter_inputs(repository, task, script, plan, models, connection=connection):
        # Requests and file identities are global admission facts. Text remains
        # in its original row and is encoded only when that one pair is hashed.
        inputs.append((segment.id, request))
        duration += segment.duration_seconds
        for fact in presenter_input_facts(request):
            files[fact['path']] = fact
    if not inputs:
        raise ValueError("当前方案没有待制作的人物段落")
    facts = [files[path] for path in sorted(files)]
    resources = {"kind": "creation_person_render", "execution_mode": "isolated_avatar_lipsync",
                 "section_count": len(inputs), "input_bytes": sum(item["size_bytes"] for item in facts),
                 "duration_seconds": duration,
                 "max_output_bytes": budget.max_output_bytes, "threads": budget.max_threads,
                 "timeout_seconds": budget.max_timeout_seconds}
    from app.host_resource_probes import presenter_scope_fields
    resources.update(presenter_scope_fields(budget, inputs[0][1].model_id))

    def encode(value):
        return json.dumps(value, sort_keys=True, default=str).encode()
    checksum = hashlib.sha256(b'{"files": ' + encode(facts) + b', "inputs": [')
    for index, (segment_id, request) in enumerate(inputs):
        if index:
            checksum.update(b', ')
        segment = repository.narration_records.get_narration_segment(task.workspace_id, task.id, segment_id, connection=connection)
        checksum.update(encode([asdict(segment), asdict(request)]))
    checksum.update(b'], "resources": ' + encode(resources) + b'}')
    return f"person_render:{checksum.hexdigest()}", resources


def person_edit_digest(operation):
    return hashlib.sha256(json.dumps(operation, sort_keys=True).encode()).hexdigest()


def narration_edit_digest(operation):
    return hashlib.sha256(json.dumps(operation, sort_keys=True).encode()).hexdigest()


def narration_scope_fields(budget, *, task, inputs, reference, language, max_output_bytes,
                           runtime_facts=None, source_binding=None):
    if budget.input_scope == 'single_call_prepared_v1':
        if (not isinstance(source_binding, dict)
                or (source_binding.get('workspace_id'), source_binding.get('task_id'),
                    source_binding.get('voice_id'), source_binding.get('voice_version')) !=
                   (task.workspace_id, task.id, inputs.voice.id, inputs.voice.version)
                or source_binding.get('narration_reference', {}).get('reference') != asdict(reference)):
            raise ValueError('正常配音形状缺少同一授权来源的完整字节封存')
        runtime = runtime_facts(task.workspace_id, task.id) if runtime_facts is not None else None
        reference_sha256 = source_binding['sha256']
    else:
        runtime = reference_sha256 = None
    return single_call_narration_scope_fields(budget, inputs=inputs, reference=reference,
        workspace_id=task.workspace_id, pronunciation_scope_id=task.id, language=language,
        max_output_bytes=max_output_bytes, runtime=runtime, reference_sha256=reference_sha256)


def single_call_narration_scope_fields(budget, *, workspace_id, pronunciation_scope_id, inputs,
                                      reference, language, max_output_bytes, runtime=None,
                                      reference_sha256=None):
    """Check declared single-call resources against their observed invocation."""
    from app.host_resource_probes import narration_scope_basis
    scope = budget.input_scope
    if scope == 'single_call_experiment_v1':
        return {'input_scope': scope, 'budget_basis': narration_scope_basis(scope)}
    if scope != 'single_call_prepared_v1':
        raise ValueError('普通配音需要已准备的单次资源档；准备许可不能充当作品执行许可')
    if runtime is None:
        raise ValueError('正常配音尚未接入实际执行器身份与写入目录')
    if (not isinstance(runtime, dict)
            or runtime.get('backend_identity') != budget.preparation_backend_identity):
        raise ValueError('实际配音后端与模型准备回执不一致，请重新准备')
    paths = runtime.get('write_paths')
    if (not isinstance(paths, dict) or set(paths) != {'database', 'temporary', 'model_cache', 'output'}
            or any(not isinstance(value, str) or not Path(value).is_absolute() for value in paths.values())):
        raise ValueError('正常配音缺少数据库、临时文件、模型缓存或实际成品目录')
    from app.narration_resource_preparation import narration_preparation_shape_digest
    from app.profiles.contracts import profile_cache_identity
    from app.narration import _pronunciation_dictionary
    dictionary = _pronunciation_dictionary(entries=inputs.pronunciation_entries,
        workspace_id=workspace_id, person_profile_id=inputs.voice.person_profile_id,
        task_id=pronunciation_scope_id)
    actual_shape = narration_preparation_shape_digest(voice_identity=profile_cache_identity(inputs.voice),
        reference=asdict(reference), reference_sha256=reference_sha256,
        reference_text=inputs.voice.reference_text, language=language,
        pronunciation_dictionary=dictionary)
    if actual_shape != budget.preparation_shape_digest:
        raise ValueError('实际声音、来源、参考文案、语言或发音词典与已准备形状不一致，请按真实输入重新准备')
    return {'input_scope': scope, 'budget_basis': narration_scope_basis(scope),
        'preparation_backend_identity': runtime['backend_identity'],
        'preparation_shape_digest': actual_shape,
        'preparation_receipt_sha256': budget.preparation_receipt_sha256,
        'write_volumes': {'paths': dict(paths), 'reservations': {
            'database': 0, 'temporary': budget.additional_disk_bytes,
            'model_cache': budget.additional_disk_bytes, 'output': max_output_bytes}}}


def narration_edit_stage_facts(repository, task, proposal, plan, budget, *, reference_preparation=None, comparison_reference=None, narration_runtime_facts=None, source_binding=None, connection=None):
    """Seal one confirmed script segment; admission does not decode or generate."""
    if connection is None:
        with repository.execution_inputs.creation_execution_read() as reader:
            return narration_edit_stage_facts(repository, task, proposal, plan, budget,
                reference_preparation=reference_preparation, comparison_reference=comparison_reference,
                narration_runtime_facts=narration_runtime_facts, source_binding=source_binding, connection=reader)
    if budget is None:
        raise ValueError("局部配音预算尚未标定，请配置 DEVICE_NARRATION_* 标定值")
    operation = proposal.operation
    payload = operation["payload"]
    if (proposal.workspace_id != task.workspace_id or proposal.task_id != task.id
            or proposal.status != "proposed"
            or operation["operation_type"] != "RegenerateNarrationSegment"
            or task.current_timeline_version_id != payload["base_version_id"]):
        raise ValueError("配音编辑提案或时间线已变化，请重新预览")
    script, script_fields = repository.script_records.read_execution_script_metadata(
        connection, task.workspace_id, task.confirmed_script_id)
    segment = repository.narration_records.get_narration_segment(task.workspace_id, task.id,
        payload["narration_segment_id"], connection=connection)
    section = next(item for item in repository.script_records.iter_execution_script_sections(
        connection, task.workspace_id, script.id) if item.id == segment.source_section_id)
    if (script.selection_status != "confirmed" or segment.script_id != script.id
            or segment.status != "ready" or not segment.duration_seconds
            or segment.duration_seconds <= 0 or segment.text != section.content
            or segment.audio_reference != payload["expected_audio_reference"]
            or not segment.audio_reference or plan.selected_voice is None):
        raise ValueError("配音片段或当前确认文案已变化，请重新预览")
    from app.creation.narration_pcm import narration_reference_facts
    inputs,reference,reference_preparation=narration_reference_facts(
        repository, task, plan, reference_preparation, connection=connection)
    if not plan.selected_voice.version or inputs.voice.version != plan.selected_voice.version:
        raise ValueError('局部配音需要明确的声音固定版本')
    if segment.audio_reference.startswith("narration://artifact/"):
        artifact = repository.narration_artifacts.get_narration_artifact(task.workspace_id, segment.audio_reference.removeprefix("narration://artifact/"), connection=connection)
        if artifact is None or artifact.task_id != task.id or artifact.script_id != script.id:
            raise ValueError("原配音产物不属于当前任务及文案版本")
    original = repository.narration_artifacts.resolve_authorized_narration_audio_reference(
        task.workspace_id, segment.audio_reference, connection=connection)
    stat = original.stat()
    if not original.is_file() or stat.st_size <= 0:
        raise ValueError("原配音来源缺失，未安排局部重做")
    count = 0
    for _, audio in repository.section_inputs.iter_creation_narration_sections(task, script, connection=connection):
        if audio is None or audio.status != 'ready':
            raise ValueError('合并配音存在不可用片段，未安排局部重做')
        count += 1
    if count == 0 or count != script.sections_total_count:
        raise ValueError('原配音片段集合不完整')
    source_audio = []
    segment_artifacts = []
    total_duration = 0.0
    for item in repository.narration_records.iter_narration_segments(task.workspace_id, task.id, script.id, connection=connection):
        if (item.status != "ready" or item.script_id != script.id or not item.duration_seconds
                or item.duration_seconds <= 0 or not item.audio_reference):
            raise ValueError("合并配音存在不可用片段，未安排局部重做")
        record = repository.narration_artifacts.get_narration_artifact(task.workspace_id,
            item.audio_reference.removeprefix("narration://artifact/"), connection=connection)
        if (not item.audio_reference.startswith("narration://artifact/") or record is None
                or record.task_id != task.id or record.script_id != script.id):
            raise ValueError("合并配音产物不属于当前任务及文案版本")
        segment_artifacts.append(asdict(record))
        path = repository.narration_artifacts.resolve_authorized_narration_audio_reference(
            task.workspace_id, item.audio_reference, connection=connection)
        info = path.stat()
        if not path.is_file() or info.st_size <= 0:
            raise ValueError("合并配音来源缺失，未安排局部重做")
        source_audio.append([item.id, str(path.resolve()), info.st_size, info.st_mtime_ns,
                             info.st_ctime_ns, info.st_ino, info.st_dev])
        total_duration += item.duration_seconds
    montage = repository.get_creation_task_montage_plan(task.workspace_id, task.id, connection=connection)
    digest_reference = comparison_reference or reference_preparation
    resources = {"kind": "creation_narration", "narration_reference":digest_reference, "execution_mode": "isolated_qwen3_tts",
                 "text_chars": len(section.content) + len(inputs.voice.reference_text),
                 "section_count": 1, "reference_bytes": reference.size_bytes,
                 "duration_seconds": total_duration,
                 "max_output_bytes": budget.max_output_bytes, "threads": budget.max_threads,
                 "timeout_seconds": budget.max_timeout_seconds}
    if budget.input_scope == 'single_call_prepared_v1':
        resources['duration_seconds'] = budget.max_duration_seconds
    if budget.input_scope in {'single_call_experiment_v1', 'single_call_prepared_v1'}:
        resources.update(narration_scope_fields(budget, task=task, inputs=inputs, reference=reference,
            language=segment.language, max_output_bytes=resources['max_output_bytes'],
            runtime_facts=narration_runtime_facts, source_binding=source_binding))
    manifest = {"operation": operation, "segment": asdict(segment),
                "voice": asdict(inputs.voice), "reference_input": digest_reference['reference'],
                "source_audio": source_audio,
                "segment_artifacts": segment_artifacts,
                "montage": montage,
                "rules": [asdict(item) for item in inputs.pronunciation_entries],
                "model_id": plan.selected_voice.model_id, "language": segment.language,
                "original_audio": [str(original.resolve()), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns],
                "resources": resources}
    from app.creation.narration_pcm import narration_edit_manifest_digest
    digest = narration_edit_manifest_digest(manifest, script_fields,
        repository.script_records.iter_execution_script_sections(connection, task.workspace_id, script.id),
        repository.narration_records.iter_narration_segments(task.workspace_id, task.id, script.id, connection=connection))
    return f"narration_edit:{digest}", resources


def person_edit_stage_facts(repository, task, proposal, plan, budget, models, *, connection=None):
    """Seal one selected person segment, never the whole presenter stage."""
    if budget is None:
        raise ValueError("人物制作预算尚未标定，请配置 DEVICE_PRESENTER_* 标定值")
    operation = proposal.operation
    payload = operation["payload"]
    if (proposal.task_id != task.id or proposal.status != "proposed"
            or operation["operation_type"] not in {"ChangePersonSegment", "RegeneratePersonRender"}
            or task.current_timeline_version_id != payload["base_version_id"]):
        raise ValueError("人物编辑提案或时间线已变化，请重新预览")
    montage = creation_task_montage_plan_from_payload(
        repository.get_creation_task_montage_plan(task.workspace_id, task.id, connection=connection))
    clip = next(item for item in montage.clips if item.id == payload["clip_id"])
    cue = next(item for item in montage.cues if item.id == payload["cue_id"])
    segment = repository.narration_records.get_narration_segment(
        task.workspace_id, task.id, payload["narration_segment_id"], connection=connection)
    if (clip.asset_id != payload["expected_asset_id"] or clip.segment_id != payload["expected_segment_id"]
            or clip.person_render_id != payload["expected_person_render_id"]
            or cue.narration_segment_id != segment.id or segment.script_id != task.confirmed_script_id
            or segment.status != "ready" or segment.audio_reference != payload["expected_audio_reference"]
            or payload.get("lipsync_quality", plan.lipsync_quality) != plan.lipsync_quality):
        raise ValueError("人物编辑对象或配音已变化，请重新预览")
    person = repository.profile_records.get_person_profile(
        task.workspace_id, payload["person_profile_id"], payload["person_version"], connection=connection)
    audio = repository.narration_artifacts.resolve_authorized_narration_audio_reference(
        task.workspace_id, segment.audio_reference, connection=connection)
    request = repository.profile_inputs.resolve_avatar_lipsync_request(
        workspace_id=task.workspace_id, person_id=person.id, person_version=person.version,
        voice_profile_id=segment.voice_profile_id, voice_version=segment.voice_version,
        audio_path=str(audio), audio_cache_key=segment.audio_reference, language=segment.language,
        motion=payload["motion"], expression=payload["expression"],
        authorization_id=person.authorization.id if person.authorization else "", authorization_version=person.authorization.version if person.authorization else "",
        model_id=planned_lipsync_model_id(plan, models[plan.lipsync_quality]), viewer_user_id=task.owner_user_id,
        connection=connection)
    if _authorization_failure(request) is not None:
        raise PermissionError("人物或声音授权已失效，不能生成或复用")
    files = presenter_input_facts(request)
    resources = {"kind": "creation_person_render", "execution_mode": "isolated_avatar_lipsync",
                 "section_count": 1, "input_bytes": sum(item["size_bytes"] for item in files),
                 "duration_seconds": segment.duration_seconds,
                 "max_output_bytes": budget.max_output_bytes, "threads": budget.max_threads,
                 "timeout_seconds": budget.max_timeout_seconds}
    from app.host_resource_probes import presenter_scope_fields
    resources.update(presenter_scope_fields(budget, request.model_id))
    manifest = [operation, asdict(segment), asdict(request), files, resources]
    digest = hashlib.sha256(json.dumps(manifest, sort_keys=True, default=str).encode()).hexdigest()
    return f"person_edit:{digest}", resources


def cpu_render_facts(repository, conn: sqlite3.Connection, task: CreationTask,
                     creation_plan: CreationPlan, limits: CpuRenderLimits,
                     *, request: WorkRequest | None = None, presenter_limits=None,
                     presenter_models=None, resolve_presenter_output=None,
                     actor=None, graphic_source_facts=None, audio_mix_facts=None,
                     retry_from: WorkRequest | None = None, verify_published=False,
                     video_only=False, direct=False, direct_encoder=None,
                     probe_direct_encoder=False) -> tuple[str, dict[str, object]]:
    """Derive a bounded pure-material render from current confirmed inputs."""
    if not conn.in_transaction:
        with repository.execution_inputs.creation_execution_read() as reader:
            return cpu_render_facts(repository, reader, task, creation_plan, limits, request=request,
                presenter_limits=presenter_limits, presenter_models=presenter_models,
                resolve_presenter_output=resolve_presenter_output, actor=actor,
                graphic_source_facts=graphic_source_facts, audio_mix_facts=audio_mix_facts,
                retry_from=retry_from, verify_published=verify_published, video_only=video_only, direct=direct,
                direct_encoder=direct_encoder, probe_direct_encoder=probe_direct_encoder)
    source_mode = creation_plan.source_media is not None
    if not task.montage_plan_id or (not source_mode and (not task.narration_cache_key or not task.confirmed_script_id)):
        raise ValueError("当前任务缺少已确认故事板或配音")
    if source_mode and (task.confirmed_script_id is not None or task.narration_cache_key is not None):
        raise ValueError("原片任务不能隐式采用文案或配音产物")
    row = conn.execute(
        "SELECT payload FROM creation_task_montage_plans WHERE workspace_id=? AND task_id=? AND id=?",
        (task.workspace_id, task.id, task.montage_plan_id),
    ).fetchone()
    if row is None:
        raise ValueError("当前故事板不存在")
    payload = json.loads(row["payload"])
    montage = creation_task_montage_plan_from_payload(payload)
    # Bind the same domain defaults used by the renderer. Saving its running
    # state materializes omitted legacy defaults without changing the edit.
    payload = creation_task_montage_plan_to_payload(montage)
    if (montage.workspace_id != task.workspace_id or montage.task_id != task.id
            or montage.script_id != task.confirmed_script_id
            or montage.status not in {"ready", "rendering", "rendered", "failed"}
            or not montage.clips or any(clip.needs_confirmation for clip in montage.clips)
            or not math.isfinite(montage.duration_seconds) or montage.duration_seconds <= 0):
        raise ValueError("当前故事板尚未确认或与文案不一致")
    presenter = bool(montage.presenter_share_target or any(clip.person_render_id for clip in montage.clips))
    manual_source, evidence_sources = None, ()
    if source_mode:
        if presenter or montage.cues or montage.narration_audio_path is not None or montage.audio_timeline is None:
            raise ValueError("原片任务的故事板或原声音轨契约不一致")
        from app.source_policy import knowledge_item_readable
        from app.materials.contracts import material_usage_eligibility
        from app.creation.source_task_use_case import (
            evidence_window_for_clip, resolve_adopted_manual_source,
        )
        if not isinstance(actor, CreationExecutionActor):
            raise PermissionError("采用的源视频需要当前制作成员")
        source_input = creation_plan.source_media
        reader = actor.user_id or actor.member_id
        if "selections" in source_input:
            evidence_sources = source_input["selections"]
            from app.creation.evidence_source_recovery import resolve_render_sources
            evidence_paths = resolve_render_sources(repository, conn, task, creation_plan, actor, montage)
        else:
            source_asset = repository.get_asset(task.workspace_id, source_input["asset_id"], connection=conn)
            if source_asset.updated_at.isoformat() != source_input["asset_updated_at"]:
                raise ValueError("采用的源视频修订已变化，请重新核对素材")
            manual_source = resolve_adopted_manual_source(repository, task, creation_plan, actor, connection=conn)
            if not knowledge_item_readable(user_id=reader, local_diagnostic=False,
                    visibility=source_asset.visibility, owner_user_id=source_asset.owner_user_id
            ) or (manual_source is None and not material_usage_eligibility(source_asset, purpose="manual").eligible):
                raise PermissionError("采用的源视频已不可用于当前成员的制作")
            source_path = repository.resolve_workspace_media_reference(
                task.workspace_id, source_input["source_ref"], require_registered=True, connection=conn)
            if repository.material_source_files.material_copy_revision(source_path.stat()) != source_input["file_signature"]:
                raise ValueError("采用的源视频文件已变化，请重新核对素材")
    person_inputs = {}
    if presenter:
        if presenter_limits is None or resolve_presenter_output is None:
            raise ValueError("人物组合 CPU 成片专属预算尚未标定")
        limits = presenter_limits
        script, _ = repository.script_records.read_execution_script_metadata(conn, task.workspace_id, task.confirmed_script_id)
        person_inputs = {segment.id: item for segment, item in iter_presenter_inputs(
            repository, task, script, creation_plan, presenter_models or {}, connection=conn)}
    if video_only and not is_silent_source_render(montage, creation_plan.source_media):
        raise ValueError('当前成片需要核对实际音轨，不能按无声制作')
    audio_mix = None
    if montage.audio_timeline is not None and not video_only:
        if not isinstance(actor, CreationExecutionActor) or audio_mix_facts is None:
            raise PermissionError("音轨成片缺少当前成员或已许可来源解析器")
        audio_mix = audio_mix_facts(task.workspace_id, task.id, montage, actor=actor, connection=conn)
    template_count = 0
    template_renderer = None
    for item in montage.graphic_overlays:
        kind = item.get("kind")
        if kind == "template":
            from app.creation.visual_template_contracts import VisualTemplateOverlay
            from app.media.template_document import require_self_contained_template
            from app.media.template_frames import renderer_identity

            overlay = VisualTemplateOverlay.model_validate(item)
            if overlay.definition.engine != "openfilm-html-v1":
                raise ValueError("CPU 成片只允许 openfilm-html-v1 动画模板")
            require_self_contained_template(overlay.definition)
            if not overlay.definition.provenance or any(
                not provenance.source_sha256 for provenance in overlay.definition.provenance
            ):
                raise ValueError("HTML 动画模板缺少可核验的来源摘要")
            template_count += 1
            if verify_published:
                # Already generated pixels carry their producing renderer identity on the request.
                # Verification reads the registered video and never invokes an HTML renderer.
                continue
            try:
                template_renderer = renderer_identity()
            except (FileNotFoundError, OSError, ValueError) as exc:
                raise ValueError("HTML 动画模板缺少已准备的隔离 renderer") from exc
        elif kind not in {"image", "text"}:
            raise ValueError("CPU 成片当前仅支持文字、已登记PNG图片和已准备的HTML动画图层")
    validate_overlays(montage.graphic_overlays, montage.duration_seconds)
    graphics = []
    image_refs = dict.fromkeys(item["source_ref"] for item in montage.graphic_overlays if item.get("kind") == "image")
    if image_refs:
        if not isinstance(actor, CreationExecutionActor) or graphic_source_facts is None:
            raise PermissionError("图片成片缺少当前成员或已登记来源解析器")
        graphics = [graphic_source_facts(task.workspace_id, task.id, ref, actor=actor, connection=conn) for ref in image_refs]
    if any(clip.visual_effects.get("beauty_strength") or clip.visual_effects.get("skin_exposure")
           for clip in montage.clips):
        raise ValueError("本机人像效果尚无受许可执行路径")
    narration_reference = None
    if not source_mode:
        narration_reference = repository.narration_artifacts.narration_artifact_reference(task.narration_cache_key)
        if montage.narration_audio_path != narration_reference:
            raise ValueError("故事板配音与当前任务产物不一致")
        narration = repository.narration_artifacts.get_narration_artifact(task.workspace_id, task.narration_cache_key, connection=conn)
        if (narration is None or narration.task_id != task.id or narration.script_id != task.confirmed_script_id):
            raise ValueError("当前配音产物不可用")
        if narration.source_kind == "recorded":
            if (presenter or creation_plan.presenter_share_target != 0
                    or narration.voice_profile_id is not None or narration.model_id is not None):
                raise ValueError("本人录音只能用于纯素材成片，人物身份仍需已授权的声音版本")
        elif (narration.source_kind != "generated" or creation_plan.selected_voice is None
              or narration.voice_profile_id != creation_plan.selected_voice.profile_id):
            raise ValueError("当前生成配音与已选择的声音版本不一致")
    version = None
    if task.current_timeline_version_id:
        version = repository.timeline_records.get_timeline_version(task.workspace_id, task.current_timeline_version_id, connection=conn)
        if version.task_id != task.id:
            raise ValueError("当前时间线不属于制作任务")
        request_id = getattr(request, "id", None)
        if request_id:
            from app.creation.render_generation import published_cpu_render_parent
            parent_id = published_cpu_render_parent(repository, conn, version, request_id)
            if parent_id:
                if (payload.get("status") != "rendered" or version.snapshot["output_refs"]
                        != [payload.get("output_path"), payload.get("subtitle_path")]):
                    raise ValueError("当前故事板与本次成片登记不一致")
                version = repository.timeline_records.get_timeline_version(task.workspace_id, parent_id, connection=conn)
    if version is not None:
        previous_montage = version.snapshot.get("montage")
        if not isinstance(previous_montage, dict):
            raise ValueError("当前时间线缺少可信故事板快照")
        previous_montage = creation_task_montage_plan_to_payload(
            creation_task_montage_plan_from_payload(previous_montage))
        transient = {"status", "message", "output_path", "subtitle_path", "updated_at"}
        if ({key: item for key, item in previous_montage.items() if key not in transient}
                != {key: item for key, item in payload.items() if key not in transient}):
            raise ValueError("当前时间线与已确认故事板不一致")
    sources = [*(Path(item["path"]) for item in graphics),
               *(Path(item["path"]) for item in (audio_mix["sources"] if audio_mix is not None else []))]
    if narration_reference is not None:
        sources.insert(0, repository.narration_artifacts.resolve_authorized_narration_audio_reference(task.workspace_id, narration_reference, connection=conn))
    for clip in montage.clips:
        if clip.person_render_id:
            cue = next((item for item in montage.cues if item.id == clip.cue_id), None)
            if cue is None or cue.narration_segment_id not in person_inputs:
                raise ValueError("人物镜头不属于当前配音与露脸选择")
            item = person_inputs[cue.narration_segment_id]
            segment = repository.narration_records.get_narration_segment(task.workspace_id, task.id, cue.narration_segment_id, connection=conn)
            render = current_presenter_render(repository, task, segment, item, resolve_presenter_output, connection=conn)
            if (render is None or render.id != clip.person_render_id
                    or clip.asset_id != f"person:{render.id}" or clip.source_path != f"person-render://{render.id}"
                    or clip.source_end_seconds > render.duration_seconds + .001):
                raise ValueError("人物镜头版本、授权或输出已失效")
            source = resolve_presenter_output(render)
        elif evidence_sources:
            binding = evidence_window_for_clip(evidence_sources, clip)
            if binding is None:
                raise PermissionError("无法唯一核实镜头采用的证据区间，或镜头已超出该区间")
            source = evidence_paths[binding["source_ref"]]
        else:
            source = manual_source.video(clip) if manual_source is not None else None
            if source is None:
                source = repository.resolve_clip_media_reference(task.workspace_id, clip.asset_id, clip.source_path, connection=conn)
        if not source.is_file() or source.stat().st_size <= 0:
            raise ValueError("当前镜头源文件不可用")
        sources.append(source)
    source_facts = []
    for path in dict.fromkeys(sources):
        stat = path.stat()
        if stat.st_size <= 0:
            raise ValueError("渲染源文件为空")
        # ctime is a local mutation signal, including same-length writes whose
        # mtime was restored. It is not a content hash or a remote-file proof.
        source_facts.append({"path": str(path), "size": stat.st_size,
                             "mtime_ns": stat.st_mtime_ns, "ctime_ns": stat.st_ctime_ns,
                             "inode": stat.st_ino,
                             "device": stat.st_dev})
    manifest = {
        "timeline_version_id": version.id if version is not None else None,
        "subtitle_track_ids": version.snapshot.get("subtitle_track_ids") if version is not None else None,
        "subtitle_tracks": [
            {"id": track.id, "language": track.language, "status": track.status,
             "style": track.style, "cues": [asdict(cue) for cue in track.cues]}
            for track in repository.subtitle_records.list_subtitle_tracks(
                task.workspace_id, task.id, timeline_version_id=version.id, connection=conn)
        ] if version is not None else [],
        "plan": {key: value for key, value in payload.items()
                 if key not in {"status", "message", "output_path", "subtitle_path", "updated_at"}},
        "sources": source_facts,
    }
    if graphics:
        manifest["graphic_sources"] = graphics
    if audio_mix is not None:
        manifest["audio_mix"] = audio_mix
    if video_only:
        manifest['video_only'] = True
    output_size = canvas_size(montage.aspect_ratio)
    if direct:
        manifest['picture_export'] = DIRECT_EXPORT
        if probe_direct_encoder:
            if (video_only and not montage.cues and not manifest["subtitle_tracks"] and len(sources) == 1
                    and probe_original_video_copy(montage, output_size, sources[0])):
                direct_encoder = 'copy'
            else:
                direct_encoder = probe_export_hardware(*output_size, limits.threads)
        if direct_encoder is not None:
            manifest['picture_encoder'] = direct_encoder
    def unit_key(value):
        digest = hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                           default=str).encode("utf-8")).hexdigest()
        return f"render:{digest}"

    key = unit_key(manifest)
    if retry_from is not None or verify_published:
        original_request = request if verify_published else retry_from
        original_audio = original_request.resources.get("audio_mix")
        if (not presenter and not verify_published) or (audio_mix is None) != (original_audio is None):
            raise RecoveryBlocked("原人物成片输入已变化，请核对当前版本")
        previous_manifest = manifest
        if audio_mix is not None:
            # Rebuild the failed key with its original admission policy. The
            # current media identities, graph and exact output bounds still
            # have to match the original request.
            policy_fields = ("threads", "timeout_seconds", "source_duration_limit_seconds",
                             "source_sample_rate_limit", "source_channels_limit")
            previous_audio = {**audio_mix["resources"],
                              **{field: original_audio[field] for field in policy_fields}}
            previous_manifest = {**manifest, "audio_mix": {**audio_mix, "resources": previous_audio}}
        previous_key, marker, predecessor = original_request.unit_key.partition(":retry:")
        observed_key = unit_key(previous_manifest)
        if verify_published:
            # Keep the normal owner comparison: changed input is stale, while an
            # unavailable dependency can be retried without replacing its inputs.
            return observed_key + marker + predecessor, request.resources
        if observed_key != previous_key:
            raise RecoveryBlocked("原成片时间线、画面或音轨来源已变化")
    # These are the exact fields HostResourceProbe reads back to budget the unit.
    # A set that is not decidable there blocks the render, so the canvas comes
    # from the shared aspect-ratio authority the renderer itself uses, not from
    # the input media, and the byte total is the already-measured source set.
    output_width, output_height = output_size
    resources = {
        "kind": "creation_presenter_render" if presenter else "creation_render", "execution_mode": "cpu_ffmpeg",
        "duration_seconds": montage.duration_seconds,
        "timeout_seconds": limits.timeout_seconds,
        "width_px": output_width, "height_px": output_height,
        "input_bytes": sum(int(fact["size"]) for fact in source_facts),
        "clip_count": render_picture_count(montage),
        "overlay_count": render_overlay_count(montage),
        "max_output_bytes": limits.max_output_bytes,
        "threads": limits.threads,
    }
    if template_count:
        resources["template_count"] = template_count
        resources["template_renderer"] = template_renderer
    if video_only:
        resources['video_only'] = True
    if direct:
        resources['picture_export'] = DIRECT_EXPORT
        if direct_encoder is not None:
            resources['picture_encoder'] = direct_encoder
    if audio_mix is not None:
        audio_resources = audio_mix["resources"]
        resources["audio_mix"] = audio_resources
        if (presenter and limits.serial_picture_format == Y4M_SERIAL_PICTURE_FORMAT
                and (request is None or "picture_timeout_seconds" in request.resources)):
            combined_timeout = presenter_render_total_timeout(limits.timeout_seconds, audio_resources["timeout_seconds"])
            if combined_timeout > limits.timeout_seconds:
                resources["picture_timeout_seconds"] = limits.timeout_seconds
                resources["timeout_seconds"] = combined_timeout
    return key, resources


def montage_manifest_chunks(assets, narration, script_fields, sections):
    """The original ASCII JSON manifest, without constructing a full script DTO."""
    def encoded(value):
        return json.dumps(value, sort_keys=True, default=str).encode()
    yield b'{"assets": '
    yield encoded([asdict(asset) for asset in assets])
    yield b', "narration": '
    yield encoded(asdict(narration))
    yield b', "script": {'
    for index, name in enumerate(sorted((*script_fields, 'sections'))):
        if index:
            yield b', '
        yield encoded(name) + b': '
        if name != 'sections':
            yield encoded(script_fields[name])
        else:
            yield b'['
            for ordinal, section in enumerate(sections):
                if ordinal:
                    yield b', '
                yield encoded(asdict(section))
            yield b']'
    yield b'}}'


def creation_stage_facts(repository, task, script, plan, stage, narration_budget, montage_budget, *, connection=None, reference_preparation=None, comparison_reference=None, montage_authorized_asset_ids=None):
    """Derive measured inputs; stage caps never borrow the FFmpeg render budget."""
    if stage == "narration":
        if narration_budget is None:
            raise ValueError("配音预算尚未标定，请配置 DEVICE_NARRATION_* 标定值")
        from app.creation.narration_pcm import narration_reference_facts
        inputs, reference_input, qualified = narration_reference_facts(
            repository, task, plan, reference_preparation, connection=connection)
        reference = Path(reference_input.source_path)
        stat = reference.stat()
        saved = (comparison_reference or qualified)['reference']
        resources = {"kind": "creation_narration", "execution_mode": "isolated_qwen3_tts",
                     "text_chars": (sum(len(section.content) for section in script.sections)
                                    + len(inputs.voice.reference_text) * len(script.sections)),
                     "section_count": len(script.sections), "reference_bytes": stat.st_size,
                     "duration_seconds": plan.duration_target_seconds,
                     "max_output_bytes": narration_budget.max_output_bytes,
                     "threads": narration_budget.max_threads,
                     "timeout_seconds": narration_budget.max_timeout_seconds}
        manifest = {"reference": [saved['source_path'], saved['size_bytes'], saved['mtime_ns'], saved['ctime_ns']],
                    "reference_input": saved,
                    "voice": asdict(inputs.voice), "resources": resources}
    else:
        if montage_budget is None:
            raise ValueError("当前任务尚未准备故事板能力，请通过设备准备入口准备当前任务后继续")
        if not task.narration_cache_key:
            raise ValueError("故事板缺少当前配音")
        with repository.execution_inputs.creation_execution_read(connection) as conn:
            header, fields = repository.script_records.read_execution_script_metadata(conn, task.workspace_id, script.id)
            narration = repository.narration_artifacts.get_narration_artifact(task.workspace_id, task.narration_cache_key, connection=conn)
            if narration is None or narration.script_id != header.id:
                raise ValueError("故事板配音版本失效")
            assets = repository.list_assets(task.workspace_id, connection=conn)
            checksum, input_bytes = hashlib.sha256(), 0
            for chunk in montage_manifest_chunks(assets, narration, fields,
                    repository.script_records.iter_execution_script_sections(conn, task.workspace_id, header.id)):
                checksum.update(chunk)
                input_bytes += len(chunk)
            resources = {"kind": "creation_montage_plan", "execution_mode": "metadata_only",
                "section_count": header.sections_total_count, "asset_count": len(assets), "input_bytes": input_bytes,
                "max_output_bytes": montage_budget.max_output_bytes, "timeout_seconds": montage_budget.max_timeout_seconds}
            if montage_budget.preparation_basis_digest is not None:
                from app.creation.montage_stage_use_case import montage_dependency
                from app.host_resource_probes import montage_scope_digest
                if montage_authorized_asset_ids is None:
                    raise ValueError('已准备故事板必须核对当前任务的授权素材范围')
                dependency = montage_dependency(repository, task, connection=conn)[1]
                resources['preparation_basis_digest'] = montage_scope_digest(task.id, dependency,
                    checksum.hexdigest(), montage_authorized_asset_ids)
        return f"{stage}:{checksum.hexdigest()}", resources
    digest = hashlib.sha256(json.dumps(manifest, sort_keys=True, default=str).encode()).hexdigest()
    return f"{stage}:{digest}", resources


def creation_input_rejection(events, job_id):
    return next((event.payload for event in reversed(events) if event.job_id==job_id
        and event.event_type=='creation_execution_stage' and event.payload.get('failure_kind')=='input_budget_exceeded'),None)


class CreationInputRejected(ValueError):
    def __init__(self, rejection):
        self.detail={'error':rejection['reason_code'],'reason':rejection['reason'],'stage':'admission',
            'job_id':rejection['job_id'],'request_id':rejection['device_request_id'],
            'submission_effect':'rejected','repair_action':rejection['repair_action'],
            'query_tool':'read_creation_execution','query_url':f"/api/creation-tasks/{rejection['task_id']}/execution"}
        super().__init__(rejection['reason'])


def _unsettled_media_unit(repository, conn, job):
    row = conn.execute("SELECT s.id FROM task_events s WHERE s.workspace_id=? AND s.job_id=? "
        "AND s.event_type='task_execution_unit_started' AND NOT EXISTS (SELECT 1 FROM task_events e "
        "WHERE e.workspace_id=s.workspace_id AND e.job_id=s.job_id AND e.event_type='task_execution_unit_settled' "
        "AND json_extract(e.payload_json,'$.usage_id')=json_extract(s.payload_json,'$.usage_id')) LIMIT 1",
        (job.workspace_id, job.id)).fetchone()
    return repository.execution_records.get_task_event(job.workspace_id, row['id'], connection=conn) if row else None


class CreationJobOwnerVerifier:
    """Validate a persisted JobRun before it can become a device work unit."""

    def __init__(self, repository, *, cpu_render_limits: CpuRenderLimits | None = None,
                 verify_identity: Callable[[CreationExecutionActor], str] | None = None,
                 narration_budget: NarrationBudget | None = None,
                 narration_audio_budget=None,
                 montage_budget: MontageBudget | None = None,
                 presenter_budget: PresenterBudget | None = None,
                 presenter_cpu_render_limits: CpuRenderLimits | None = None,
                 presenter_models: dict | None = None, resolve_presenter_output=None, task_media=None,
                 graphic_source_facts=None, audio_mix_facts=None, cover=None, task_authorizations=None, segments=None, native_case=None, source_verifier=None, audio_assembly=None, narration_runtime_facts=None, packet_copy_assembly=None, audio_delivery=None, picture_fragments=None) -> None:
        self.repository = repository
        self.cpu_render_limits = cpu_render_limits
        self.verify_identity = verify_identity
        self.narration_budget = narration_budget
        self.narration_runtime_facts = narration_runtime_facts
        self.narration_audio_budget = narration_audio_budget
        self.montage_budget = montage_budget
        self.presenter_budget = presenter_budget
        self.presenter_cpu_render_limits = presenter_cpu_render_limits
        self.presenter_models = presenter_models or {}
        self.resolve_presenter_output = resolve_presenter_output
        self.task_media = task_media
        self.graphic_source_facts = graphic_source_facts
        self.audio_mix_facts = audio_mix_facts
        self.audio_assembly = audio_assembly
        self.packet_copy_assembly = packet_copy_assembly
        self.audio_delivery = audio_delivery
        self.picture_fragments = picture_fragments
        self.cover = cover
        self.task_authorizations = task_authorizations
        self.segments = segments
        self.native_case = native_case
        self.source_verifier = source_verifier

    def authorization_verdict(self, task, actor, stage, *, connection=None, check_scope=True):
        if self.task_authorizations is None:
            return self.verify_identity(actor) if self.verify_identity is not None else "ready"
        status = self.task_authorizations.status(task.workspace_id, task.id,
            identity=self.task_authorizations.identity(actor), operation=stage, connection=connection, check_scope=check_scope)
        return "ready" if status == "valid" else "unknown" if status in {"expired", "unverified"} else "unauthorized"

    def record_admission(self, conn, request, decision, checked_at):
        if request.owner_type!='creation_job':
            return None
        if request.unit_key.startswith('task_media:') and self.task_media is not None:
            return self.task_media.record_admission(conn,request,decision,checked_at)
        stage=request.unit_key.split(':',1)[0]
        if (stage not in {'narration','person_render','montage_plan'} or decision.verdict is not False
                or decision.reason!='declared_resources_exceed_budget'):
            return None
        job,snapshot,start=self._snapshot_facts(conn,request.workspace_id,request.owner_id)
        task,script,plan=snapshot.task,snapshot.script_header,snapshot.plan
        if job.kind!=KIND:
            return None
        if decision.declared!=request.resources or request.input_digest!=job.input_digest or start.get('member_id')!=request.member_id:
            raise PermissionError('准入观察不是原作业成员和固定输入的决定')
        binding={'workspace_id':job.workspace_id,'device_request_id':request.id,'job_id':job.id,'task_id':task.id,'input_digest':job.input_digest,
            'unit_key':request.unit_key,'attempt_number':request.attempt_number,'last_grant_generation':request.last_grant_generation}
        event_id='event_creation_input_refused_'+hashlib.sha256(json.dumps(binding,sort_keys=True).encode()).hexdigest()
        try:
            existing=self.repository.execution_records.get_task_event(job.workspace_id,event_id,connection=conn)
        except KeyError:
            existing=None
        if existing is not None:
            if any(existing.payload.get(key)!=value for key,value in binding.items()):
                raise PermissionError('原准入拒绝回执的归属不一致')
            return 'input_rejected'
        if self._check_facts(job,task,start,script,plan,stage,request.member_id,revision=snapshot.input_digest, connection=conn)!='ready':
            raise PermissionError('原作业的固定输入已变化，未写入新的准入拒绝')
        fields={'text_chars','section_count','reference_bytes','duration_seconds','max_output_bytes','threads',
            'timeout_seconds','input_bytes','asset_count','clip_count','overlay_count','width_px','height_px',
            'input_count','source_duration_limit_seconds','output_duration_limit_seconds','source_sample_rate_limit',
            'source_channels_limit','output_sample_rate_limit','output_channels_limit'}
        failed=[]
        for name,check in decision.checks.items():
            if name not in fields or check.get('passed') is not False:
                continue
            actual,maximum=check.get('actual'),check.get('maximum')
            if (type(actual) not in {int,float} or type(maximum) not in {int,float}
                    or not math.isfinite(actual) or not math.isfinite(maximum) or actual<=maximum
                    or request.resources.get(name)!=actual):
                raise ValueError('声明超限字段缺少同次观察的实际值或上限')
            failed.append({'field':name,'actual':actual,'maximum':maximum})
        if not failed:
            raise ValueError('声明超限决定没有可核验的超限字段')
        reason='固定输入超出当前执行档：'+'；'.join(f"{item['field']} {item['actual']:g} > {item['maximum']:g}" for item in failed)
        repair='先读取原作业与准入拒绝；仅在输入或适用执行档依据变化后重新核实，不要原样重试或扩大预算。'
        payload={**binding,'observation_id':event_id,'stage':stage,'status':'failed','failure_kind':'input_budget_exceeded',
            'reason_code':decision.reason,'reason':reason,'failed_limits':failed,'retryable':False,'context':'history','admitted':False,
            'checked_at':checked_at.astimezone(timezone.utc).isoformat(),'repair_action':repair}
        event=TaskEvent(event_id,job.workspace_id,task.id,job.id,'creation_execution_stage',payload,created_at=checked_at)
        self.repository.creation_execution_jobs.reject_creation_execution_admission(job.workspace_id,job.id,request.id,job.input_digest,
            event=event,reason=reason,impact='本次执行单元未获设备许可；原作业、上游产物和已采用版本保留。',
            repair_action=repair,connection=conn)
        return 'input_rejected'

    def admission_basis_changed(self, rejection):
        """Reopen only when current fixed unit/profile facts resolve the refusal."""
        if rejection['stage'] == 'person_render':
            with self.repository.execution_inputs.creation_execution_read() as conn:
                job, snapshot, start = self._snapshot_facts(conn, rejection['workspace_id'], rejection['job_id'])
                task, script, plan = snapshot.task, snapshot.script_header, snapshot.plan
        else:
            with self.repository._connect() as conn:
                job,task,start,script,plan=self._facts(conn,rejection['workspace_id'],rejection['job_id'])
        stage=rejection['stage']
        budget={'narration':self.narration_budget,'person_render':self.presenter_budget,
            'montage_plan':self.montage_budget}.get(stage)
        if budget is None:
            return False
        actor=CreationExecutionActor.from_event(job.workspace_id,start)
        if self.authorization_verdict(task,actor,stage,check_scope=False)!='ready':
            return False
        key,resources=self.stage_facts(task,script,plan,stage)
        changed=key!=rejection['unit_key']
        for failed in rejection['failed_limits']:
            field=failed['field']
            limit=getattr(budget,field if field.startswith('max_') else 'max_'+field)
            actual=resources[field]
            if actual>limit:
                return False
            changed=changed or actual!=failed['actual'] or limit!=failed['maximum']
        return changed

    def render_facts(self, conn, task, plan, *, request=None, actor=None, job=None, prepare_assembly=False,
                     retry_from=None):
        job = job or (self.repository.job_records.get_job_run(task.workspace_id, request.owner_id, connection=conn)
            if request is not None else None)
        from app.creation.render_generation import (
            current_render_generation, published_render_request, published_verification_artifact, render_generation_fields,
        )
        request_id = getattr(request, "id", None)
        published = request_id and job is not None and published_render_request(
            self.repository, conn, job, task, request_id=request_id)
        # retry_existing checks the failed request before its transaction records
        # the verification receipt. Subsequent grants must carry that receipt.
        if published and isinstance(request, WorkRequest) and (
                (job.status == "failed" and request.state == "failed" and request.wait_reason == "creation_render_failed")
                or (request.attempt_number > 1 and published_verification_artifact(
                    conn, job.workspace_id, job.id, request_id) is not None)):
            mix_facts = self.audio_mix_facts
            master = request.resources.get("audio_mix", {}).get("prepared_master")
            if master:
                if self.audio_assembly is None:
                    raise ValueError("缺少本次成片已采用的音频组装服务")
                mix_facts = self._assembly_mix_reader(job, published_manifest_digest=master["manifest_digest"])
            return cpu_render_facts(self.repository, conn, task, plan, self.cpu_render_limits, request=request,
                actor=actor, graphic_source_facts=self.graphic_source_facts, audio_mix_facts=mix_facts,
                presenter_limits=self.presenter_cpu_render_limits, presenter_models=self.presenter_models,
                resolve_presenter_output=self.resolve_presenter_output, verify_published=True,
                video_only=request.resources.get('video_only') is True,
                direct=request.resources.get('picture_export') == DIRECT_EXPORT,
                direct_encoder=request.resources.get('picture_encoder'))
        key, resources = self._render_facts(conn, task, plan, request=request, actor=actor, job=job,
            prepare_assembly=prepare_assembly, retry_from=retry_from)
        if retry_from is not None:
            key = f"{key}:retry:{retry_from.id}"
        if job is not None:
            if retry_from is None and plan.presenter_share_target:
                inputs = self.repository.creation_execution_jobs.creation_execution_input(
                    job.workspace_id, job.id, connection=conn)
                predecessor = inputs.get("render_unit_key", "").partition(":retry:")[2]
                if predecessor:
                    key = f"{key}:retry:{predecessor}"
            generation = current_render_generation(self.repository, job, connection=conn, require_current_head=not published)
            resources = {**resources, **render_generation_fields(generation)}
        return key, resources

    @staticmethod
    def _queued_render_resources(conn, job):
        rows = conn.execute(
            "SELECT resources_json FROM device_work_requests WHERE workspace_id=? "
            "AND owner_type=? AND owner_id=? AND input_digest=? AND unit_key LIKE 'render:%' "
            "AND state IN ('waiting','blocked','granted','yield_requested') LIMIT 2",
            (job.workspace_id, DEVICE_OWNER_TYPE, job.id, job.input_digest)).fetchall()
        if len(rows) > 1:
            raise RecoveryBlocked('原制作进度待核对，请先查看当前作品。')
        return json.loads(rows[0][0]) if rows else None

    def _render_facts(self, conn, task, plan, *, request=None, actor=None, job=None, prepare_assembly=False,
                      retry_from=None):
        if self.packet_copy_assembly is not None and job is None and request is not None:
            job = self.repository.job_records.get_job_run(task.workspace_id, request.owner_id, connection=conn)
        silent_source_candidate = (request is None and retry_from is None and plan.source_media is not None
            and plan.source_media.get('preserve_audio') is False
            and not plan.presenter_share_target)
        # Replanning after restart must not mint another key for a queued pre-upgrade render.
        queued = self._queued_render_resources(conn, job) if request is None and job is not None and (
            silent_source_candidate or self.picture_fragments is not None and not plan.presenter_share_target) else None
        stored = request.resources if request is not None else queued
        if (stored is not None and stored.get('kind') == 'creation_render'
                and stored.get('execution_mode') == 'cpu_ffmpeg' and 'picture_export' not in stored
                and 'picture_fragment_unit' not in stored and retry_from is None
                and 'prepared_master' not in stored.get('audio_mix', {})):
            if self.cpu_render_limits is None:
                raise ValueError('当前设备尚未准备成片所需资源')
            return cpu_render_facts(self.repository, conn, task, plan, self.cpu_render_limits,
                request=request, actor=actor, graphic_source_facts=self.graphic_source_facts,
                audio_mix_facts=self.audio_mix_facts, video_only=stored.get('video_only') is True)
        if (self.picture_fragments is not None and job is not None and not plan.presenter_share_target
                and retry_from is None and (stored is None or stored.get('picture_export') == DIRECT_EXPORT)):
            # Keep existing resumable windows and cumulative usage scopes on their original ledger.
            keep_assembly = (stored is None and conn.execute(
                'SELECT 1 FROM task_events WHERE workspace_id=? AND job_id=? '
                "AND (event_type='execution_budget_scope_bound' OR (event_type='picture_fragment_manifest' "
                "AND json_extract(payload_json,'$.head') IS ?)) LIMIT 1",
                (job.workspace_id, job.id, task.current_timeline_version_id)).fetchone() is not None)
            if not keep_assembly:
                if self.cpu_render_limits is None:
                    raise ValueError('当前设备尚未准备成片所需资源')
                video_only = (stored.get('video_only') is True if stored is not None else False)
                if silent_source_candidate and stored is None:
                    montage = creation_task_montage_plan_from_payload(self.repository.get_creation_task_montage_plan(
                        task.workspace_id, task.id, connection=conn))
                    video_only = is_silent_source_render(montage, plan.source_media)
                direct_render = cpu_render_facts(self.repository, conn, task, plan, self.cpu_render_limits,
                    request=request, actor=actor, graphic_source_facts=self.graphic_source_facts,
                    audio_mix_facts=self.audio_mix_facts, video_only=video_only, direct=True,
                    direct_encoder=stored.get('picture_encoder') if stored is not None else None,
                    probe_direct_encoder=stored is None)
                _, declared = direct_render
                budget = getattr(self.picture_fragments, 'budget', None)
                if (stored is not None or budget is None or (budget.allows_template_count(declared.get('template_count', 0))
                        and not budget.exceeds_picture_limits(declared, declared['timeout_seconds'],
                            accelerated=is_accelerated_export(declared)))):
                    return direct_render
        if stored is not None and stored.get('video_only') is True:
            if self.cpu_render_limits is None:
                raise ValueError('CPU 成片资源预算尚未配置')
            return cpu_render_facts(self.repository, conn, task, plan, self.cpu_render_limits, request=request,
                actor=actor, graphic_source_facts=self.graphic_source_facts, video_only=True)
        picture_fragments_enabled = self.picture_fragments is not None and job is not None and not plan.presenter_share_target
        if picture_fragments_enabled or (silent_source_candidate and queued is None):
            montage = creation_task_montage_plan_from_payload(
                self.repository.get_creation_task_montage_plan(task.workspace_id, task.id, connection=conn))
            if silent_source_candidate and queued is None and is_silent_source_render(montage, plan.source_media):
                # A new plain CPU render may omit audio. An existing split
                # render keeps its sealed plan and the original continuation.
                sealed_picture = job is not None and (
                    (self.picture_fragments is not None
                     and self.picture_fragments.manifest(job, actor=actor, connection=conn) is not None)
                    or (self.packet_copy_assembly is not None
                        and self.packet_copy_assembly.manifest(job, connection=conn) is not None))
                if not sealed_picture:
                    if self.cpu_render_limits is None:
                        raise ValueError('CPU 成片资源预算尚未配置')
                    key, resources = cpu_render_facts(self.repository, conn, task, plan, self.cpu_render_limits,
                        actor=actor, graphic_source_facts=self.graphic_source_facts, video_only=True)
                    # Keep large timelines on their bounded fragment path. Selecting a
                    # single pass here never grants permission to run the encoder.
                    budget = self.picture_fragments.budget if picture_fragments_enabled else None
                    if budget is None or (budget.allows_template_count(resources.get("template_count", 0))
                            and not budget.exceeds_picture_limits(resources, resources["timeout_seconds"])):
                        return key, resources
        if picture_fragments_enabled:
            if any(clip.transition_in_seconds for clip in montage.clips):
                # An overlap needs both adjacent clips. Its single FFmpeg job owns
                # picture and sound, so it cannot depend on a fragment picture master.
                if self.cpu_render_limits is None:
                    raise ValueError("CPU 成片资源预算尚未配置")
                return cpu_render_facts(self.repository, conn, task, plan, self.cpu_render_limits,
                    request=request, actor=actor, graphic_source_facts=self.graphic_source_facts,
                    audio_mix_facts=self.audio_mix_facts, retry_from=retry_from)
            if (plan.source_media or {}).get("selections"):
                from app.creation.evidence_source_recovery import resolve_render_sources
                resolve_render_sources(self.repository, conn, task, plan, actor, montage)
        if self.audio_delivery is not None and job is not None:
            adoption = self.audio_delivery.adoption_recovery.unit_facts(job, actor, self, request=request, connection=conn)
            if adoption is not None:
                return adoption
        if picture_fragments_enabled:
            if prepare_assembly:
                def guard(current):
                    latest, target, event, script, current_plan = self._facts(current, job.workspace_id, job.id)
                    if (self._check_facts(latest, target, event, script, current_plan, 'render', actor.member_id) != 'ready'
                            or self.authorization_verdict(target, actor, 'render', connection=current) != 'ready'):
                        raise PermissionError('画面窗口原输入或授权已变化')
            pending = self.picture_fragments.next_unit(job, actor=actor, request=request, connection=conn,
                write_guard=guard if prepare_assembly else None,
                sidecars=self.audio_delivery.sidecars if self.audio_delivery is not None else None)
            if pending is not None:
                return pending
        if self.packet_copy_assembly is not None and job is not None:
            pending = self.packet_copy_assembly.next_unit(job, request=request, connection=conn, prepare=prepare_assembly)
            if pending is not None:
                return pending
        # Person composition never inherits the pure-material caps.
        limits = self.presenter_cpu_render_limits if plan.presenter_share_target else self.cpu_render_limits
        if limits is None:
            raise ValueError("人物组合 CPU 成片专属预算尚未标定" if plan.presenter_share_target else "CPU 成片资源预算尚未配置")
        mix_facts = self.audio_mix_facts
        if self.audio_assembly is not None and not plan.presenter_share_target:
            job = job or (self.repository.job_records.get_job_run(task.workspace_id, request.owner_id, connection=conn) if request is not None else None)
            if job is not None:
                row = conn.execute('SELECT payload FROM creation_task_montage_plans WHERE workspace_id=? AND task_id=? AND id=?',
                    (task.workspace_id, task.id, task.montage_plan_id)).fetchone()
                if row is None:
                    raise ValueError('音频组装缺少当前已采用故事板')
                montage = creation_task_montage_plan_from_payload(json.loads(row['payload']))
                if (montage.workspace_id != task.workspace_id or montage.task_id != task.id
                        or montage.script_id != task.confirmed_script_id or any(clip.needs_confirmation for clip in montage.clips)):
                    raise ValueError('音频组装故事板不属于当前已确认输入')
                self.audio_assembly.render_assembly(job, montage, actor=actor, budget=self.narration_audio_budget,
                    prepare=prepare_assembly, connection=conn, force_master=self.audio_delivery is not None,
                    output_sample_count=(self.audio_delivery.picture_sample_count(job, connection=conn)
                        if self.audio_delivery is not None else None))
                pending = self.audio_assembly.next_assembly_unit(job, montage, actor=actor,
                    budget=self.narration_audio_budget, connection=conn, request=request)
                if pending is not None:
                    return pending
                mix_facts = self._assembly_mix_reader(job)
        if self.audio_delivery is not None and job is not None and not plan.presenter_share_target:
            if prepare_assembly and self.audio_delivery.picture.manifest(job, connection=conn) is not None:
                self.audio_delivery.prepare(job, actor=actor, connection=conn)
            pending = self.audio_delivery.next_unit(job, actor=actor, request=request,
                connection=conn, prepare=prepare_assembly)
            if pending is not None:
                return pending
        return cpu_render_facts(self.repository, conn, task, plan, limits, request=request,
            presenter_limits=self.presenter_cpu_render_limits, presenter_models=self.presenter_models,
            resolve_presenter_output=self.resolve_presenter_output,
            actor=actor, graphic_source_facts=self.graphic_source_facts, audio_mix_facts=mix_facts,
            retry_from=retry_from)

    def _assembly_mix_reader(self, job, *, published_manifest_digest=None):
        def mix_facts(workspace_id, task_id, montage, *, actor, connection=None):
            return self.audio_assembly.master_mix_facts(job, montage, actor=actor, budget=self.narration_audio_budget,
                connection=connection, published_manifest_digest=published_manifest_digest)
        return mix_facts

    def stage_facts(self, task, script, plan, stage, *, connection=None):
        if stage in {'montage_plan', 'person_render'} and connection is None:
            with self.repository.execution_inputs.creation_execution_read() as conn:
                return self.stage_facts(task, script, plan, stage, connection=conn)
        if stage == "person_render":
            return presenter_stage_facts(self.repository, task, script, plan, self.presenter_budget, self.presenter_models, connection=connection)
        prepared_assets = None
        if stage == 'montage_plan' and self.montage_budget is not None and self.montage_budget.preparation_basis_digest is not None:
            if self.task_authorizations is None:
                raise ValueError('当前任务没有可核验的故事板授权素材范围')
            prepared_assets = self.task_authorizations.material_asset_ids(task.workspace_id, task.id, connection=connection)
        key, resources = creation_stage_facts(self.repository, task, script, plan, stage,
            self.narration_budget, self.montage_budget, connection=connection, montage_authorized_asset_ids=prepared_assets)
        if (prepared_assets is not None
                and resources['preparation_basis_digest'] != self.montage_budget.preparation_basis_digest):
            raise CreationStagePreparationRequired(stage, "请先完成当前作品的故事板资源准备，再继续原作业。")
        if stage == "montage_plan" and plan.presenter_share_target:
            manifest = []
            for segment, request in iter_presenter_inputs(self.repository, task, script, plan,
                    self.presenter_models, connection=connection):
                item = current_presenter_render(self.repository, task, segment, request,
                    self.resolve_presenter_output, connection=connection)
                if item is None:
                    raise ValueError("人物段落尚未在专属许可下完成")
                stat = self.resolve_presenter_output(item).stat()
                manifest.append([asdict(item), asdict(request),
                                 [stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]])
            key = "montage_plan:" + hashlib.sha256(json.dumps([key, manifest], sort_keys=True, default=str).encode()).hexdigest()
        return key, resources

    def narration_unit_facts(self, conn, job, task, script, plan, *, request=None, original_recovery=False, pcm_preparation=None, comparison_reference=None):
        from app.creation.narration_stage_use_case import NarrationStageUseCase
        from app.narration import _pronunciation_dictionary, _pronunciation_version
        script, _ = self.repository.script_records.read_execution_script_metadata(
            conn, task.workspace_id, task.confirmed_script_id)
        if pcm_preparation is None and request is not None and request.resources.get('execution_mode')=='cpu_pcm_wav_assembly':
            pcm_preparation=self.persisted_pcm_sources(request,conn)
        budget = self.narration_budget
        if budget is None or budget.input_scope not in {'single_call_experiment_v1', 'single_call_prepared_v1'}:
            raise ValueError('配音单次输入尚无明确执行范围；原总量374不能默认作为生产单段标定')
        if self.narration_audio_budget is None:
            raise ValueError('逐段配音缺少独立CPU音频合并预算，尚未调用声音模型')
        usage = self.repository.narration_units.creation_narration_usage(job.workspace_id, job.id, connection=conn)
        unresolved = usage['unsettled']
        if unresolved and (request is None or not original_recovery and request.state not in {'granted', 'yield_requested'} or len(unresolved) != 1
                or unresolved[0]['usage_id'] != f'{request.id}:{request.last_grant_generation}'):
            raise RecoveryBlocked('原配音请求的时间或产物消耗未知，须先核对原单元')
        limits = narration_limits(usage, budget)
        if exhausted(limits, usage['used_seconds'], usage['used_output_bytes']):
            raise ValueError('原任务明确累计配额已耗尽，保留已付音频与消耗后续作')
        remaining_seconds, remaining_bytes = narration_remaining(usage, limits, request=request)
        from app.creation.narration_pcm import narration_reference_facts
        reference_preparation=(pcm_preparation or {}).get('_narration_reference')
        if reference_preparation is None:
            reference_preparation = (request.resources.get('narration_reference') if request is not None else
                self.repository.creation_execution_jobs.creation_narration_reference(job.workspace_id, job.id, connection=conn))
            if reference_preparation is None and job.attempt == 0 and job.started_at is None:
                self.repository.creation_execution_jobs.creation_narration_source_binding(job.workspace_id, job.id, connection=conn)
        inputs,reference_input,reference_preparation=narration_reference_facts(
            self.repository, task, plan, reference_preparation, connection=conn)
        pronunciation = _pronunciation_version(_pronunciation_dictionary(entries=inputs.pronunciation_entries,
            workspace_id=task.workspace_id, person_profile_id=inputs.voice.person_profile_id, task_id=task.id))
        reference = Path(reference_input.source_path)
        stat = reference.stat()
        digest_reference = comparison_reference or reference_preparation
        saved = digest_reference['reference']
        manifest = {'script_id': script.id, 'language': script.language, 'voice': asdict(inputs.voice), 'pronunciation_version': pronunciation,
            'reference_input': saved,
            'reference': [saved['source_path'], saved['size_bytes'], saved['mtime_ns'], saved['ctime_ns']]}
        language = {'zh-CN': 'zh', 'en-US': 'en', 'zh-CN/en-US': 'zh-en'}[script.language]
        missing = None
        for ordinal, (section, segment) in enumerate(self.repository.section_inputs.iter_creation_narration_sections(
                task, script, connection=conn), 1):
            if segment is None or segment.status != 'ready':
                if missing is None:
                    missing = ordinal, section
                continue
            record = self.repository.narration_artifacts.get_narration_artifact(task.workspace_id,
                (segment.audio_reference or '').removeprefix('narration://artifact/'), connection=conn)
            if (segment.id != NarrationStageUseCase.segment_id(task.id, script.id, section.id)
                    or segment.text != section.content or segment.language != language
                    or (segment.voice_profile_id, segment.voice_version) != (inputs.voice.id, inputs.voice.version)
                    or segment.pronunciation_version != pronunciation or record is None
                    or (record.task_id, record.script_id, record.voice_profile_id, record.pronunciation_version)
                        != (task.id, script.id, inputs.voice.id, pronunciation)
                    or record.duration_seconds != segment.duration_seconds or record.sample_rate != segment.sample_rate):
                raise ValueError('已保存配音片段的文字、声音或发音版本不匹配，须先核对原产物')
            path = Path(record.audio_path)
            if record.audition_input_digest is not None:
                from app.creation.narration_artifacts import audition_source_digest
                if record.audition_input_digest != audition_source_digest(inputs.voice, reference_input, pronunciation, language):
                    raise PermissionError('已采用试听的原声线、授权或参考已变化，请核对原产物。')
            source_stat = path.stat()
            if source_stat.st_size <= 0:
                raise ValueError('已保存配音片段为空')
        common = {'input_contract': 'narration_units_v1', 'script_id': script.id,
            'narration_reference':digest_reference,
            'pronunciation_version': pronunciation,
            'voice_profile_id': inputs.voice.id, 'voice_version': inputs.voice.version,
            'model_id': plan.selected_voice.model_id, 'language': language,
            'parent_timeout_seconds': limits['parent_timeout_seconds'],
            'parent_max_output_bytes': limits['parent_max_output_bytes']}
        if missing is not None:
            ordinal, section = missing
            manifest['section'] = asdict(section)
            resources = {**common, 'kind': 'creation_narration', 'execution_mode': 'isolated_qwen3_tts',
                'narration_phase': 'segment', 'section_id': section.id, 'ordinal': ordinal,
                'segment_id': NarrationStageUseCase.segment_id(task.id, script.id, section.id),
                'text_chars': len(section.content) + len(inputs.voice.reference_text), 'section_count': 1,
                'reference_bytes': stat.st_size, 'duration_seconds': (plan.duration_target_seconds
                    if budget.input_scope == 'single_call_experiment_v1' else budget.max_duration_seconds),
                'max_output_bytes': finite_unit_limit(budget.max_output_bytes,
                    remaining_bytes if usage.get('scope') is not None else limits['parent_max_output_bytes']), 'threads': budget.max_threads,
                'timeout_seconds': finite_unit_limit(budget.max_timeout_seconds,
                    remaining_seconds if usage.get('scope') is not None else limits['parent_timeout_seconds'])}
            resources.update(narration_scope_fields(budget, task=task, inputs=inputs,
                reference=reference_input, language=language, max_output_bytes=resources['max_output_bytes'],
                runtime_facts=self.narration_runtime_facts,
                source_binding=(self.repository.creation_execution_jobs.creation_narration_source_binding(
                    job.workspace_id, job.id, connection=conn).payload
                    if budget.input_scope == 'single_call_prepared_v1' else None)))
            prefix = f'narration:segment:v1:{section.id}:'
        else:
            # Whole-source metadata is the original request's recovery proof.
            # Segment bodies are encoded one row at a time in this snapshot.
            from app.creation.narration_duration import narration_file_facts
            audio = self.narration_audio_budget
            ready_inputs, source_files, ordered_ids = [], [], []
            for section, segment in self.repository.section_inputs.iter_creation_narration_sections(task, script, connection=conn):
                record = self.repository.narration_artifacts.get_narration_artifact(task.workspace_id,
                    segment.audio_reference.removeprefix('narration://artifact/'), connection=conn)
                facts = narration_file_facts(record)
                ordered_ids.append(section.id)
                ready_inputs.append({'reference': segment.audio_reference, 'size_bytes': facts[2],
                    'duration_seconds': record.duration_seconds, 'sample_rate': record.sample_rate, 'channels': 1, 'uses': 1})
                source_files.append(facts)
            if audio is None or not ready_inputs:
                raise ValueError('配音合并缺少全部ready片段或独立CPU音频预算')
            manifest['source_files'] = source_files
            from app.creation.narration_pcm import pcm_manifest_digest
            def segments():
                return (segment for _, segment in self.repository.section_inputs.iter_creation_narration_sections(
                    task, script, connection=conn))
            source_digest = pcm_manifest_digest(manifest, segments())
            resources = self.pcm_resources(conn, job, common, ready_inputs, source_files,
                source_digest, ordered_ids, limits, plan, pcm_preparation=pcm_preparation, request=request,
                review_duration=plan.presenter_selection is not None
                    or plan.material_selection_mode == "source_order" or self.segments is None)
            return 'narration:merge:v1:' + pcm_manifest_digest(manifest, segments(), resources=resources), resources
        digest = hashlib.sha256(json.dumps([manifest, resources], sort_keys=True, default=str).encode()).hexdigest()
        return prefix + digest, resources

    def pcm_resources(self, conn, job, common, ready_inputs, source_files, source_digest, ordered_ids, limits, plan, *,
                      pcm_preparation=None, request=None, review_duration=False):
        from app.creation.narration_pcm import prepare_sources, prepared_source_facts, work_baseline
        audio = self.narration_audio_budget
        checkpoint = self.repository.narration_checkpoints.creation_narration_merge_checkpoint(job.workspace_id, job.id, connection=conn)
        covered = len(checkpoint['section_ids']) if checkpoint else 0
        if checkpoint and (checkpoint['source_digest'] != source_digest
                or checkpoint['section_ids'] != ordered_ids[:covered] or covered >= len(ordered_ids)
                or 'pcm' not in checkpoint):
            raise RecoveryBlocked('原PCM检查点不属于当前完整来源，须查询原请求')
        if audio.max_input_count < 2 and len(ordered_ids) > 1:
            raise ValueError('原CPU音频输入预算不足以追加两个实际输入')
        slots = audio.max_input_count - int(covered > 0)
        count = min(slots, len(ordered_ids) - covered)
        if request is not None and request.resources.get('execution_mode') == 'cpu_pcm_wav_assembly':
            # A persisted unit owns its original prefix even when a later unit can use more slots.
            sealed_ids = request.resources.get('merge_section_ids', [])
            count = len(sealed_ids) - covered
            if (not 1 <= count <= slots or sealed_ids != ordered_ids[:covered + count]
                    or request.resources.get('merge_source_digest') != source_digest
                    or request.resources.get('input_count') != count + int(covered > 0)):
                raise RecoveryBlocked('原PCM批次不属于当前来源、检查点或显式输入预算')
        if pcm_preparation is None:
            if conn.in_transaction:
                raise RecoveryBlocked('PCM格式准备必须在原动作的写事务外完成')
            pcm_preparation=prepare_sources(item[1] for item in source_files)
        original_sources=[prepared_source_facts(item[1],pcm_preparation) for item in source_files]
        if review_duration:
            from app.creation.narration_duration import narration_files_digest, timing_summary
            measured = [item["pcm_frames"] / 24000 for item in original_sources]
            timeline_durations = [max(seconds, item["duration_seconds"])
                for seconds, item in zip(measured, ready_inputs, strict=True)]
            timing = timing_summary(measured, len(ordered_ids), plan.duration_target_seconds,
                timeline_durations=timeline_durations)
            if timing["exceeds_target"]:
                raise NarrationDurationReviewRequired(timing, narration_files_digest(source_files))
        sources=original_sources[covered:covered+count]
        if not sources:
            raise RecoveryBlocked('原PCM检查点没有可追加的片段')
        work = Path(source_files[0][1]).parent / ('.pcm-job-' + hashlib.sha256(job.id.encode()).hexdigest()[:24]) / 'narration.wav'
        usage = self.repository.narration_units.creation_narration_usage(job.workspace_id,job.id,connection=conn)
        absolute = finite_unit_limit(audio.max_output_bytes, limits['parent_max_output_bytes'])
        remaining_seconds, remaining_bytes = narration_remaining(usage, limits, request=request)
        baseline = work_baseline(work, checkpoint['pcm'] if checkpoint else None,
            finite_unit_limit(audio.max_output_bytes, remaining_bytes),absolute,
            sum(item['pcm_frames']*2 for item in sources))
        covered_after = covered + len(sources)
        receipt_key = hashlib.sha256(json.dumps([source_digest,ordered_ids[:covered_after],baseline],sort_keys=True).encode()).hexdigest()[:24]
        baseline['receipt_path'] = str(work.parent / ('receipt-'+receipt_key+'.json'))
        inputs = ready_inputs[covered:covered_after]
        if covered:
            inputs = [{'reference':str(work),'size_bytes':baseline['committed_pcm_bytes']+44,
                'duration_seconds':baseline['committed_pcm_bytes']/48000,'sample_rate':24000,'channels':1,'uses':1},*inputs]
        resources = {**common,'kind':'task_audio','execution_mode':'cpu_pcm_wav_assembly','narration_phase':'merge',
            'merge_source_digest':source_digest,'merge_section_ids':ordered_ids[:covered_after],
            'merge_final':covered_after==len(ordered_ids),'pcm_assembly':baseline,'pcm_sources':sources,
            'pcm_original_sources':original_sources,
            'pcm_source_identities':[{'path':item['path'],**pcm_preparation[item['path']]['identity']} for item in original_sources],
            'input_policy':'fixed_pcm_header','inputs':inputs,'input_count':len(inputs),
            'input_bytes':sum(item['size_bytes'] for item in inputs),
            'source_duration_limit_seconds':audio.max_source_duration_seconds,
            'output_duration_limit_seconds':plan.duration_target_seconds,
            'source_sample_rate_limit':audio.max_sample_rate,'source_channels_limit':audio.max_channels,
            'output_sample_rate_limit':24000,'output_channels_limit':1,
            'max_output_bytes':absolute,'threads':audio.max_threads,
            # Re-entry retains this request's sealed single-unit ceiling. The
            # original parent remainder is freshly clamped at unit start; its
            # settled elapsed time must not change the persisted unit identity.
            'timeout_seconds':finite_unit_limit(audio.max_timeout_seconds,
                request.resources['timeout_seconds'] if request is not None
                    and request.resources.get('execution_mode') == 'cpu_pcm_wav_assembly' else remaining_seconds)}
        if (sum(item['duration_seconds'] for item in inputs)>plan.duration_target_seconds
                or audio_resource_refusal(resources,audio) is not None):
            raise ValueError('原PCM追加超出已有CPU音频预算')
        return resources

    def prepare_pcm_sources(self, job, *, generated=None, section_id=None):
        from app.creation.narration_pcm import prepare_sources, narration_reference_facts
        paths=[]
        with self.repository.execution_inputs.creation_execution_read() as conn:
            snapshot = self.repository.execution_inputs.read_creation_execution_snapshot(job.workspace_id, job.task_id, connection=conn)
            task, plan = snapshot.task, snapshot.plan
            if generated is None and job.kind == NARRATION_EDIT_KIND:
                candidate = self.repository.narration_checkpoints.narration_edit_generated(job.workspace_id, job.id, connection=conn)
                if candidate is not None:
                    generated = self.repository.narration_artifacts.get_narration_artifact(job.workspace_id, candidate['cache_key'], connection=conn)
                    section_id = self.repository.narration_records.get_narration_segment(job.workspace_id, job.task_id,
                        candidate['segment_id'], connection=conn).source_section_id
            for _, segment in self.repository.section_inputs.iter_creation_narration_sections(
                    task, snapshot.script_header, connection=conn):
                if segment is None or segment.status!='ready' or generated is not None and segment.source_section_id==section_id:
                    continue
                record=self.repository.narration_artifacts.get_narration_artifact(job.workspace_id,
                    segment.audio_reference.removeprefix('narration://artifact/'),connection=conn)
                if record is None:
                    raise RecoveryBlocked('原PCM来源产物已丢失')
                paths.append(record.audio_path)
        if generated is not None:
            paths.append(generated.audio_path)
        _,_,reference=narration_reference_facts(self.repository,task,plan)
        return {**prepare_sources(paths),'_narration_reference':reference}

    def persisted_pcm_sources(self,request,conn):
        row=conn.execute('SELECT workspace_id,owner_id,input_digest,unit_key,resources_json FROM device_work_requests WHERE id=?',
            (request.id,)).fetchone()
        if row is None or (row['workspace_id'],row['owner_id'],row['input_digest'],row['unit_key'],json.loads(row['resources_json']))!=(
                request.workspace_id,request.owner_id,request.input_digest,request.unit_key,request.resources):
            raise RecoveryBlocked('PCM格式依据不属于原持久请求')
        resources=request.resources
        if 'pcm_source_identities' not in resources:
            raise RecoveryBlocked('原PCM请求缺少已核验的来源文件身份')
        identities={item['path']:{key:item[key] for key in ('device','inode')} for item in resources['pcm_source_identities']}
        if set(identities)!={item['path'] for item in resources['pcm_original_sources']}:
            raise RecoveryBlocked('原PCM来源身份与格式依据不一致')
        return {**{item['path']:{'facts':dict(item),'identity':identities[item['path']]}
            for item in resources['pcm_original_sources']},'_narration_reference':resources['narration_reference']}

    def pcm_assembly_baseline(self, request, conn, *, original_recovery=False):
        if not conn.in_transaction:
            with self.repository.execution_inputs.creation_execution_read() as reader:
                return self.pcm_assembly_baseline(request, reader, original_recovery=original_recovery)
        if request.resources.get('execution_mode') != 'cpu_pcm_wav_assembly':
            raise RecoveryBlocked('原请求不是PCM组装许可')
        job = self.repository.job_records.get_job_run(request.workspace_id, request.owner_id, connection=conn)
        if job.kind == KIND:
            job, snapshot, event = self._snapshot_facts(conn, request.workspace_id, request.owner_id)
            task, script, plan = snapshot.task, snapshot.script_header, snapshot.plan
            if self._check_facts(job, task, event, script, plan, 'narration', request.member_id,
                    revision=snapshot.input_digest) != 'ready':
                raise RecoveryBlocked('原PCM作业的固定文案或制作输入已变化')
        else:
            job, snapshot, event = self._snapshot_facts(conn, request.workspace_id, request.owner_id)
            task, script, plan = snapshot.task, snapshot.script_header, snapshot.plan
        key,resources = (self.narration_edit_facts(job,task,event,plan,connection=conn,request=request,original_recovery=original_recovery)
            if job.kind == NARRATION_EDIT_KIND else self.narration_unit_facts(conn,job,task,script,plan,request=request,original_recovery=original_recovery))
        if key != request.unit_key or resources != request.resources:
            raise RecoveryBlocked('原PCM请求与Job检查点、累计用量不符')
        return resources['pcm_assembly']

    def migrate_narration_request(self, conn, old, actor, *, source_preparation, write_guard=None):
        from app.creation.narration_pcm import verify_narration_source
        current = self.repository.job_records.get_job_run(old.workspace_id, old.owner_id, connection=conn)
        revision = None
        if current.kind == NARRATION_EDIT_KIND:
            job, snapshot, event = self._snapshot_facts(conn, old.workspace_id, old.owner_id)
            task, script, plan, revision = snapshot.task, snapshot.script_header, snapshot.plan, snapshot.input_digest
        else:
            job, task, event, script, plan = self._facts(conn, old.workspace_id, old.owner_id)
        if write_guard is not None:
            write_guard(conn)
        original = CreationExecutionActor.from_event(job.workspace_id, event)
        usage = self.repository.narration_units.creation_narration_usage(job.workspace_id, job.id, connection=conn)
        binding = self.repository.creation_execution_jobs.creation_narration_source_binding(job.workspace_id, job.id, connection=conn)
        stage = 'narration' if job.kind == KIND else 'narration_edit'
        if original != actor or self.authorization_verdict(task, original, stage, connection=conn) != 'ready':
            raise PermissionError('原配音身份或任务授权不可核实')
        if (old.input_digest != job.input_digest or job.attempt != 0 or job.started_at is not None
                or usage['unsettled'] or usage['used_seconds'] != 0 or usage['used_output_bytes'] != 0
                or binding.payload['actor'] != original.identity_payload()
                or conn.execute("SELECT 1 FROM task_events WHERE workspace_id=? AND job_id=? AND event_type IN "
                    "('task_execution_unit_started','creation_narration_unit_started','creation_narration_edit_generated') LIMIT 1",
                    (job.workspace_id, job.id)).fetchone()):
            raise RecoveryBlocked('原配音输入、产物或未执行事实不匹配，不能自动转换')
        verify_narration_source(self.repository, task, plan, source_preparation, connection=conn)
        preparation = {'_narration_reference': source_preparation['narration_reference']}
        if job.kind == 'creation_task_segment_revision':
            if job.status != 'queued' or self.segments is None:
                raise RecoveryBlocked('原段配音不在未执行排队边界')
            from app.profile_reference_media import ProfileReferenceInput
            key = self.segments.revision_key(job, ProfileReferenceInput(**source_preparation['narration_reference']['reference']))
            intent = SubmissionIntent(job.workspace_id, DEVICE_OWNER_TYPE, job.id, job.input_digest, key, old.policy)
            trusted = self.segments.verify_submission(intent, actor, self, connection=conn,
                reference_preparation=source_preparation['narration_reference'], original_request=old)
            if (old.unit_key != self.segments.revision_key(job, ProfileReferenceInput(**old.resources['narration_reference']['reference']))
                    or {key:value for key,value in old.resources.items() if key != 'narration_reference'} !=
                    {key:value for key,value in trusted.resources.items() if key != 'narration_reference'}):
                raise RecoveryBlocked('原段配音的其他输入或预算已变化')
            return intent, trusted
        if self._check_facts(replace(job, status='queued'), task, event, script, plan, stage, old.member_id, revision=revision) != 'ready':
            raise RecoveryBlocked('原配音业务依赖已变化')
        if job.kind == KIND:
            if (task.narration_cache_key is not None
                    or self.repository.narration_records.list_narration_segments(task.workspace_id, task.id, script.id, connection=conn)):
                raise RecoveryBlocked('原制作已经产生配音，不能按未执行恢复')
            if old.unit_key.count(':') == 1:
                original_key, original_resources = creation_stage_facts(self.repository, task, script, plan, 'narration',
                    self.narration_budget, self.montage_budget, reference_preparation=source_preparation['narration_reference'],
                    comparison_reference=binding.payload['narration_reference'])
            else:
                original_key, original_resources = self.narration_unit_facts(conn, job, task, script, plan,
                    pcm_preparation=preparation, comparison_reference=old.resources['narration_reference'])
            if (original_key, original_resources) != (old.unit_key, old.resources):
                raise RecoveryBlocked('原配音其他输入或预算已变化，来源重验证不能改写')
            self.repository.creation_execution_jobs.requeue_ungranted_narration_job(job.workspace_id, job.id, old.id, connection=conn)
            job, task, event, script, plan = self._facts(conn, old.workspace_id, old.owner_id)
            key, resources = self.narration_unit_facts(conn, job, task, script, plan, pcm_preparation=preparation)
        else:
            if job.status != 'queued':
                raise RecoveryBlocked('原局部配音不在未执行排队边界')
            original_key, original_resources = self.narration_edit_facts(job, task, event, plan, connection=conn,
                pcm_preparation=preparation, comparison_reference=old.resources['narration_reference'])
            if (original_key, original_resources) != (old.unit_key, old.resources):
                raise RecoveryBlocked('原局部配音的其他产物或依赖已变化')
            key, resources = self.narration_edit_facts(job, task, event, plan, connection=conn, pcm_preparation=preparation)
        if resources['text_chars'] > self.narration_budget.max_text_chars:
            raise ValueError('单次正文与参考仍超出受控实验上限，不能转换后执行')
        intent = SubmissionIntent(job.workspace_id, DEVICE_OWNER_TYPE, job.id, job.input_digest, key, old.policy)
        return intent, self.verify_submission(intent, actor, connection=conn, pcm_preparation=preparation)

    def resume_narration_request(self, conn, request, actor, *, write_guard=None):
        if write_guard is not None:
            write_guard(conn)
        job, snapshot, event = self._snapshot_facts(conn, request.workspace_id, request.owner_id)
        if CreationExecutionActor.from_event(job.workspace_id, event) != actor:
            raise PermissionError('不能继续其他成员的原配音作业')
        self.repository.narration_units.resume_creation_narration_job(job.workspace_id, job.id, connection=conn)
        intent = SubmissionIntent(job.workspace_id, DEVICE_OWNER_TYPE, job.id, job.input_digest, request.unit_key, request.policy)
        preparation=self.persisted_pcm_sources(request,conn) if request.resources.get('execution_mode')=='cpu_pcm_wav_assembly' else None
        return self.verify_submission(intent, actor, connection=conn,pcm_preparation=preparation,request=request)

    def edit_facts(self, job, task, event, plan, *, connection=None):
        proposal = self.repository.edit_records.get_edit_proposal(job.workspace_id, event["edit_proposal_id"], connection=connection)
        return person_edit_stage_facts(self.repository, task, proposal, plan,
                                      self.presenter_budget, self.presenter_models, connection=connection)

    def narration_edit_facts(self, job, task, event, plan, *, connection=None, request=None, original_recovery=False, pcm_preparation=None, comparison_reference=None):
        with self.repository.execution_inputs.creation_execution_read(connection) as conn:
            if pcm_preparation is None and request is not None and request.resources.get('execution_mode')=='cpu_pcm_wav_assembly':
                pcm_preparation=self.persisted_pcm_sources(request,conn)
            proposal = self.repository.edit_records.get_edit_proposal(job.workspace_id,event['edit_proposal_id'], connection=conn)
            reference = (pcm_preparation or {}).get('_narration_reference')
            if reference is None:
                if request is not None:
                    reference = request.resources.get('narration_reference')
                elif conn.execute('SELECT 1 FROM task_events WHERE workspace_id=? AND id=?',
                        (job.workspace_id, f'event_{job.id}_start')).fetchone():
                    reference = self.repository.creation_execution_jobs.creation_narration_reference(job.workspace_id, job.id, connection=conn)
                    if reference is None and job.attempt == 0 and job.started_at is None:
                        self.repository.creation_execution_jobs.creation_narration_source_binding(job.workspace_id, job.id, connection=conn)
            key,resources = narration_edit_stage_facts(self.repository,task,proposal,plan,self.narration_budget,
                reference_preparation=reference, comparison_reference=comparison_reference, connection=conn,
                narration_runtime_facts=self.narration_runtime_facts,
                source_binding=(self.repository.creation_execution_jobs.creation_narration_source_binding(
                    job.workspace_id, job.id, connection=conn).payload
                    if self.narration_budget is not None and self.narration_budget.input_scope == 'single_call_prepared_v1' else None))
            if self.narration_budget.input_scope not in {'single_call_experiment_v1', 'single_call_prepared_v1'} or self.narration_audio_budget is None:
                raise ValueError('局部配音缺少明确单次范围或独立PCM预算')
            usage = self.repository.narration_units.creation_narration_usage(job.workspace_id,job.id,connection=conn)
            if usage['unsettled'] and (request is None or len(usage['unsettled']) != 1
                    or usage['unsettled'][0]['usage_id'] != f'{request.id}:{request.last_grant_generation}'
                    or not original_recovery and request.state not in {'granted','yield_requested'}):
                raise RecoveryBlocked('原局部配音用量未知，须先查询同一Job')
            limits = narration_limits(usage, self.narration_budget)
            remaining_seconds, remaining_bytes = narration_remaining(usage, limits, request=request)
            common = {'input_contract':'narration_units_v1','script_id':task.confirmed_script_id,
                'narration_reference':resources['narration_reference'],
                'parent_timeout_seconds':limits['parent_timeout_seconds'],
                'parent_max_output_bytes':limits['parent_max_output_bytes']}
            candidate = self.repository.narration_checkpoints.narration_edit_generated(job.workspace_id,job.id,connection=conn)
            if candidate is None:
                return key,{**resources,**common,'narration_phase':'segment_edit',
                    'input_scope':self.narration_budget.input_scope,
                    'max_output_bytes':finite_unit_limit(resources['max_output_bytes'], remaining_bytes),
                    'timeout_seconds':finite_unit_limit(resources['timeout_seconds'], remaining_seconds)}
            if candidate['source_key'] != key:
                raise RecoveryBlocked('局部配音候选的原版本或来源已变化')
            target = self.repository.narration_artifacts.get_narration_artifact(job.workspace_id,candidate['cache_key'],connection=conn)
            script, _ = self.repository.script_records.read_execution_script_metadata(conn, task.workspace_id, task.confirmed_script_id)
            files,ready,ordered_ids = [],[],[]
            for section, segment in self.repository.section_inputs.iter_creation_narration_sections(task, script, connection=conn):
                ordered_ids.append(section.id)
                record = target if segment.id == candidate['segment_id'] else self.repository.narration_artifacts.get_narration_artifact(
                    job.workspace_id,segment.audio_reference.removeprefix('narration://artifact/'),connection=conn)
                if record is None or record.task_id != task.id or record.script_id != script.id:
                    raise RecoveryBlocked('局部配音候选或其他原片段已丢失')
                path=Path(record.audio_path)
                info=path.stat()
                files.append([record.cache_key,str(path.resolve()),info.st_size,info.st_mtime_ns,info.st_ctime_ns])
                ready.append({'reference':self.repository.narration_artifacts.narration_artifact_reference(record.cache_key),
                    'size_bytes':info.st_size,'duration_seconds':record.duration_seconds,
                    'sample_rate':record.sample_rate,'channels':1,'uses':1})
            source_digest = hashlib.sha256(json.dumps([key,files],sort_keys=True).encode()).hexdigest()
            resources = self.pcm_resources(conn,job,common,ready,files,source_digest,
                ordered_ids,limits,plan,pcm_preparation=pcm_preparation,request=request)
            digest=hashlib.sha256(json.dumps(resources,sort_keys=True).encode()).hexdigest()
            return 'narration_edit:pcm:'+digest,resources

    def person_valid(self, task, *, connection=None):
        with self.repository.execution_inputs.creation_execution_read(connection) as conn:
            snapshot = self.repository.execution_inputs.read_creation_execution_snapshot(task.workspace_id, task.id, connection=conn)
            valid = True
            for segment, request in iter_presenter_inputs(self.repository, snapshot.task,
                    snapshot.script_header, snapshot.plan, self.presenter_models, connection=conn):
                if current_presenter_render(self.repository, snapshot.task, segment, request,
                        self.resolve_presenter_output, connection=conn) is None:
                    valid = False
            return valid

    def _snapshot_facts(self, conn, workspace_id, job_id):
        job = self.repository.job_records.get_job_run(workspace_id, job_id, connection=conn)
        event = self.repository.execution_records.get_task_event(workspace_id, f'event_{job.id}_start', connection=conn)
        if event.task_id != job.task_id or event.job_id != job.id:
            raise KeyError('创作任务或开始记录不存在')
        snapshot = self.repository.execution_inputs.read_creation_execution_snapshot(workspace_id, job.task_id, connection=conn)
        return job, snapshot, self.repository.creation_execution_jobs.creation_execution_input(workspace_id, job.id, connection=conn)

    def _facts(self, conn: sqlite3.Connection, workspace_id: str, job_id: str):
        row = conn.execute(
            "SELECT * FROM job_runs WHERE workspace_id=? AND id=?", (workspace_id, job_id)
        ).fetchone()
        if row is None:
            raise KeyError(job_id)
        job = self.repository.job_records.job_run_from_row(row)
        task_row = conn.execute(
            "SELECT payload FROM creation_tasks WHERE workspace_id=? AND id=?",
            (workspace_id, job.task_id),
        ).fetchone()
        event_row = conn.execute(
            "SELECT payload_json FROM task_events WHERE workspace_id=? AND id=? AND task_id=? AND job_id=?",
            (workspace_id, f"event_{job.id}_start", job.task_id, job.id),
        ).fetchone()
        if task_row is None or event_row is None:
            raise KeyError("创作任务或开始记录不存在")
        task = creation_task_from_payload(json.loads(task_row["payload"]))
        event = self.repository.creation_execution_jobs.creation_execution_input(workspace_id, job.id, connection=conn)
        plan_row = conn.execute(
            "SELECT payload, visibility FROM creation_plans WHERE workspace_id=? AND id=?",
            (workspace_id, task.plan_id),
        ).fetchone()
        if plan_row is None:
            raise KeyError("已确认方案不存在")
        plan_payload = json.loads(plan_row["payload"])
        plan_payload["visibility"] = str(plan_row["visibility"])
        plan = self.repository.plan_records.creation_plan_from_payload(plan_payload)
        if plan.source_media is not None:
            from app.creation.execution_input import validate_execution_relationships
            validate_execution_relationships(task, None, plan)
            return job, task, event, None, plan
        script_row = conn.execute(
            "SELECT payload FROM creation_task_scripts WHERE workspace_id=? AND id=? AND task_id=?",
            (workspace_id, event.get("script_id"), job.task_id),
        ).fetchone()
        if script_row is None:
            raise KeyError("已确认文案不存在")
        script = self.repository.script_records._creation_task_script_from_payload(json.loads(script_row["payload"]), connection=conn)
        return job, task, event, script, plan

    def verify_submission(self, intent: SubmissionIntent, actor: object, *, connection=None, pcm_preparation=None, request=None) -> VerifiedWork:
        if intent.unit_key.startswith('native_command:') and self.native_case is not None:
            return self.native_case.verify_submission(intent,actor,self,connection=connection)
        if intent.unit_key.startswith(('segment_video:', 'segment_revision:')) and self.segments is not None:
            return self.segments.verify_submission(intent,actor,self,connection=connection)
        if intent.unit_key.startswith("cover:") and self.cover is not None:
            return self.cover.verify_submission(intent, actor)
        if intent.unit_key.startswith("task_media:") and self.task_media is not None:
            return self.task_media.verify_submission(intent, actor, connection=connection)
        if (not isinstance(actor, CreationExecutionActor) or not actor.member_id
                or actor.workspace_id != intent.workspace_id or intent.owner_type != DEVICE_OWNER_TYPE):
            raise PermissionError("制作执行身份未知或工作区不匹配")
        def current_facts(conn):
            job, snapshot, event = self._snapshot_facts(conn, intent.workspace_id, intent.owner_id)
            if intent.input_digest != job.input_digest:
                raise PermissionError("制作输入摘要不匹配")
            task, script, plan = snapshot.task, snapshot.script_header, snapshot.plan
            stage = intent.unit_key.split(":", 1)[0]
            if (event.get('operation') == 'render_current' and event.get('render_generation_id') is None
                    and intent.unit_key != event['render_unit_key']):
                raise PermissionError('重新输出必须沿本次明确绑定的原成片单元')
            verdict = self._check_facts(job, task, event, script, plan, stage, actor.member_id,
                revision=snapshot.input_digest, connection=conn)
            try:
                original = CreationExecutionActor.from_event(job.workspace_id, event)
            except (ValueError, KeyError, TypeError, AttributeError):
                raise PermissionError("制作作业持久身份无法复核") from None
            if actor != original:
                raise PermissionError("制作作业原身份不匹配")
            _verify_edit_origin(job, task, event, original, self.source_verifier, connection=conn)
            return job, snapshot, event, stage, original, verdict

        if self.task_authorizations is not None and connection is None:
            with self.repository.execution_inputs.creation_execution_read() as reader:
                _, observed, _, _, original, verdict = current_facts(reader)
            # ensure may persist the first authorization via another connection.
            # Release the observation first, then verify fresh facts below.
            if verdict == "ready":
                self.task_authorizations.ensure(observed.task, original)
        if (connection is None and pcm_preparation is None and request is None
                and intent.unit_key.startswith('narration:merge:v1:')):
            # External submission has no completion transaction's prepared WAV
            # facts. Qualify outside the snapshot, then recheck current facts.
            with self.repository.execution_inputs.creation_execution_read() as reader:
                observed_job, observed, _, observed_stage, original, verdict = current_facts(reader)
                if verdict != 'ready' or self.authorization_verdict(
                        observed.task, original, observed_stage, connection=reader) != 'ready':
                    raise PermissionError('原PCM提交的身份或制作输入不可用')
            pcm_preparation = self.prepare_pcm_sources(observed_job)
        with self.repository.execution_inputs.creation_execution_read(connection) as conn:
            job, snapshot, event, stage, original, verdict = current_facts(conn)
            task, script, plan = snapshot.task, snapshot.script_header, snapshot.plan
            if (verdict == "ready" and self.task_authorizations is not None
                    and connection is None and stage == "person_edit"):
                proposal = self.repository.edit_records.get_edit_proposal(job.workspace_id, event["edit_proposal_id"], connection=conn)
                target = proposal.operation["payload"]
                authorization = self.repository.task_authorization_records.get_task_authorization(task.workspace_id, task.id, connection=conn)
                if f"{target['person_profile_id']}:{target['person_version']}" not in authorization.resource_scope.get("persons", []):
                    raise PermissionError("新人物不在原任务授权范围内，需要实时核实新的资源授权")
            if self.authorization_verdict(task, original, stage, connection=conn) != "ready":
                raise PermissionError("原任务授权未就绪、已到期或不包含本次操作")
            if verdict == "ready" and job.kind == NARRATION_EDIT_KIND:
                key, resources = self.narration_edit_facts(job, task, event, plan, connection=conn, pcm_preparation=pcm_preparation, request=request)
                if intent.unit_key != key:
                    raise PermissionError("配音编辑输入已变化，请重新安排")
            elif verdict == "ready" and job.kind == PERSON_EDIT_KIND:
                key, resources = self.edit_facts(job, task, event, plan, connection=conn)
                if intent.unit_key != key:
                    raise PermissionError("人物编辑输入已变化，请重新安排")
            elif verdict == "ready" and stage == "render":
                key, resources = self.render_facts(conn, task, plan, actor=original, request=request, job=job)
                if intent.unit_key != key:
                    raise PermissionError("故事板或源文件已变化，请重新安排成片")
            elif verdict == 'ready' and stage == 'narration' and intent.unit_key.startswith(('narration:segment:v1:', 'narration:merge:v1:')):
                key, resources = self.narration_unit_facts(conn, job, task, script, plan, pcm_preparation=pcm_preparation, request=request)
                if key != intent.unit_key:
                    raise PermissionError('配音下一单元或输入版本已变化')
            elif verdict == "ready" and (
                (stage == "narration" and self.narration_budget is not None)
                or (stage == "montage_plan" and self.montage_budget is not None)
                or stage == "person_render"
            ):
                # Whole-stage legacy consumers still require their full DTO.
                if stage not in {'montage_plan', 'person_render'}:
                    _, _, _, script, _ = self._facts(conn, intent.workspace_id, intent.owner_id)
                key, resources = (self.stage_facts(task, script, plan, stage, connection=conn)
                    if connection is not None or stage in {'montage_plan', 'person_render'} else self.stage_facts(task, script, plan, stage))
                if key != intent.unit_key:
                    raise PermissionError("制作阶段输入已变化，请重新安排")
            else:
                resources = {"kind": f"creation_{stage}"}
        if verdict != "ready":
            raise PermissionError(f"制作单元当前不可提交：{verdict}")
        return VerifiedWork(
            workspace_id=job.workspace_id, owner_type=DEVICE_OWNER_TYPE,
            owner_id=job.id, input_digest=job.input_digest, unit_key=intent.unit_key,
            member_id=actor.member_id, work_class=("preview_dependency" if job.kind == NARRATION_EDIT_KIND else "normal_make"),
            resources=resources,
        )

    def _check_facts(self, job, task, event, script, plan, stage: str, member_id: str | None, *, revision=None, connection=None, request_id=None) -> str:
        if (not member_id or event.get("member_id") != member_id
                or job.workspace_id != task.workspace_id or job.task_id != task.id
                or plan.workspace_id != job.workspace_id
                or script is not None and (script.workspace_id != job.workspace_id or script.task_id != job.task_id)):
            return "unauthorized"
        if event.get('render_generation_id') is not None and (
                stage != 'render' or task.current_timeline_version_id != event['render_input_timeline_version_id']):
            from app.creation.render_generation import published_render_request
            if (stage != 'render' or connection is None or
                    not published_render_request(self.repository, connection, job, task, request_id=request_id)):
                return 'stale'
        if plan.source_media is not None:
            from app.creation.execution_input import validate_execution_relationships
            try:
                validate_execution_relationships(task, script, plan)
            except ValueError:
                return 'stale'
            if task.owner_user_id != (event.get('user_id') or member_id):
                return 'unauthorized'
            if (job.kind != KIND or stage != 'render' or job.status not in {'queued', 'interrupted', 'running'}
                    or event.get('input_digest') != job.input_digest or 'script_id' not in event or event['script_id'] is not None
                    or event.get('plan_id') != task.plan_id
                    or event.get('operation') not in {None, 'render_current'}
                    or (revision if revision is not None else revision_digest(None, plan)) != job.input_digest):
                return 'stale'
            return 'ready'
        if script is None:
            return 'stale'
        if job.kind in {PERSON_EDIT_KIND, NARRATION_EDIT_KIND}:
            expected_stage = "narration_edit" if job.kind == NARRATION_EDIT_KIND else "person_edit"
            if (stage != expected_stage or job.status not in {"queued", "interrupted", "running"}
                    or event.get("input_digest") != job.input_digest
                    or event.get("script_id") != script.id or event.get("plan_id") != task.plan_id
                    or task.confirmed_script_id != script.id or script.selection_status != "confirmed"
                    or plan.creation_task_id != task.id or plan.status != "confirmed"
                    or event.get("revision_digest") != (revision if revision is not None else revision_digest(script, plan))):
                return "stale"
            proposal = self.repository.edit_records.get_edit_proposal(job.workspace_id, event["edit_proposal_id"], connection=connection)
            if job.kind == NARRATION_EDIT_KIND:
                actor = CreationExecutionActor.from_event(job.workspace_id, event)
                if task.owner_user_id != (actor.user_id or actor.member_id):
                    return "unauthorized"
                return "ready" if narration_edit_digest(proposal.operation) == job.input_digest else "stale"
            return "ready" if person_edit_digest(proposal.operation) == job.input_digest else "stale"
        if (job.kind != KIND or stage not in DEVICE_STAGES or job.status not in {"queued", "interrupted", "running"}
                or event.get("input_digest") != job.input_digest
                or event.get("script_id") != script.id or event.get("plan_id") != task.plan_id
                or task.confirmed_script_id != script.id or script.selection_status != "confirmed"
                or plan.creation_task_id != task.id or plan.status != "confirmed"
                or (plan.selected_voice is None and (
                    plan.presenter_share_target != 0
                    or task.narration_cache_key is None
                    or (recording := self.repository.narration_artifacts.get_narration_artifact(
                        task.workspace_id, task.narration_cache_key, connection=connection
                    )) is None or recording.source_kind != "recorded"
                ))
                or (revision if revision is not None else revision_digest(script, plan)) != job.input_digest):
            return "stale"
        if event.get("operation") == "render_current" and stage != "render":
            return "dependency"
        if event.get("operation") == "regenerate_storyboard":
            from app.creation.storyboard_regeneration import request_current
            try:
                if stage != "montage_plan" or not request_current(self.repository, task, event, connection=connection):
                    return "stale"
            except (KeyError, OSError, ValueError):
                return "dependency"
        return "ready"

    def _completed_narration(self, job, task, script, conn):
        if script is None or not task.narration_cache_key:
            return False
        artifact = self.repository.narration_artifacts.get_narration_artifact(job.workspace_id, task.narration_cache_key, connection=conn)
        header, _ = self.repository.script_records.read_execution_script_metadata(conn, task.workspace_id, script.id)
        count, valid = 0, True
        for _, segment in self.repository.section_inputs.iter_creation_narration_sections(task, header, connection=conn):
            count += 1
            valid = valid and segment is not None and segment.status == 'ready' and bool(segment.audio_reference)
        return (artifact is not None and artifact.task_id == task.id and artifact.script_id == header.id
            and Path(artifact.audio_path).is_file() and count > 0 and count == header.sections_total_count and valid)

    def _resumable_montage_request(self, request, job, task, script, conn):
        if (job.kind != KIND or job.status != 'failed' or task.stage != 'montage'
                or request.state != 'failed' or not request.unit_key.startswith('montage_plan:')
                or request.owner_type != DEVICE_OWNER_TYPE or request.owner_id != job.id
                or request.workspace_id != job.workspace_id or request.input_digest != job.input_digest
                or not self._completed_narration(job, task, script, conn)):
            return False
        rows = conn.execute("SELECT id FROM device_work_requests WHERE workspace_id=? AND owner_type=? "
            "AND owner_id=? AND state='failed' AND unit_key LIKE 'montage_plan:%'",
            (job.workspace_id, DEVICE_OWNER_TYPE, job.id)).fetchall()
        return len(rows) == 1 and rows[0]['id'] == request.id

    def check_current(self, request: WorkRequest, conn: sqlite3.Connection):
        # Task-media observes its own sealed request and external sources;
        # its local commit check owns the later transaction snapshot.
        if request.unit_key.startswith("task_media:") and self.task_media is not None:
            return self.task_media.check_current(request, conn)
        # Scheduler observations also supply idle read connections. Own the
        # snapshot for those observations; never replace an active write txn.
        if not conn.in_transaction:
            with self.repository.execution_inputs.creation_execution_read() as reader:
                return self.check_current(request, reader)
        if request.unit_key.startswith('native_command:') and self.native_case is not None:
            return self.native_case.check_current(request,conn,self)
        if request.unit_key.startswith(('segment_video:', 'segment_revision:')) and self.segments is not None:
            return self.segments.check_current(request,conn,self)
        if request.unit_key.startswith("cover:") and self.cover is not None:
            return self.cover.check_current(request, conn)
        if (request.owner_type != DEVICE_OWNER_TYPE
                or request.source_refs or not request.member_id):
            return "unauthorized"
        try:
            job, snapshot, event = self._snapshot_facts(conn, request.workspace_id, request.owner_id)
            task, script, plan = snapshot.task, snapshot.script_header, snapshot.plan
        except (KeyError, ValueError):
            return "stale"
        expected_class = "preview_dependency" if job.kind == NARRATION_EDIT_KIND else "normal_make"
        if request.work_class != expected_class:
            return "unauthorized"
        if request.input_digest != job.input_digest:
            return "stale"
        stage = request.unit_key.split(":", 1)[0]
        if event.get('operation') == 'render_current':
            if event.get('render_generation_id') is None:
                if request.unit_key != event['render_unit_key']:
                    return 'stale'
            elif any(request.resources.get(key) != event[key] for key in (
                    'render_generation_id', 'render_input_timeline_version_id')):
                return 'stale'
        from app.creation.render_generation import published_render_request
        request_id = getattr(request, 'id', None) if stage == 'render' else None
        published_retry = (request_id and job.status == 'failed' and request.state == 'failed'
            and published_render_request(self.repository, conn, job, task, request_id=request_id))
        observed_job = (replace(job, status='interrupted')
            if published_retry or self._resumable_montage_request(request, job, task, script, conn) else job)
        verdict = self._check_facts(observed_job, task, event, script, plan, stage, request.member_id,
            revision=snapshot.input_digest, connection=conn, request_id=request_id)
        if verdict != "ready":
            return verdict
        try:
            original = CreationExecutionActor.from_event(job.workspace_id, event)
        except (ValueError, KeyError, TypeError, AttributeError):
            return "unauthorized"
        try:
            _verify_edit_origin(job, task, event, original, self.source_verifier, connection=conn)
        except (PermissionError, ValueError, KeyError):
            return "stale"
        verdict = self.authorization_verdict(task, original, stage, connection=conn, check_scope=False)
        if verdict != "ready":
            return verdict
        try:
            if (self.picture_fragments is not None and request.state in {'waiting', 'blocked'}
                    and request.unit_key.startswith('render:picture-fragment:v1:')):
                unresolved = _unsettled_media_unit(self.repository, conn, job)
                if unresolved is not None and (
                        (unresolved.payload.get('request_id'), unresolved.payload.get('permit_generation'),
                            unresolved.payload.get('unit_key')) != (request.id, request.last_grant_generation, request.unit_key)
                        or not self.picture_fragments.has_no_interrupted_output(job, original, unresolved, connection=conn)):
                    return 'dependency'
            if job.kind == NARRATION_EDIT_KIND:
                key, resources = self.narration_edit_facts(job, task, event, plan, connection=conn, request=request)
            elif job.kind == PERSON_EDIT_KIND:
                key, resources = self.edit_facts(job, task, event, plan, connection=conn)
            elif stage == "render":
                key, resources = self.render_facts(conn, task, plan, request=request, actor=original)
            elif stage == 'narration' and request.unit_key.startswith(('narration:segment:v1:', 'narration:merge:v1:')):
                key, resources = self.narration_unit_facts(conn, job, task, script, plan, request=request)
            else:
                if stage not in {'montage_plan', 'person_render'}:
                    _, _, _, script, _ = self._facts(conn, request.workspace_id, request.owner_id)
                key, resources = self.stage_facts(task, script, plan, stage, connection=conn)
        except PermissionError:
            return "unauthorized"
        except (KeyError, StopIteration, OSError, ValueError, RecoveryBlocked):
            return "dependency"
        return "ready" if request.unit_key == key and request.resources == resources else "stale"

    def owns_task_stage(self, conn, workspace_id, job_id, stage):
        """Local final ownership check; never observes identity, resources or media."""
        if not conn.in_transaction:
            with self.repository.execution_inputs.creation_execution_read() as reader:
                return self.owns_task_stage(reader, workspace_id, job_id, stage)
        try:
            job, snapshot, event = self._snapshot_facts(conn, workspace_id, job_id)
            task, script, plan = snapshot.task, snapshot.script_header, snapshot.plan
        except (KeyError, ValueError):
            return False  # Retired inputs cannot own the task's current projection.
        latest = conn.execute(
            "SELECT id FROM job_runs WHERE workspace_id=? AND task_id=? AND kind=? "
            "ORDER BY created_at DESC,id DESC LIMIT 1", (workspace_id, task.id, KIND)).fetchone()
        return (latest is not None and latest["id"] == job.id
                and self._check_facts(job, task, event, script, plan, stage, event.get("member_id"),
                    revision=snapshot.input_digest, connection=conn) == "ready")

    def capture_local(self, request, conn):
        if not conn.in_transaction:
            with self.repository.execution_inputs.creation_execution_read() as reader:
                return self.capture_local(request, reader)
        if request.unit_key.startswith('native_command:') and self.native_case is not None:
            return self.native_case.capture_local(request,conn,self)
        if request.unit_key.startswith(('segment_video:', 'segment_revision:')) and self.segments is not None:
            return self.segments.capture_local(request,conn,self)
        if request.unit_key.startswith("cover:") and self.cover is not None:
            return self.cover.capture_local(request, conn)
        if request.unit_key.startswith("task_media:") and self.task_media is not None:
            return self.task_media.capture_local(request, conn)
        try:
            job, snapshot, event = self._snapshot_facts(conn, request.workspace_id, request.owner_id)
            task, script, plan = snapshot.task, snapshot.script_header, snapshot.plan
        except (KeyError, ValueError):
            return lambda current: "stale"
        stage = request.unit_key.split(":", 1)[0]
        if plan.source_media is not None and stage != 'render':
            return lambda current: 'stale'
        refs = []
        if plan.selected_voice:
            refs.append(("voice", plan.selected_voice.profile_id, plan.selected_voice.version))
        if plan.selected_person:
            refs.append(("person", plan.selected_person.profile_id, plan.selected_person.version))
        if stage == "person_edit":
            target = self.repository.edit_records.get_edit_proposal(job.workspace_id,event["edit_proposal_id"], connection=conn).operation["payload"]
            refs.append(("person", target["person_profile_id"], target["person_version"]))
        pronunciation_scope = None
        if stage == "narration" and plan.selected_voice:
            try:
                voice = self.repository.profile_records._get_versioned_voice_profile(conn, request.workspace_id,
                    plan.selected_voice.profile_id, plan.selected_voice.version)
            except KeyError:
                return lambda current: "stale"
            pronunciation_scope = (voice.person_profile_id, task.id)
        profiles = self.repository.profile_records.capture_local_check(conn, request.workspace_id, refs,
            [(item.id, item.version) for item in plan.pronunciation_references],
            pronunciation_scope=pronunciation_scope)
        assets, persons = set(), set()
        if stage == "montage_plan" and self.task_authorizations is not None:
            authorization = self.repository.task_authorization_records.get_task_authorization(task.workspace_id, task.id, connection=conn)
            assets.update(authorization.resource_scope.get("assets", []) if authorization is not None else [])
        if stage == "render" and task.montage_plan_id:
            try:
                montage = self.repository.get_creation_task_montage_plan(request.workspace_id, task.id, connection=conn)
            except KeyError:
                return lambda current: "stale"
            for clip in montage.get("clips", []):
                if clip.get("asset_id"):
                    assets.add(clip["asset_id"])
                if clip.get("person_render_id"):
                    persons.add(clip["person_render_id"])
            references = set()
            def collect(value):
                if isinstance(value, str):
                    references.add(value)
                elif isinstance(value, dict):
                    for child in value.values():
                        collect(child)
                elif isinstance(value, list):
                    for child in value:
                        collect(child)
            collect(montage)
            for reference in references:
                if reference.startswith("workspace://"):
                    try:
                        reference = str(self.repository.resolve_workspace_media_reference(
                            request.workspace_id, reference, require_registered=True, connection=conn))
                    except (KeyError, ValueError, OSError):
                        return lambda current: "stale"
                assets.update(row[0] for row in conn.execute(
                    "SELECT id FROM material_assets WHERE workspace_id=? AND file_path=?",
                    (request.workspace_id, reference)))

        asset_ids_json = json.dumps(sorted(assets))
        person_ids_json = json.dumps(sorted(persons))
        def read(current):
            job_row = current.execute("SELECT task_id,kind,input_digest,status FROM job_runs WHERE workspace_id=? AND id=?",
                (request.workspace_id, request.owner_id)).fetchone()
            task_row = current.execute("SELECT plan_id,json_extract(payload,'$.confirmed_script_id'),json_extract(payload,'$.narration_cache_key'),json_extract(payload,'$.montage_plan_id'),json_extract(payload,'$.current_timeline_version_id'),json_extract(payload,'$.owner_user_id'),json_extract(payload,'$.visibility') FROM creation_tasks WHERE workspace_id=? AND id=?",
                (request.workspace_id, task.id)).fetchone()
            plan_row = current.execute("SELECT updated_at,visibility,json_extract(payload,'$.source_media') FROM creation_plans WHERE workspace_id=? AND id=?",
                (request.workspace_id, plan.id)).fetchone()
            script_row = current.execute("SELECT updated_at FROM creation_task_scripts WHERE workspace_id=? AND id=?",
                (request.workspace_id, script.id)).fetchone() if script is not None else None
            montage_row = current.execute("SELECT id,updated_at FROM creation_task_montage_plans WHERE workspace_id=? AND task_id=?",
                (request.workspace_id, task.id)).fetchone() if stage == "render" else None
            if stage == "montage_plan" and self.task_authorizations is None:
                source_rows = [tuple(row) for row in current.execute("SELECT id,updated_at FROM material_assets WHERE workspace_id=? ORDER BY id", (request.workspace_id,))]
            else:
                source_rows = [tuple(row) for row in current.execute(
                    "SELECT id,updated_at FROM material_assets WHERE workspace_id=? AND id IN (SELECT value FROM json_each(?)) ORDER BY id",
                    (request.workspace_id,asset_ids_json))]
            person_rows = [tuple(row) for row in current.execute(
                "SELECT id,status,output_path,updated_at FROM person_renders WHERE workspace_id=? AND id IN (SELECT value FROM json_each(?)) ORDER BY id",
                (request.workspace_id,person_ids_json))]
            proposal_row = current.execute("SELECT updated_at,status FROM edit_proposals WHERE workspace_id=? AND id=?",
                (request.workspace_id, event["edit_proposal_id"])).fetchone() if event.get("edit_proposal_id") else None
            narration_row = current.execute("SELECT id,created_at FROM narration_artifacts WHERE workspace_id=? AND cache_key=?",
                (request.workspace_id, task.narration_cache_key)).fetchone() if task.narration_cache_key else None
            subtitles = [tuple(row) for row in current.execute("SELECT id,updated_at FROM subtitle_tracks WHERE workspace_id=? AND task_id=? AND timeline_version_id=? ORDER BY id",
                (request.workspace_id, task.id, task.current_timeline_version_id))] if stage == "render" and task.current_timeline_version_id else []
            segments = [tuple(row) for row in current.execute(
                "SELECT id,updated_at FROM narration_segments WHERE workspace_id=? AND task_id=? AND script_id=? ORDER BY id",
                (request.workspace_id, task.id, script.id))] if stage in {"person_render", "person_edit", "narration_edit"} or plan.presenter_share_target else []
            if stage == "montage_plan" and plan.presenter_share_target:
                person_rows.extend(tuple(row) for row in current.execute(
                    """SELECT p.id,p.updated_at FROM person_renders p JOIN narration_segments n
                       ON n.workspace_id=p.workspace_id AND n.id=p.narration_segment_id
                       WHERE p.workspace_id=? AND p.task_id=? AND n.script_id=? ORDER BY p.id""",
                    (request.workspace_id, task.id, script.id)))
            return tuple(tuple(row) if row is not None else None for row in (job_row, task_row, plan_row, script_row, montage_row, proposal_row, narration_row)), source_rows, person_rows, subtitles, segments

        expected = read(conn)
        pcm = request.resources.get('pcm_assembly') if request.resources.get('execution_mode') == 'cpu_pcm_wav_assembly' else None
        observed_pcm_identity = [pcm['file_identity'] if pcm else None]
        if pcm is not None:
            from app.creation.narration_pcm import prefix_identity
            try:
                observed_pcm_identity[0]=prefix_identity(pcm)
            except (OSError,RecoveryBlocked):
                return lambda _:'stale'

        def check(current):
            try:
                _verify_edit_origin(job, task, event, CreationExecutionActor.from_event(task.workspace_id, event),
                    self.source_verifier, connection=current)
            except (PermissionError, ValueError, KeyError):
                return "stale"
            if read(current) != expected:
                return "stale"
            if pcm is not None:
                from app.creation.narration_pcm import prefix_identity
                try:
                    identity = prefix_identity(pcm,observed_identity=observed_pcm_identity[0],verify_prefix=False)
                    if identity is not None:
                        observed_pcm_identity[0] = identity
                    for item in request.resources['pcm_original_sources']:
                        info=os.stat(item['path'])
                        if (info.st_mtime_ns,info.st_ctime_ns,info.st_size)!=(item['mtime_ns'],item['ctime_ns'],item['size_bytes']):
                            return 'stale'
                except (OSError,RecoveryBlocked):
                    return 'stale'
            actor = CreationExecutionActor.from_event(task.workspace_id, event)
            verdict = self.authorization_verdict(task, actor, stage, connection=current, check_scope=False)
            if verdict != "ready":
                return verdict
            return profiles(current)

        return check

    def check_local(self, request, conn, observed):
        return observed(conn)

    def can_manage(self, request: WorkRequest, actor: object) -> bool:
        return isinstance(actor, CreationExecutionActor) and (actor.workspace_id, actor.member_id) == (request.workspace_id, request.member_id)

    def can_wake(self, request: WorkRequest, actor: object) -> bool:
        return False

    def can_view_detail(self, request: WorkRequest, actor: object) -> bool:
        if self.can_manage(request, actor):
            return self.verify_identity is None or self.verify_identity(actor) == "ready"
        if self.task_media is None or not request.unit_key.startswith("task_media:"):
            return False
        try:
            job, event = self.task_media.read(request.workspace_id, request.owner_id)
            return (request.member_id == event["member_id"] and self.task_media.actor_for_media(job, event) == actor
                    and self.verify_identity is not None and self.verify_identity(actor) == "ready")
        except (KeyError, ValueError):
            return False

    def verify_retry(self, request: WorkRequest, actor: object, reason: str, conn: sqlite3.Connection):
        if reason == "failed" and request.unit_key.startswith("render:"):
            from app.creation.render_generation import published_render_request
            def verify(current):
                job, snapshot, event = self._snapshot_facts(current, request.workspace_id, request.owner_id)
                if (job.status != "failed" or request.wait_reason != "creation_render_failed"
                        or actor != CreationExecutionActor.from_event(job.workspace_id, event)
                        or not published_render_request(self.repository, current, job, snapshot.task, request_id=request.id)):
                    raise PermissionError("只能继续当前作品原许可已经发布的成片")
                return job
            if conn.in_transaction:
                job = verify(conn)
            else:
                with self.repository.execution_inputs.creation_execution_read() as reader:
                    job = verify(reader)
            def resume_output(current):
                if verify(current) != job:
                    raise PermissionError("原成片作业在复验前已变化")
                task = self.repository.task_records.get_creation_task(job.workspace_id, job.task_id, connection=current)
                self.repository.execution_records.append_task_event(TaskEvent(
                    f"event_{job.id}_verify_output_{request.id}_{request.attempt_number}", job.workspace_id,
                    job.task_id, job.id, "published_render_verification_requested",
                    {"request_id": request.id, "timeline_version_id": task.current_timeline_version_id}), connection=current)
                self.repository.job_records.reopen_failed_job_run(job.workspace_id, job.id,
                    expected_updated_at=job.updated_at, expected_attempt=job.attempt, connection=current)
            return VerifiedRetry(actor.member_id, owner_write=resume_output)
        if reason == 'failed' and request.unit_key.startswith('montage_plan:'):
            def verify(current):
                job, snapshot, event = self._snapshot_facts(current, request.workspace_id, request.owner_id)
                task, script = snapshot.task, snapshot.script_header
                if (actor != CreationExecutionActor.from_event(job.workspace_id, event)
                        or actor.member_id != request.member_id
                        or not self._resumable_montage_request(request, job, task, script, current)):
                    raise PermissionError('原总轨、作业来源或当前镜头阶段不允许继续')
                return job
            if conn.in_transaction:
                verify(conn)
            else:
                with self.repository.execution_inputs.creation_execution_read() as reader:
                    verify(reader)
            def resume(current):
                job = verify(current)
                self.repository.narration_units.resume_creation_narration_job(job.workspace_id, job.id, connection=current)
            return VerifiedRetry(actor.member_id, owner_write=resume)
        if request.unit_key.startswith("cover:") and self.cover is not None:
            raise PermissionError("封面只能续交原请求的固定回执，不能盲重试生成")
        if request.unit_key.startswith("task_media:") and self.task_media is not None:
            return self.task_media.verify_retry(request, actor, reason, conn)
        raise PermissionError("请通过已确认任务的继续制作入口重试")


class CreationStagePreparationRequired(ValueError):
    def __init__(self, stage, message):
        super().__init__(message)
        self.stage = stage


class PictureLayerPreparationRequired(CreationStagePreparationRequired):
    def __init__(self, timeline_version_id, overlay_count):
        super().__init__("render", f"当前作品需要准备 {overlay_count} 层图文与字幕，准备好后可继续制作。")
        self.requirement = {"timeline_version_id": timeline_version_id, "overlay_count": overlay_count}


def picture_layer_preparation_wait(conn, job, timeline_version_id):
    if job.status != 'interrupted' or not timeline_version_id:
        return None
    row = conn.execute("SELECT payload_json FROM task_events WHERE workspace_id=? AND task_id=? AND job_id=? "
        "AND event_type='creation_execution_stage' AND json_type(payload_json,'$.picture_preparation')='object' "
        "ORDER BY rowid DESC LIMIT 1", (job.workspace_id, job.task_id, job.id)).fetchone()
    if row is None:
        return None
    payload = json.loads(row['payload_json'])
    requirement = payload['picture_preparation']
    if (payload.get('reason') != job.failure_reason or payload.get('input_digest') != job.input_digest
            or requirement.get('timeline_version_id') != timeline_version_id
            or type(requirement.get('overlay_count')) is not int or requirement['overlay_count'] <= 0):
        return None
    return requirement


class NarrationDurationReviewRequired(CreationStagePreparationRequired):
    def __init__(self, timing, files_digest):
        super().__init__("narration", "完整配音已保存，按帧排入时间线需要更长的交付时长。请确认新的目标。")
        self.timing = timing
        self.files_digest = files_digest


def _wait_for_creation_preparation(repository, job, pending, *, connection):
    current = repository.job_records.get_job_run(job.workspace_id, job.id, connection=connection)
    picture_preparation = pending.requirement if isinstance(pending, PictureLayerPreparationRequired) else None
    if picture_preparation is not None:
        task = repository.task_records.get_creation_task(job.workspace_id, job.task_id, connection=connection)
        if (task.current_timeline_version_id != picture_preparation['timeline_version_id']
                or current.input_digest != job.input_digest):
            raise PermissionError('作品版本已变化，请重新查看当前作品需要的设备准备。')
    if current.status == 'interrupted' and current.failure_reason == str(pending):
        if picture_preparation is None or not picture_preparation['timeline_version_id'] or picture_layer_preparation_wait(
                connection, current, picture_preparation['timeline_version_id']) == picture_preparation:
            return
    from app.creation.narration_duration import duration_wait_event_id
    reviewing_duration = isinstance(pending, NarrationDurationReviewRequired)
    event_id = duration_wait_event_id(job) if reviewing_duration else f"event_{job.id}_prepare_{pending.stage}_{uuid4().hex}"
    payload = {"stage": pending.stage, "status": "pending", "reason": str(pending)}
    if picture_preparation is not None:
        payload.update(picture_preparation=picture_preparation, input_digest=current.input_digest)
    if reviewing_duration:
        payload.update(timing=pending.timing, files_digest=pending.files_digest)
    repair = ("在配音页确认新的交付时长，然后继续原作业。" if reviewing_duration
        else "完成这一阶段的设备准备后，继续制作以恢复原作业。")
    repository.creation_execution_jobs.interrupt_creation_execution(TaskEvent(
        id=event_id, workspace_id=job.workspace_id, task_id=job.task_id, job_id=job.id,
        event_type="creation_execution_stage", payload=payload, created_at=datetime.now(timezone.utc)),
        impact="当前阶段未领取许可，上游已完成结果和累计消耗已保存。",
        repair_action=repair, task_is_current=lambda _: reviewing_duration, connection=connection)


def submit_creation_stage(execution: "CreationExecution", scheduler: DeviceScheduler,
                          job: JobRun, actor: CreationExecutionActor) -> str | None:
    """Queue exactly the next persisted stage; repeated submissions reuse one request."""
    if job.status not in {"queued", "interrupted"}:
        return None
    migrated = migrate_creation_narration_request(execution.repository, scheduler, job, actor)
    if migrated is not None:
        return migrated.id
    try:
        intent = next_creation_intent(execution.repository, scheduler, job)
    except CreationStagePreparationRequired as pending:
        repository = execution.repository
        with repository._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            event = repository.execution_records.get_task_event(job.workspace_id, f"event_{job.id}_start", connection=conn)
            if CreationExecutionActor.from_event(job.workspace_id, event.payload) != actor:
                raise PermissionError("不能改变其他成员的制作作业") from pending
            _wait_for_creation_preparation(repository, job, pending, connection=conn)
        return None
    except (ValueError, PermissionError) as exc:
        # This is before scheduler.submit: the registered job has a known
        # rejection, rather than an unknown submission or a running worker.
        now = datetime.now(timezone.utc).isoformat()
        with execution.repository._connect() as conn:
            event = conn.execute("SELECT payload_json FROM task_events WHERE workspace_id=? AND id=?",
                (job.workspace_id, f"event_{job.id}_start")).fetchone()
            original = CreationExecutionActor.from_event(job.workspace_id, json.loads(event["payload_json"])) if event else None
            if original != actor:
                raise PermissionError("不能改变其他成员的制作作业") from exc
            changed = conn.execute("UPDATE job_runs SET status='failed',failure_reason=?,impact=?,repair_action=?,"
                "finished_at=?,updated_at=? WHERE workspace_id=? AND id=? AND status IN ('queued','interrupted') "
                "AND NOT EXISTS (SELECT 1 FROM device_work_requests WHERE workspace_id=? AND owner_id=? "
                "AND owner_type='creation_job' AND state IN ('waiting','blocked','granted','yield_requested'))",
                (str(exc), "当前阶段未提交设备队列，上游产物和已采用版本保留。",
                 "修复首个拒绝原因后点击继续制作。", now, now, job.workspace_id, job.id, job.workspace_id, job.id)).rowcount
            if changed:
                conn.execute("INSERT INTO task_events (id,workspace_id,task_id,job_id,event_type,payload_json,created_at) "
                    "VALUES (?,?,?,?,?,?,?)", (f"event_{job.id}_admission_failed", job.workspace_id, job.task_id, job.id,
                    "creation_execution_stage", json.dumps({"stage": "admission", "status": "failed", "reason": str(exc)}, ensure_ascii=False), now))
        raise
    return scheduler.submit(intent, actor).id if intent is not None else None


def upstream_stage_valid(repository, task, stage, *, connection=None):
    if stage == "narration":
        if not task.narration_cache_key:
            return False
        artifact = repository.narration_artifacts.get_narration_artifact(task.workspace_id, task.narration_cache_key,
            connection=connection)
        return (artifact is not None and artifact.task_id == task.id
                and artifact.script_id == task.confirmed_script_id
                and Path(artifact.audio_path).is_file() and Path(artifact.audio_path).stat().st_size > 0)
    if not task.montage_plan_id:
        return False
    try:
        plan = repository.get_creation_task_montage_plan(task.workspace_id, task.id, connection=connection)
    except KeyError:
        return False
    return (plan.get("script_id") == task.confirmed_script_id
        and plan.get("status") in {"ready", "rendering", "rendered", "failed"}
        and not repository.section_inputs.has_uncomposed_sections(task, connection=connection))


def montage_waiting_for_confirmation(repository, task, *, connection=None):
    if not task.montage_plan_id:
        return False
    try:
        plan = repository.get_creation_task_montage_plan(task.workspace_id, task.id, connection=connection)
    except KeyError:
        return False
    return (plan.get("script_id") == task.confirmed_script_id
            and plan.get("status") == "waiting_for_user")


def migrate_creation_narration_request(repository, scheduler, job, actor, *, write_guard=None):
    owner = scheduler.owners
    if hasattr(owner, 'registrations'):
        owner = owner.registrations[DEVICE_OWNER_TYPE].owner
    if (job.kind not in {KIND, NARRATION_EDIT_KIND, 'creation_task_segment_revision'} or owner.narration_budget is None
            or owner.narration_budget.input_scope not in {'single_call_experiment_v1', 'single_call_prepared_v1'}):
        return None
    if job.kind == KIND:
        task = repository.task_records.get_creation_task(job.workspace_id, job.task_id)
        if repository.plan_records.get_creation_plan(job.workspace_id, task.plan_id).source_media is not None:
            return None
    if job.kind == KIND and owner.segments is not None and owner.segments.waiting_for_visual_decision(job):
        return None
    with repository.execution_inputs.creation_execution_read() as conn:
        rows = conn.execute("SELECT * FROM device_work_requests WHERE workspace_id=? AND owner_type='creation_job' "
            "AND owner_id=? AND input_digest=? AND state!='cancelled' ORDER BY created_at,id",
            (job.workspace_id, job.id, job.input_digest)).fetchall()
        narration = [row for row in rows if row['unit_key'].startswith(('narration:', 'narration_edit:', 'segment_revision:'))]
        if not narration:
            return None
        # Completed/started units continue through their existing recovery owner;
        # this path only replaces the unique first, never-granted source request.
        pending = [row for row in narration if row['state'] != 'done']
        if not pending:
            return None
        old = scheduler._request(pending[-1])
        current, snapshot, event = owner._snapshot_facts(conn, job.workspace_id, job.id)
        task, plan = snapshot.task, snapshot.plan
        stage = 'narration' if job.kind == KIND else 'narration_edit'
        if (CreationExecutionActor.from_event(job.workspace_id, event) != actor
                or owner.authorization_verdict(task, actor, stage, connection=conn) != 'ready'):
            raise PermissionError('原配音请求的成员或任务授权不匹配')
        # This known incompatible request cannot migrate, even when an earlier permit was reconciled.
        if current.kind == 'creation_task_segment_revision' and owner.segments is not None:
            owner.segments.reject_experimental_audio_recovery(current, actor, old, owner.narration_budget)
        legacy = old.unit_key.startswith('narration:') and old.unit_key.count(':') == 1
        if (job.kind == KIND and old.unit_key.startswith(('narration:segment:v1:', 'narration:merge:v1:'))
                and old.state == 'failed' and old.last_grant_generation is not None):
            return None  # Attempted narration units belong to original-unit recovery, not ungranted migration.
        if not legacy and owner.check_current(old, conn) == 'ready':
            if (job.kind == KIND and old.unit_key.startswith('narration:merge:v1:')
                    and old.state in {'waiting', 'blocked', 'granted', 'yield_requested'}):
                return old  # Reentry owns this sealed prefix, even if the next unit's cap changed.
            if old.state in {'waiting', 'blocked'} and conn.execute("SELECT 1 FROM task_events WHERE workspace_id=? AND job_id=? "
                    "AND event_type='creation_narration_source_revalidated' AND json_extract(payload_json,'$.new_request_id')=?",
                    (job.workspace_id, job.id, old.id)).fetchone():
                return old
            return None
        if repository.narration_units.creation_narration_usage(job.workspace_id, job.id, connection=conn)['unsettled']:
            raise RecoveryBlocked('原配音单元消耗未知，须核对原请求，不能转换来源或创建新单元')
        if (old.last_grant_generation is not None or old.attempt_number != 1
                or current.attempt != 0 or current.started_at is not None):
            raise RecoveryBlocked('原配音已有授予或结果未知，不能重验证未执行来源')
        if len(narration) != 1:
            raise RecoveryBlocked('原作业来源请求不唯一，须先按原请求核对')
        source = repository.creation_execution_jobs.creation_narration_source_binding(job.workspace_id, job.id, connection=conn)
    from app.creation.narration_pcm import prepare_narration_source
    with prepare_narration_source(repository, task, plan, actor, binding=source.payload) as prepared:
        def audit(conn, previous, replacement):
            repository.execution_records.append_task_event(TaskEvent(f'event_{replacement.id}_source_revalidated', job.workspace_id,
                job.task_id, job.id, 'creation_narration_source_revalidated',
                {'source_binding_event_id': source.id, 'old_request_id': previous.id,
                    'new_request_id': replacement.id, 'input_digest': job.input_digest,
                    'sha256': source.payload['sha256'], 'narration_reference': prepared['narration_reference']}),
                connection=conn)
        return scheduler.replace_ungranted_creation_narration(old.id,
            replacement_write=lambda conn, request: owner.migrate_narration_request(conn, request, actor,
                source_preparation=prepared, write_guard=write_guard), replacement_audit=audit)


def resume_original_narration(repository, scheduler, job, actor, *, write_guard=None, executor=None):
    usage = repository.narration_units.creation_narration_usage(job.workspace_id, job.id)
    if usage['unsettled'] and executor is not None and executor.recover_pcm_unit(job,actor,scheduler,write_guard=write_guard):
        return True
    if usage['budget'] is None or job.status not in {'failed', 'cancelled'}:
        return False
    if usage['unsettled']:
        raise RecoveryBlocked('原配音单元消耗未知，继续前须核对原请求，不能创建新作业重置')
    owner = scheduler.owners
    if hasattr(owner, 'registrations'):
        owner = owner.registrations[DEVICE_OWNER_TYPE].owner
    with repository.execution_inputs.creation_execution_read() as conn:
        current, snapshot, _event = owner._snapshot_facts(conn, job.workspace_id, job.id)
        task = snapshot.task
        if current.kind == KIND and task.stage == 'montage':
            script = snapshot.script_header
            if current.status != 'failed' or not owner._completed_narration(current, task, script, conn):
                raise RecoveryBlocked('当前镜头阶段缺少原已完成配音，不能回退重配音')
            rows = conn.execute("SELECT id FROM device_work_requests WHERE workspace_id=? AND owner_type=? "
                "AND owner_id=? AND state='failed' AND unit_key LIKE 'montage_plan:%'",
                (job.workspace_id, DEVICE_OWNER_TYPE, job.id)).fetchall()
            if len(rows) != 1:
                raise RecoveryBlocked('当前镜头阶段没有唯一可继续的原请求')
            montage_request = rows[0]['id']
        else:
            montage_request = None
    if montage_request is not None:
        scheduler.retry_existing(montage_request, actor, reason='failed', write_guard=write_guard)
        return True
    with repository.execution_inputs.creation_execution_read() as conn:
        rows = conn.execute("SELECT id FROM device_work_requests WHERE workspace_id=? AND owner_type='creation_job' "
            "AND owner_id=? AND state IN ('failed','cancelled') AND (unit_key LIKE 'narration:segment:v1:%' "
            "OR unit_key LIKE 'narration:merge:v1:%' OR unit_key LIKE 'segment_video:%') ORDER BY updated_at DESC LIMIT 2", (job.workspace_id, job.id)).fetchall()
    if len(rows) != 1:
        raise RecoveryBlocked('原配音没有唯一可继续单元；保留累计预算，先核对原作业')
    if executor is not None and executor.recover_generated_segment(job, actor, scheduler,
            request_id=rows[0]['id'], write_guard=write_guard):
        return True
    owner = scheduler.owners
    if hasattr(owner, 'registrations'):
        owner = owner.registrations[DEVICE_OWNER_TYPE].owner
    def resume(conn,request):
        if request.unit_key.startswith('segment_video:') and owner.segments is not None:
            return owner.segments.resume_unit(conn,request,actor,owner,write_guard=write_guard)
        return owner.resume_narration_request(conn,request,actor,write_guard=write_guard)
    scheduler.resume_creation_narration(rows[0]['id'],resume_write=resume)
    return True


def next_creation_intent(repository, scheduler: DeviceScheduler, job: JobRun, *, connection=None, pcm_preparation=None):
    owner = scheduler.owners
    if hasattr(owner, "registrations"):
        owner = owner.registrations[DEVICE_OWNER_TYPE].owner
    with repository.execution_inputs.creation_execution_read(connection) as conn:
        job, snapshot, event = owner._snapshot_facts(conn, job.workspace_id, job.id)
        task, script, plan = snapshot.task, snapshot.script_header, snapshot.plan
    source_mode = plan.source_media is not None
    explicit_presenter = plan.presenter_selection is not None
    if (not source_mode and not explicit_presenter and plan.material_selection_mode == "automatic"
            and owner.segments is not None
            and job.kind == KIND and not event.get('operation')):
        intent = owner.segments.next_initial(job,owner,connection=connection)
        if intent is not None:
            return intent
        if owner.segments.waiting_for_visual_decision(job,connection=connection):
            return None
    regenerate = event.get("operation") == "regenerate_storyboard"
    if (plan.presenter_share_target and not explicit_presenter
            and (owner.presenter_budget is None or owner.presenter_cpu_render_limits is None)):
        raise ValueError("人物制作及人物组合 CPU 成片专属预算尚未标定")
    if source_mode:
        if event.get('operation') not in {None, 'render_current'}:
            raise ValueError('原声来源任务只能执行当前已采用时间线的输出')
        stage = 'render'
    elif regenerate:
        from app.creation.storyboard_regeneration import request_current
        if not request_current(repository, task, event, connection=connection):
            raise ValueError("故事板原请求的时间线、文案或配音已变化")
        stage = "montage_plan"
    elif event.get("operation") == "render_current":
        stage = "render"
    elif not upstream_stage_valid(repository, task, "narration", connection=connection):
        stage = "narration"
    elif plan.presenter_share_target and (
            (explicit_presenter and plan.lipsync_quality not in owner.presenter_models)
            or not owner.person_valid(task, connection=connection)):
        stage = "person_render"
    elif montage_waiting_for_confirmation(repository, task, connection=connection):
        return None  # User confirmation is a business gate, not another work unit.
    elif not upstream_stage_valid(repository, task, "montage_plan", connection=connection):
        stage = "montage_plan"
    else:
        stage = "render"
    if explicit_presenter or plan.material_selection_mode == "source_order":
        if stage == 'person_render' and (owner.presenter_budget is None or plan.lipsync_quality not in owner.presenter_models):
            raise CreationStagePreparationRequired(stage, "请先完成人物口型资源准备，再继续原作业。")
        if stage == 'montage_plan' and owner.montage_budget is None:
            raise CreationStagePreparationRequired(stage, "请先完成故事板资源准备，再继续原作业。")
        if stage == 'render' and plan.presenter_share_target and owner.presenter_cpu_render_limits is None:
            raise CreationStagePreparationRequired(stage, "请先完成人物组合 CPU 成片准备，再继续原作业。")
    if stage == "render":
        event = repository.execution_records.get_task_event(job.workspace_id, f"event_{job.id}_start", connection=connection)
        actor = CreationExecutionActor.from_event(job.workspace_id, event.payload) if event.payload.get("member_id") else None
        with nullcontext(connection) if connection is not None else repository._connect() as conn:
            if connection is None:
                conn.execute("BEGIN IMMEDIATE")  # Validate existing fragments and seal their successor together.
            stage, _resources = owner.render_facts(conn, task, plan, actor=actor, job=job, prepare_assembly=True)
    elif stage == 'narration':
        if connection is None and pcm_preparation is None:
            with repository.execution_inputs.creation_execution_read() as reader:
                observed = repository.execution_inputs.read_creation_execution_snapshot(job.workspace_id, job.task_id, connection=reader)
                all_ready = all(segment is not None and segment.status == 'ready'
                    for _, segment in repository.section_inputs.iter_creation_narration_sections(
                        observed.task, observed.script_header, connection=reader))
            if all_ready:
                pcm_preparation = owner.prepare_pcm_sources(job)
        with repository.execution_inputs.creation_execution_read(connection) as conn:
            job, snapshot, event = owner._snapshot_facts(conn, job.workspace_id, job.id)
            task, script, plan = snapshot.task, snapshot.script_header, snapshot.plan
            stage, _resources = owner.narration_unit_facts(conn, job, task, script, plan, pcm_preparation=pcm_preparation)
    elif stage == "person_render" or getattr(owner, stage.removesuffix("_plan") + "_budget", None) is not None:
        with repository.execution_inputs.creation_execution_read(connection) as conn:
            if stage not in {'montage_plan', 'person_render'}:
                _, _, _, script, _ = owner._facts(conn, job.workspace_id, job.id)
            else:
                snapshot = repository.execution_inputs.read_creation_execution_snapshot(job.workspace_id, job.task_id, connection=conn)
                task, script, plan = snapshot.task, snapshot.script_header, snapshot.plan
        stage, _resources = (owner.stage_facts(task, script, plan, stage, connection=connection)
            if connection is not None else owner.stage_facts(task, script, plan, stage))
    if regenerate and stage != event["stage_key"]:
        raise ValueError("故事板原请求的来源已变化")
    return SubmissionIntent(job.workspace_id, DEVICE_OWNER_TYPE, job.id,
                            job.input_digest, stage, SchedulePolicy())


class CreationJobUnitExecutor:
    """Execute one granted creation stage and checkpoint it with the same permit."""

    def __init__(self, repository, *, render_action: Callable[[str, str, CpuRenderGrantContext], object], render_is_valid: Callable[[str, str, CpuRenderGrantContext], bool], montage_stage=None, task_media=None, narration_stage=None, person_stage=None, cover=None, on_render_completed=None, segments=None, native_case=None, source_verifier=None, audio_assembly=None, packet_copy_assembly=None, audio_delivery=None, picture_fragments=None) -> None:
        self.repository = repository
        self.audio_assembly = audio_assembly
        self.packet_copy_assembly = packet_copy_assembly
        self.audio_delivery = audio_delivery
        self.picture_fragments = picture_fragments
        self.render_action = render_action
        self.render_is_valid = render_is_valid
        self.on_render_completed = on_render_completed
        self.montage_stage = montage_stage
        self.task_media = task_media
        self.cover = cover
        self.narration_stage = narration_stage
        self.person_stage = person_stage
        self.segments = segments
        self.native_case = native_case
        self.source_verifier = source_verifier
        self._cancellations: dict[str, threading.Event] = {}
        self._cancellation_lock = threading.Lock()
        self._application_quit = threading.Event()
        self.last_resource_refusal: HostResourceRefusal | None = None

    def request_cancel(self, request_id: str) -> None:
        with self._cancellation_lock:
            event = self._cancellations.get(request_id)
        if event is not None:
            event.set()

    def register_cancellation(self, request_id, event):
        with self._cancellation_lock:
            self._cancellations[request_id] = event
            if self._application_quit.is_set():
                event.set()

    def request_stop(self):
        self._application_quit.set()
        with self._cancellation_lock:
            for event in self._cancellations.values():
                event.set()

    def _pause_for_quit(self, grant, scheduler):
        if not self._application_quit.is_set():
            return False
        if self.repository.job_records.get_job_run(grant.workspace_id, grant.owner_id).status == "cancelled":
            return False  # A prior explicit user cancellation keeps its terminal meaning.
        scheduler.defer_unit(grant, reason="worker_interrupted",
            retry_not_before_utc=datetime.now(timezone.utc) + timedelta(seconds=1),
            owner_database_path=self.repository.database_path,
            owner_write=lambda conn, current: self._write_interrupted(conn, current,
                scheduler=scheduler, stage=current.unit_key.split(":", 1)[0], reason="application_quit"))
        return True

    def _write_interrupted(self, conn, grant, *, scheduler, stage, reason, decision=None, permit_retained=False):
        job = self.repository.job_records.get_job_run(grant.workspace_id, grant.owner_id)
        owner = scheduler.owners
        if hasattr(owner, "registrations"):
            owner = owner.registrations[DEVICE_OWNER_TYPE].owner
        receipt = "stopped" if permit_retained else "pressure" if reason == "resource_pressure" else "permission"
        payload = {"stage": stage, "status": "interrupted", "reason": reason,
                   "request_id": grant.request_id, "permit_generation": grant.generation,
                   "permit_retained": permit_retained}
        if decision is not None:
            payload["decision"] = asdict(decision)
        self.repository.creation_execution_jobs.interrupt_creation_execution(TaskEvent(
            id=f"event_{job.id}_{receipt}_{grant.generation}", workspace_id=job.workspace_id,
            task_id=job.task_id, job_id=job.id, event_type="creation_execution_stage", payload=payload),
            impact="本次执行未完成，上游有效产物和已采用版本保留。",
            repair_action=("当前许可保留待核查；确认旧执行者和子进程已释放后再恢复。" if permit_retained
                           else "等待条件恢复；继续前将重新核验身份、输入和资源。"),
            task_is_current=lambda current: owner.owns_task_stage(current, job.workspace_id, job.id, stage),
            connection=conn)

    def record_stopped(self, grant, scheduler, exc):
        if grant.unit_key.startswith('native_command:') and self.native_case is not None:
            return self.native_case.record_stopped(grant,scheduler,exc)
        if grant.unit_key.startswith(('segment_video:', 'segment_revision:')) and self.segments is not None:
            return self.segments.record_stopped(grant,scheduler,exc)
        reason = str(exc) if isinstance(exc, RecoveryBlocked) else f"制作执行已停止（{type(exc).__name__}），须核查本次许可。"
        scheduler.record_owner_stop(grant, owner_database_path=self.repository.database_path,
            owner_write=lambda conn, current: self._write_interrupted(conn, current,
                scheduler=scheduler, stage=current.unit_key.split(":", 1)[0], reason=reason,
                decision=exc.decision if isinstance(exc, HostResourceRefusal) else None, permit_retained=True))

    def _defer_permission_loss(self, grant: Grant, scheduler: DeviceScheduler) -> bool:
        owner = scheduler.owners
        if hasattr(owner, "registrations"):
            owner = owner.registrations[DEVICE_OWNER_TYPE].owner
        if owner.verify_identity is None and owner.task_authorizations is None:
            return False  # Existing diagnostic owners retain their explicit recovery contract.
        # Defer proves group/resource release even when the owner is revoked or
        # temporarily unknown. Eligibility rechecks its precise current verdict.
        scheduler.defer_unit(grant, reason="worker_interrupted",
            retry_not_before_utc=datetime.now(timezone.utc) + timedelta(minutes=1),
            owner_database_path=self.repository.database_path,
            owner_write=lambda conn, current: self._write_interrupted(conn, current,
                scheduler=scheduler, stage=current.unit_key.split(":", 1)[0], reason="task_authorization_unavailable"))
        return True

    def _checkpoint(self, conn: sqlite3.Connection, grant: Grant, *, status: str,
                    output: str | None = None, reason: str | None = None, stage: str = "render", final_output_refs=None) -> str:
        if status in {"queued", "succeeded"} and self._application_quit.is_set():
            from app.granted_subprocess import GrantedCommandCancelled
            raise GrantedCommandCancelled("应用退出，保存原任务暂停点")
        row = conn.execute("SELECT task_id,status FROM job_runs WHERE workspace_id=? AND id=? AND kind=?",
                           (grant.workspace_id, grant.owner_id, KIND)).fetchone()
        if row is None or row["status"] not in {"running", "cancelled"}:
            raise ValueError("外层制作作业不在可提交状态")
        if row["status"] == "cancelled" and status != "cancelled":
            raise ValueError("已停止的制作作业不能写入成功或失败")
        published_refs_json = None
        if status == "succeeded" and stage == "render":
            task_row = conn.execute("SELECT payload FROM creation_tasks WHERE workspace_id=? AND id=?",
                                    (grant.workspace_id, row["task_id"])).fetchone()
            plan_row = conn.execute("SELECT payload FROM creation_task_montage_plans WHERE workspace_id=? AND task_id=?",
                                    (grant.workspace_id, row["task_id"])).fetchone()
            if task_row is None or plan_row is None:
                raise ValueError("成片检查点缺少当前任务或故事板")
            task_payload = json.loads(task_row["payload"])
            plan_payload = json.loads(plan_row["payload"])
            version_id = task_payload.get("current_timeline_version_id")
            ref = plan_payload.get("output_path")
            version_row = conn.execute("SELECT snapshot_json FROM timeline_versions WHERE workspace_id=? AND task_id=? AND id=?",
                                       (grant.workspace_id, row["task_id"], version_id)).fetchone()
            if version_row is None:
                raise ValueError("成片检查点与当前版本产物不一致")
            snapshot = json.loads(version_row["snapshot_json"])
            snapshot_output_refs = snapshot.get("output_refs", [])
            if (not isinstance(version_id, str) or not isinstance(ref, str)
                    or plan_payload.get("status") != "rendered"
                    or not isinstance(snapshot_output_refs, list) or ref not in snapshot_output_refs
                    or (final_output_refs is not None and final_output_refs != snapshot_output_refs)
                    or output != f"{version_id}:{ref}"):
                raise ValueError("成片检查点与当前版本产物不一致")
            if (final_output_refs is None and isinstance(snapshot.get("montage"), dict)
                    and isinstance(snapshot.get("transform_run_id"), str)):
                from app.creation.render_generation import published_render_request

                # Single-pass outputs belong to the inner render, even on publication retry.
                outer_job = self.repository.job_records.get_job_run(grant.workspace_id, grant.owner_id, connection=conn)
                task = creation_task_from_payload(task_payload)
                published_id = published_render_request(self.repository, conn, outer_job, task, request_id=grant.request_id)
                if published_id == grant.request_id:
                    inner_job_id = snapshot["transform_run_id"].removeprefix("transform_")
                    registered = self.repository.execution_records.registered_job_output_refs(
                        conn, grant.workspace_id, row["task_id"], inner_job_id)
                    if any(reference not in registered for reference in snapshot_output_refs):
                        raise ValueError("成功任务的输出必须先登记为可追溯产物")
                    published_refs_json = json.dumps(snapshot_output_refs, ensure_ascii=False)
        now = datetime.now(timezone.utc).isoformat()
        start = conn.execute("SELECT payload_json FROM task_events WHERE workspace_id=? AND id=?",
                             (grant.workspace_id, f"event_{grant.owner_id}_start")).fetchone()
        regeneration = start is not None and json.loads(start["payload_json"]).get("operation") == "regenerate_storyboard"
        if not regeneration and stage in {"narration", "montage_plan"} and status in {"failed", "cancelled"}:
            task_row = conn.execute("SELECT payload FROM creation_tasks WHERE workspace_id=? AND id=?",
                                    (grant.workspace_id, row["task_id"])).fetchone()
            payload = json.loads(task_row["payload"])
            task_stage = "narration" if stage == "narration" else "montage"
            if payload["stage"] == task_stage:
                if status == "failed" and payload["stage_status"] != "failed":
                    self.repository.task_records.fail_creation_task_stage(
                        grant.workspace_id, row["task_id"], stage=task_stage,
                        reason=reason, impact="当前制作未完成，上游有效产物保留。",
                        repair_action="修复当前阶段后点击继续制作。", retryable=True, connection=conn,
                    )
                elif status == "cancelled" and payload["stage_status"] == "running":
                    payload.update(stage_status="not_started", status="created",
                                   recovery_point=task_stage, stage_reason="user_cancelled",
                                   stage_impact="当前阶段已停止，上游有效产物保留。",
                                   stage_repair_action="需要时点击继续制作。", stage_retryable=True,
                                   updated_at=now)
                    conn.execute("UPDATE creation_tasks SET payload=?, updated_at=? WHERE workspace_id=? AND id=?",
                                 (json.dumps(payload, ensure_ascii=False), now,
                                  grant.workspace_id, row["task_id"]))
        if row["status"] == "running":
            if status == 'succeeded' and final_output_refs is not None:
                self.repository.job_records.finish_job_run(grant.workspace_id, grant.owner_id, status='succeeded',
                    output_refs=final_output_refs, connection=conn)
            elif published_refs_json is not None:
                changed = conn.execute(
                    "UPDATE job_runs SET status='succeeded', progress=100, output_refs_json=?, "
                    "failure_reason=NULL, impact=NULL, repair_action=NULL, finished_at=?, updated_at=? "
                    "WHERE workspace_id=? AND id=? AND status='running'",
                    (published_refs_json, now, now, grant.workspace_id, grant.owner_id),
                ).rowcount
                if changed != 1:
                    raise ValueError("外层制作作业状态已变化")
            else:
                changed = conn.execute(
                    "UPDATE job_runs SET status=?, progress=CASE WHEN ?='succeeded' THEN 100 WHEN ?='queued' THEN ? ELSE progress END, "
                    "failure_reason=?, impact=?, repair_action=?, finished_at=?, updated_at=? "
                    "WHERE workspace_id=? AND id=? AND status='running'",
                    (status, status, status, 33 if stage == "narration" else 66, reason,
                     None if status in {"queued", "succeeded"} else "当前制作未完成，上游产物保留。",
                     None if status in {"queued", "succeeded"} else "检查首个失败原因后继续制作。",
                     None if status == "queued" else now, now, grant.workspace_id, grant.owner_id),
                ).rowcount
                if changed != 1:
                    raise ValueError("外层制作作业状态已变化")
        event_id = f"event_{grant.owner_id}_{stage}_{status}"
        if stage == 'render' and conn.execute('SELECT 1 FROM task_events WHERE workspace_id=? AND id=?',
                (grant.workspace_id, event_id)).fetchone() is not None:
            event_id = f'{event_id}_{grant.request_id}'
        conn.execute(
            "INSERT OR IGNORE INTO task_events "
            "(id,workspace_id,task_id,job_id,event_type,payload_json,created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (event_id, grant.workspace_id, row["task_id"], grant.owner_id,
             "creation_execution_stage",
             json.dumps({"stage": stage, "status": "completed" if status in {"queued", "succeeded"} else status,
                         **({'request_id': grant.request_id, 'unit_key': grant.unit_key} if stage == 'render' else {}),
                         **({"output": output} if output else {}),
                         **({"reason": reason} if reason else {})}, ensure_ascii=False), now),
        )
        return event_id

    def recover_generated_segment(self, job, actor, scheduler, *, request_id, write_guard=None):
        """Recover only a settled legacy single-section result, never execute TTS."""
        import fcntl
        import stat
        import wave
        from app.creation.narration_pcm import prepare_narration_source, verify_narration_source
        from app.narration import _safe_component, _pronunciation_dictionary
        from app.creation.narration_artifacts import NarrationArtifactRecord
        from app.profiles.contracts import profile_cache_identity
        from app.profile_reference_media import ProfileReferenceInput

        request = scheduler._get(request_id)
        if (job.kind != KIND or job.status != 'failed' or request.state != 'failed'
                or request.last_grant_generation is None
                or request.resources.get('narration_phase') != 'segment'
                or request.resources.get('execution_mode') != 'isolated_qwen3_tts'):
            return False
        generation = request.last_grant_generation
        settled_id = f'event_{job.id}_narration_settled_{generation}'
        settled = self.repository.execution_records.get_task_event(job.workspace_id, settled_id)
        if settled.payload.get('output_file') is not None or settled.payload['output_bytes'] == 0:
            return False
        if self.segments is None or self.narration_stage is None:
            raise RecoveryBlocked('原已付费单段缺少metadata恢复入口，禁止重配音')
        owner = scheduler.owners
        if hasattr(owner, 'registrations'):
            owner = owner.registrations[DEVICE_OWNER_TYPE].owner
        with self.repository.execution_inputs.creation_execution_read() as reader:
            original_job, snapshot, event = owner._snapshot_facts(reader, job.workspace_id, job.id)
            task, script, plan = snapshot.task, snapshot.script_header, snapshot.plan
            binding = self.repository.creation_execution_jobs.creation_narration_source_binding(job.workspace_id, job.id, connection=reader)
            started = self.repository.execution_records.get_task_event(job.workspace_id,
                f'event_{job.id}_narration_started_{generation}', connection=reader)
            selected = self.repository.section_inputs.read_creation_section_input(task, script, request.resources['section_id'], connection=reader)
            section, pending = selected['section'], selected['audio']
        resources = request.resources
        usage_id = f'{request.id}:{generation}'
        if (original_job != job or actor != CreationExecutionActor.from_event(job.workspace_id, event)
                or request.owner_type != DEVICE_OWNER_TYPE or request.owner_id != job.id
                or request.workspace_id != job.workspace_id or request.member_id != actor.member_id
                or request.input_digest != job.input_digest or event.get('operation')
                or settled.job_id != job.id or settled.task_id != job.task_id
                or started.job_id != job.id or started.task_id != job.task_id
                or any(item.payload.get('usage_id') != usage_id or item.payload.get('unit_key') != request.unit_key
                    for item in (started, settled))
                or binding.payload['narration_reference'] != resources['narration_reference']):
            raise RecoveryBlocked('原单段作业、许可、结算或来源身份不匹配')
        if task.stage != 'narration':
            raise RecoveryBlocked('原单段已不属于当前配音阶段')
        if (snapshot.input_digest != job.input_digest or pending is None
                or pending.status != 'pending' or pending.id != resources['segment_id'] or pending.text != section.content
                or (pending.model_id, pending.voice_profile_id, pending.voice_version, pending.language, pending.pronunciation_version)
                    != tuple(resources[name] for name in ('model_id', 'voice_profile_id', 'voice_version', 'language', 'pronunciation_version'))):
            raise RecoveryBlocked('原单段不在原声音与文案的pending边界')
        with prepare_narration_source(self.repository, task, plan, actor, binding=binding.payload) as source:
            with self.repository.execution_inputs.creation_execution_read() as reader:
                key, facts = owner.narration_unit_facts(reader, job, task, script, plan, request=request,
                    original_recovery=True)
            if key != request.unit_key or facts != resources:
                raise RecoveryBlocked('原单段文案或固定来源已变化，不能恢复缓存')
            inputs = self.repository.profile_inputs.resolve_creation_task_narration_inputs(workspace_id=job.workspace_id,
                task_id=job.task_id, voice_profile_id=resources['voice_profile_id'], voice_version=resources['voice_version'])
            reference_identity = ProfileReferenceInput(**resources['narration_reference']['reference']).identity
            # This is the original single-section cache recipe; no generator/cache lookup is entered.
            cache_payload = {'workspace_id': job.workspace_id, 'task_id': job.task_id, 'script_id': script.id,
                'text': section.content.strip(), 'language': resources['language'],
                'voice': profile_cache_identity(inputs.voice),
                'pronunciation_dictionary': _pronunciation_dictionary(
                    entries=inputs.pronunciation_entries, workspace_id=job.workspace_id,
                    person_profile_id=inputs.voice.person_profile_id, task_id=task.id),
                'provider_model_id': resources['model_id'], 'segment_id': pending.id,
                'delivery_instruction': None,
                'generation_identity': hashlib.sha256(json.dumps([None, reference_identity]).encode()).hexdigest()}
            cache_key = hashlib.sha256(json.dumps(cache_payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
            path = (Path(self.narration_stage.generator.output_root) / 'creation-tasks'
                / _safe_component(job.workspace_id) / _safe_component(job.task_id)
                / f'segment_{_safe_component(pending.id)}_{cache_key[:12]}.wav')
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            except OSError as exc:
                raise RecoveryBlocked('原已付费单段的唯一缓存不可读取，禁止重新生成') from exc
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                info = os.fstat(fd)
                def identity(value):
                    return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns)
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                        or not 0 < info.st_size <= min(settled.payload['output_bytes'], resources['max_output_bytes'])
                        or not started.created_at.timestamp() <= info.st_mtime <= settled.created_at.timestamp()):
                    raise RecoveryBlocked('原单段缓存身份或写入时间不属于原许可')
                try:
                    with os.fdopen(os.dup(fd), 'rb') as stream, wave.open(stream, 'rb') as audio:
                        rate, frames = audio.getframerate(), audio.getnframes()
                        if (audio.getcomptype() != 'NONE' or audio.getnchannels() != 1
                                or audio.getsampwidth() != 2 or rate != 24000
                                or not 0 < frames <= min(info.st_size // 2, resources['duration_seconds'] * rate)
                                or len(audio.readframes(frames)) != frames * 2):
                            raise RecoveryBlocked('原单段缓存不是完整的单声道24k PCM16')
                except (wave.Error, EOFError) as exc:
                    raise RecoveryBlocked('原单段WAV无效或不完整，禁止重新生成') from exc
                duration = frames / rate
                response = {'schema_version': 1, 'model_id': resources['model_id'], 'audio_path': str(path.resolve()),
                    'duration_seconds': round(duration, 3), 'sample_rate': rate}
                if info.st_size + len(json.dumps(response).encode()) != settled.payload['output_bytes']:
                    raise RecoveryBlocked('原单段WAV与工作进程响应字节不匹配原已结算消耗')
                sha = hashlib.sha256()
                offset = 0
                while chunk := os.pread(fd, 65536, offset):
                    sha.update(chunk)
                    offset += len(chunk)
                record = NarrationArtifactRecord(id=f'narration_{cache_key[:16]}', workspace_id=job.workspace_id,
                    task_id=job.task_id, script_id=script.id, voice_profile_id=resources['voice_profile_id'],
                    cache_key=cache_key, audio_path=str(path.resolve()), duration_seconds=duration, sample_rate=rate,
                    model_id=resources['model_id'], language=resources['language'], pronunciation_version=resources['pronunciation_version'])
                ready = replace(pending, status='ready', audio_reference=self.repository.narration_artifacts.narration_artifact_reference(cache_key),
                    duration_seconds=duration, sample_rate=rate, updated_at=datetime.now(timezone.utc))
                version = self.repository.section_inputs.stage_section_version(job.workspace_id, job.task_id, section.id)
                prepared = self.segments.prepare_video(job, event, task, section.id, record, owner, text=section.content)
                if prepared.event_type != 'segment_visual_decision_required':
                    raise RecoveryBlocked('原单段画面已不在明确等待边界，未自动继续制作')
                free_generation = scheduler.reconcile_released()
                with self.repository._connect() as conn:
                    conn.execute('BEGIN IMMEDIATE')
                    if write_guard is not None:
                        write_guard(conn)
                    current, current_snapshot, current_event = owner._snapshot_facts(conn, job.workspace_id, job.id)
                    current_task, current_script, current_plan = current_snapshot.task, current_snapshot.script_header, current_snapshot.plan
                    permit = conn.execute('SELECT state,generation FROM device_permit WHERE id=1').fetchone()
                    current_request = conn.execute('SELECT state,last_grant_generation,resources_json FROM device_work_requests WHERE id=?', (request_id,)).fetchone()
                    if (current != job or current_event != event or current_snapshot.input_digest != job.input_digest or permit is None
                            or tuple(permit) != ('free', free_generation)
                            or current_request is None or tuple(current_request)[:2] != ('failed', generation)
                            or json.loads(current_request['resources_json']) != resources
                            or self.repository.execution_records.get_task_event(job.workspace_id, settled_id, connection=conn) != settled
                            or identity(os.fstat(fd)) != identity(info) or identity(path.stat()) != identity(info)
                            or self.repository.section_inputs.stage_section_version(job.workspace_id, job.task_id, section.id, connection=conn) != version):
                        raise RecoveryBlocked('原单段恢复提交前状态、文件或许可已变化')
                    verify_narration_source(self.repository, current_task, current_plan, source, connection=conn)
                    if owner.authorization_verdict(current_task, actor, 'narration', connection=conn) != 'ready':
                        raise PermissionError('原单段恢复授权不可用')
                    current_key, current_facts = owner.narration_unit_facts(conn, current, current_task,
                        current_script, current_plan, request=request, original_recovery=True)
                    if current_key != request.unit_key or current_facts != resources:
                        raise RecoveryBlocked('原单段恢复提交前文案或来源版本已变化')
                    self.repository.narration_checkpoints.commit_creation_narration_segment(record, ready, connection=conn)
                    conn.execute("UPDATE job_runs SET status='queued',failure_reason=NULL,finished_at=NULL,updated_at=? WHERE workspace_id=? AND id=?",
                        (datetime.now(timezone.utc).isoformat(), job.workspace_id, job.id))
                    current_task.stage_status = current_task.status = 'waiting_for_user'
                    current_task.stage_reason = 'waiting_for_user'
                    current_task.stage_impact = current_task.stage_repair_action = current_task.stage_retryable = None
                    current_task.updated_at = datetime.now(timezone.utc)
                    conn.execute('UPDATE creation_tasks SET payload=?,updated_at=? WHERE workspace_id=? AND id=?',
                        (json.dumps(asdict(current_task), default=str), current_task.updated_at.isoformat(), job.workspace_id, job.task_id))
                    self.segments._validate_visual_decision(self.repository.job_records.get_job_run(job.workspace_id, job.id, connection=conn),
                        current_task, actor, owner, prepared.payload, connection=conn)
                    self.segments.persist_video_preparation_for_request(prepared, request_id, connection=conn)
                    self.repository.execution_records.append_task_event(TaskEvent(id=f'event_{job.id}_narration_recovered_{generation}',
                        workspace_id=job.workspace_id, task_id=job.task_id, job_id=job.id,
                        event_type='creation_narration_segment_recovered', payload={'request_id': request_id,
                            'permit_generation': generation, 'settled_event_id': settled_id,
                            'audio_reference': ready.audio_reference, 'sha256': sha.hexdigest(),
                            'size_bytes': info.st_size, 'cache_key': cache_key}), connection=conn)
                return True
            finally:
                os.close(fd)

    def recover_pcm_unit(self, job, actor, scheduler, *, write_guard=None):
        """Adopt a sealed original attempt after proving its process group released."""
        from app.creation.narration_pcm import prepared_receipt
        usage=self.repository.narration_units.creation_narration_usage(job.workspace_id,job.id)
        if not usage['unsettled']:
            return False
        active=usage['unsettled'][0]
        request=scheduler._get(active['request_id'])
        if request.resources.get('execution_mode')!='cpu_pcm_wav_assembly':
            return False
        if active['usage_id']!=f'{request.id}:{request.last_grant_generation}':
            raise RecoveryBlocked('原PCM开始记录与原许可代次不符')
        free_generation=scheduler.reconcile_released()
        request=scheduler._get(request.id)
        owner=scheduler.owners
        if hasattr(owner,'registrations'):
            owner=owner.registrations[DEVICE_OWNER_TYPE].owner
        with self.repository.execution_inputs.creation_execution_read() as conn:
            if job.kind in {KIND, NARRATION_EDIT_KIND}:
                original, snapshot, event = owner._snapshot_facts(conn, job.workspace_id, job.id)
                task, script, plan = snapshot.task, snapshot.script_header, snapshot.plan
            else:
                original,task,event,script,plan=owner._facts(conn,job.workspace_id,job.id)
            if (CreationExecutionActor.from_event(job.workspace_id,event)!=actor
                    or original.status=='cancelled'
                    or owner.authorization_verdict(task,actor,request.unit_key.split(':',1)[0],connection=conn)!='ready'):
                raise PermissionError('原PCM恢复的身份、授权或任务已变化')
            baseline=owner.pcm_assembly_baseline(request,conn,original_recovery=True)
            started_event=self.repository.execution_records.get_task_event(job.workspace_id,
                f'event_{job.id}_narration_started_{request.last_grant_generation}',connection=conn)
        resources=request.resources
        receipt_path=Path(baseline['receipt_path'])
        with prepared_receipt(receipt_path if receipt_path.exists() else baseline['work_path']+'.sealed.json',
            unit_id=active['usage_id'],job_id=job.id,source_digest=resources['merge_source_digest'],
            baseline=baseline,sources=resources['pcm_sources'],final=resources['merge_final']) as (receipt,verify_prepared):
            finished=datetime.fromisoformat(receipt['finished_at_utc'])
            began=datetime.fromisoformat(receipt['started_at_utc'])
            elapsed=(finished-started_event.created_at).total_seconds()
            if not 0<=receipt['elapsed_seconds']<=elapsed or began<started_event.created_at or finished<began:
                raise RecoveryBlocked('原PCM回执时钟与原started不一致')
            grant=Grant(request.id,request.workspace_id,request.owner_type,request.owner_id,request.unit_key,
                request.input_digest,request.attempt_number,request.last_grant_generation,'',scheduler.database_path)
            commit=None
            if receipt['finalized'] and job.kind==NARRATION_EDIT_KIND:
                candidate=self.repository.narration_checkpoints.narration_edit_generated(job.workspace_id,job.id)
                commit=self.narration_stage.prepare_edit_adoption(job.workspace_id,job.task_id,event['edit_proposal_id'],
                    candidate,resources,receipt)
            with self.repository._connect() as conn:
                conn.execute('BEGIN IMMEDIATE')
                if job.kind != NARRATION_EDIT_KIND and write_guard is not None:
                    write_guard(conn)
                if owner.pcm_assembly_baseline(request,conn,original_recovery=True)!=baseline:
                    raise RecoveryBlocked('原PCM恢复提交前依赖已变化')
                current_revision = None
                if job.kind in {KIND, NARRATION_EDIT_KIND}:
                    current_job, snapshot, current_event = owner._snapshot_facts(conn, job.workspace_id, job.id)
                    current_task, current_script, current_plan = snapshot.task, snapshot.script_header, snapshot.plan
                    current_revision = snapshot.input_digest
                else:
                    current_job,current_task,current_event,current_script,current_plan=owner._facts(conn,job.workspace_id,job.id)
                source_error = None
                if current_job.kind == NARRATION_EDIT_KIND:
                    try:
                        _verify_edit_origin(current_job, current_task, current_event, actor,
                            self.source_verifier, connection=conn)
                        if write_guard is not None:
                            write_guard(conn)
                    except (PermissionError, ValueError, KeyError) as exc:
                        source_error = str(exc)
                if (owner._check_facts(current_job,current_task,current_event,current_script,current_plan,
                        request.unit_key.split(':',1)[0],actor.member_id,revision=current_revision)!='ready'
                        or owner.authorization_verdict(current_task,actor,request.unit_key.split(':',1)[0],connection=conn)!='ready'):
                    raise PermissionError('原PCM恢复提交前授权或目标已变化')
                verify_prepared()
                self.repository.narration_units.settle_creation_narration_unit(grant,elapsed_seconds=elapsed,
                    output_bytes=receipt['generated_bytes'],connection=conn)
                if source_error is not None:
                    reconciled = TaskEvent(id=f'event_{job.id}_pcm_reconciled_{grant.generation}',
                        workspace_id=job.workspace_id, task_id=job.task_id, job_id=job.id,
                        event_type='narration_edit_result_reconciled', payload={
                            'request_id': request.id, 'unit_id': active['usage_id'],
                            'pcm': receipt, 'publication_blocked': True, 'reason': 'edit_source_unavailable',
                            'source_error': source_error, 'stage': 'narration_edit', 'status': 'interrupted'})
                    self.repository.creation_execution_jobs.interrupt_creation_execution(reconciled,
                        impact='原音频产物和已结算消耗保留，未发布版本。',
                        repair_action='请由真实交互重新核实原编辑来源。',
                        task_is_current=lambda _: False, connection=conn)
                    scheduler.complete_recovered_narration_pcm(conn, request,
                        generation=free_generation, checkpoint_ref=reconciled.id)
                    return True
                conn.execute("UPDATE job_runs SET status='running' WHERE workspace_id=? AND id=? AND status IN ('interrupted','running','queued')",
                    (job.workspace_id,job.id))
                if receipt['finalized']:
                    if job.kind==NARRATION_EDIT_KIND:
                        checkpoint=self._narration_edit_checkpoint(conn,grant,'succeeded',commit=commit)
                    else:
                        current_task.stage_status,current_task.status='running','running'
                        current_task.stage_reason=current_task.stage_impact=current_task.stage_repair_action=current_task.stage_retryable=None
                        conn.execute('UPDATE creation_tasks SET payload=?,updated_at=? WHERE workspace_id=? AND id=?',
                            (json.dumps(asdict(current_task),default=str),datetime.now(timezone.utc).isoformat(),job.workspace_id,job.task_id))
                        record = self.narration_stage.pcm_record(current_task, resources, receipt,
                            (segment for _, segment in self.repository.section_inputs.iter_creation_narration_sections(
                                current_task, current_script, connection=conn)))
                        self.repository.narration_completion.complete_creation_task_narration(record, connection=conn)
                        checkpoint=self._checkpoint(conn,grant,status='queued',output=record.cache_key,stage='narration')
                else:
                    checkpoint=self.repository.narration_checkpoints.checkpoint_creation_narration_merge(grant,
                        source_digest=resources['merge_source_digest'],section_ids=resources['merge_section_ids'],
                        input_references=[item['reference'] for item in resources['inputs']],pcm_receipt=receipt,connection=conn)
                scheduler.complete_recovered_narration_pcm(conn,request,generation=free_generation,checkpoint_ref=checkpoint)
            return True

    def _release_unknown_pcm(self, grant, scheduler):
        scheduler.defer_unit(grant,reason='worker_interrupted',
            retry_not_before_utc=datetime.now(timezone.utc)+timedelta(seconds=1),
            owner_database_path=self.repository.database_path,
            owner_write=lambda conn,current:self._write_interrupted(conn,current,scheduler=scheduler,
                stage=grant.unit_key.split(':',1)[0],reason='pcm_result_unknown'))

    def _execute_narration_unit(self, grant, scheduler):
        from app.granted_subprocess import GrantedCommandCancelled
        from app.narration import prepared_narration_output_limit
        if self.narration_stage is None:
            raise PermissionError('配音缺少单段执行用例')
        with self.repository._connect() as conn:
            row = conn.execute('SELECT resources_json FROM device_work_requests WHERE id=?', (grant.request_id,)).fetchone()
            permit = conn.execute('SELECT granted_at_utc FROM device_permit WHERE id=1 AND request_id=?', (grant.request_id,)).fetchone()
        if row is None or permit is None or not permit['granted_at_utc']:
            raise PermissionError('配音单元缺少原请求设备许可')
        resources = json.loads(row['resources_json'])
        if (resources.get('input_contract') != 'narration_units_v1'
                or resources.get('narration_phase') not in {'segment', 'merge'}):
            raise PermissionError('原整阶段配音契约须先转换为逐段执行')
        original_request = scheduler._get(grant.request_id)
        pcm_request = original_request if resources['narration_phase'] == 'merge' else None
        scheduler.assert_grant(grant)
        owner = scheduler.owners
        if hasattr(owner, 'registrations'):
            owner = owner.registrations[DEVICE_OWNER_TYPE].owner
        with self.repository.execution_inputs.creation_execution_read() as conn:
            job, snapshot, event = owner._snapshot_facts(conn, grant.workspace_id, grant.owner_id)
            task, plan = snapshot.task, snapshot.plan
        job, remaining_seconds, remaining_bytes = self.repository.narration_units.start_creation_narration_unit(grant, resources, None,
            pending_segment_for=self.narration_stage.pending_segment if resources['narration_phase'] == 'segment' else None)
        already_elapsed = max(0, (datetime.now(timezone.utc) - datetime.fromisoformat(permit['granted_at_utc'])).total_seconds())
        cancellation = threading.Event()
        started = time.monotonic() - already_elapsed
        context = CreationStageGrantContext(scheduler, grant,
            started + min(remaining_seconds, resources['timeout_seconds']),
            min(remaining_bytes, resources['max_output_bytes']), resources['threads'], cancellation,
            started_monotonic=started, narration_output_usage=[0])
        self.register_cancellation(grant.request_id, cancellation)
        event = self.repository.execution_records.get_task_event(job.workspace_id, f'event_{job.id}_start')
        actor = CreationExecutionActor.from_event(job.workspace_id, event.payload)
        result_bytes = 0
        output_file = None
        previous_output = self.repository.narration_units.previous_creation_narration_output(grant)

        def settle(conn, current):
            measured = context.narration_output_usage[0]
            if measured is None:
                raise RecoveryBlocked('本次配音输出消耗未知，保留原开始记录等待核对')
            return self.repository.narration_units.settle_creation_narration_unit(current,
                elapsed_seconds=max(0, time.monotonic() - started),
                output_bytes=max(measured, 0 if output_file is not None and output_file == previous_output else result_bytes),
                output_file=output_file, connection=conn)

        pcm_preparation=None
        def continue_unit(conn, current):
            if video_preparation is not None and video_preparation.event_type == 'segment_visual_planning_conflict':
                return None
            usage = self.repository.narration_units.creation_narration_usage(job.workspace_id, job.id, connection=conn)
            limits = usage['budget']
            current_task = self.repository.task_records.get_creation_task(job.workspace_id, job.task_id, connection=conn)
            if (current_task.stage == 'narration'
                    and exhausted(limits, usage['used_seconds'], usage['used_output_bytes'])):
                self.repository.narration_units.exhaust_creation_narration_budget(current, job.task_id, connection=conn)
                return None
            try:
                intent = next_creation_intent(self.repository, scheduler, job, connection=conn, pcm_preparation=pcm_preparation)
            except CreationStagePreparationRequired as pending:
                _wait_for_creation_preparation(self.repository, job, pending, connection=conn)
                return None
            return (intent, owner.verify_submission(intent, actor, connection=conn, pcm_preparation=pcm_preparation)) if intent is not None else None

        try:
            context.check()
            if resources['narration_phase'] == 'segment':
                artifact, segment, result_bytes = self.narration_stage.prepare_segment(job.workspace_id, job.task_id,
                    script_id=resources['script_id'], section_id=resources['section_id'], grant_context=context,
                    max_output_seconds=prepared_narration_output_limit(resources))
            else:
                artifact, result_bytes, pcm_receipt = self.narration_stage.prepare_merge(job.workspace_id, job.task_id,
                    script_id=resources['script_id'],
                    input_references=[item['reference'] for item in resources['inputs']], grant_context=context)
                segment = None
            pcm_preparation=owner.prepare_pcm_sources(job,generated=artifact if segment is not None else None,
                section_id=segment.source_section_id if segment is not None else None) if segment is not None or not resources['merge_final'] else None
            from app.creation.duration_requirement import DurationConflict
            try:
                video_preparation = (self.segments.prepare_video(job,event.payload,task,segment.source_section_id,
                    artifact,owner,text=segment.text)
                    if self.segments is not None and segment is not None and plan.presenter_selection is None
                    and plan.material_selection_mode == "automatic" else None)
            except DurationConflict as conflict:
                video_preparation = self.segments.planning_conflict_event(job,task,segment.source_section_id,artifact,conflict)
            if artifact is not None:
                try:
                    output_stat = Path(artifact.audio_path).stat()
                except OSError as exc:
                    context.narration_output_usage[0] = None
                    raise RecoveryBlocked('配音最终产物的消耗状态不可读取') from exc
                output_file = {'cache_key': artifact.cache_key, 'size_bytes': output_stat.st_size,
                    'mtime_ns': output_stat.st_mtime_ns, 'ctime_ns': output_stat.st_ctime_ns,
                    'path_identity': hashlib.sha256(str(Path(artifact.audio_path).resolve()).encode()).hexdigest()}
            context.check()

            def commit(conn, current):
                if self._application_quit.is_set():
                    raise GrantedCommandCancelled('应用退出，先结算原配音单元消耗')
                if segment is None:
                    current_task = self.repository.task_records.get_creation_task(job.workspace_id, job.task_id, connection=conn)
                    if owner.authorization_verdict(current_task, actor, 'narration',
                            connection=conn, check_scope=False) != 'ready':
                        raise PermissionError('原PCM提交前任务授权已变化')
                    if owner.pcm_assembly_baseline(pcm_request, conn) != resources['pcm_assembly']:
                        raise RecoveryBlocked('原PCM提交前来源或检查点已变化')
                elif owner.check_current(original_request, conn) != 'ready':
                    raise RecoveryBlocked('原单段提交前授权、完整文案或来源已变化，保留原开始记录和已生成结果')
                settle(conn, current)
                if segment is None:
                    if not resources['merge_final']:
                        return self.repository.narration_checkpoints.checkpoint_creation_narration_merge(current,
                            source_digest=resources['merge_source_digest'], section_ids=resources['merge_section_ids'],
                            input_references=[item['reference'] for item in resources['inputs']],
                            pcm_receipt=pcm_receipt, connection=conn)
                    self.repository.narration_completion.complete_creation_task_narration(artifact, connection=conn)
                    return self._checkpoint(conn, current, status='queued', output=artifact.cache_key, stage='narration')
                if video_preparation is not None:
                    self.segments.persist_video_preparation(video_preparation,current,connection=conn)
                return self.repository.narration_checkpoints.checkpoint_creation_narration_segment(current, artifact, segment, resources['ordinal'], connection=conn)

            scheduler.complete_unit(grant, checkpoint_database_path=self.repository.database_path,
                checkpoint_write=commit, next_unit_write=continue_unit)
        except Exception as exc:
            if isinstance(exc, HostResourceRefusal):
                self.last_resource_refusal = exc
            if resources.get('execution_mode')=='cpu_pcm_wav_assembly' and (
                    context.narration_output_usage[0] is None or context.narration_output_usage[0]>0
                    or Path(resources['pcm_assembly']['receipt_path']+'.manifest.json').exists()):
                context.narration_output_usage[0]=None
                if self.repository.job_records.get_job_run(job.workspace_id,job.id).status=='cancelled':
                    scheduler.complete_unit(grant,checkpoint_database_path=self.repository.database_path,
                        checkpoint_write=lambda conn,current:self._checkpoint(conn,current,status='cancelled',
                            reason='user_cancelled_result_unknown',stage='narration'),cancelled=True)
                else:
                    self._release_unknown_pcm(grant,scheduler)
                raise RecoveryBlocked('原PCM结果未知，释放进程后查询同一started回执') from exc
            if isinstance(exc, RecoveryBlocked) and not (
                    isinstance(exc, HostResourceRefusal) and exc.recoverable_pressure):
                raise
            cancelled = self.repository.job_records.get_job_run(job.workspace_id, job.id).status == 'cancelled'
            quitting = self._application_quit.is_set() and not cancelled
            pressure = isinstance(exc, HostResourceRefusal) and exc.recoverable_pressure
            diagnostic = getattr(exc, 'command_diagnostics', None)
            failure_reason = str(exc)
            if pressure and diagnostic and diagnostic.get('before_termination_returncode') not in {None, 0}:
                pressure = False
                failure_reason = (diagnostic['stderr'].decode('utf-8', errors='replace')[-4000:]
                    or f"worker exit {diagnostic['before_termination_returncode']}")
            if quitting or pressure or isinstance(exc, PermissionError):
                reason = 'application_quit' if quitting else 'resource_pressure' if pressure else 'task_authorization_unavailable'
                def interrupted(conn, current, error=exc):
                    settle(conn, current)
                    self._write_interrupted(conn, current, scheduler=scheduler, stage='narration', reason=reason,
                        decision=error.decision if isinstance(error, HostResourceRefusal) else None)
                scheduler.defer_unit(grant, reason='resource_pressure' if pressure else 'worker_interrupted',
                    retry_not_before_utc=datetime.now(timezone.utc) + timedelta(seconds=30 if pressure else 1 if quitting else 60),
                    owner_database_path=self.repository.database_path, owner_write=interrupted)
            elif cancelled or isinstance(exc, GrantedCommandCancelled):
                def stopped(conn, current):
                    settle(conn, current)
                    return self._checkpoint(conn, current, status='cancelled', stage='narration', reason='user_cancelled')
                scheduler.complete_unit(grant, checkpoint_database_path=self.repository.database_path,
                    checkpoint_write=stopped, cancelled=True)
            else:
                def failed(conn, current, reason=failure_reason):
                    settle(conn, current)
                    return self._checkpoint(conn, current, status='failed', stage='narration', reason=reason)
                scheduler.fail_unit(grant, reason='creation_narration_failed', failure_write=failed)
        finally:
            with self._cancellation_lock:
                self._cancellations.pop(grant.request_id, None)

    def _execute_upstream(self, grant, scheduler, stage):
        from app.granted_subprocess import GrantedCommandCancelled
        if stage == 'person_render' and self.person_stage is None or (stage != 'person_render' and (stage == 'narration' and self.narration_stage is None or (stage != 'narration' and (stage != 'montage_plan' or self.montage_stage is None)))):
            raise PermissionError('该制作阶段没有受许可执行者')
        with self.repository._connect() as conn:
            row = conn.execute('SELECT resources_json FROM device_work_requests WHERE id=?', (grant.request_id,)).fetchone()
            permit = conn.execute('SELECT granted_at_utc FROM device_permit WHERE id=1').fetchone()
        if row is None or permit is None or (not permit['granted_at_utc']):
            raise PermissionError('制作阶段缺少当前设备许可')
        resources = json.loads(row['resources_json'])
        if resources.get('kind') != f'creation_{stage}' or 'timeout_seconds' not in resources:
            raise PermissionError('制作阶段资源预算未标定')
        elapsed = max(0, (datetime.now(timezone.utc) - datetime.fromisoformat(permit['granted_at_utc'])).total_seconds())
        cancellation = threading.Event()
        context = CreationStageGrantContext(scheduler, grant, time.monotonic() + resources['timeout_seconds'] - elapsed, resources['max_output_bytes'], resources.get('threads', 1), cancellation)
        self.register_cancellation(grant.request_id, cancellation)
        job = self.repository.job_records.get_job_run(grant.workspace_id, grant.owner_id)
        try:
            context.check()
            if job.status == 'running':
                with self.repository._connect() as conn:
                    conn.execute("UPDATE job_runs SET status='interrupted' WHERE workspace_id=? AND id=? AND status='running'", (job.workspace_id, job.id))
            job = self.repository.job_records.claim_job_run(job.workspace_id, job.id)
            if stage == 'person_render':
                self.repository.execution_records.append_task_event(TaskEvent(id=f'event_{job.id}_person_render_running_{grant.request_id}_{grant.generation}', workspace_id=job.workspace_id, task_id=job.task_id, job_id=job.id, event_type='creation_execution_stage', payload={'stage': stage, 'status': 'running'}, created_at=datetime.now(timezone.utc)))
            current_task = self.repository.task_records.get_creation_task(job.workspace_id, job.task_id)
            owner = scheduler.owners
            if hasattr(owner, 'registrations'):
                owner = owner.registrations[DEVICE_OWNER_TYPE].owner

            event = self.repository.creation_execution_jobs.creation_execution_input(job.workspace_id, job.id)
            if event.get('operation') == 'regenerate_storyboard':
                from app.creation.storyboard_regeneration import StoryboardRegeneration
                if stage != 'montage_plan':
                    raise PermissionError('故事板重算不得执行配音或渲染')
                regeneration = StoryboardRegeneration(self.repository, self.montage_stage)
                prepared = regeneration.prepare(job, event, context)
                context.check()
                def commit_storyboard(conn, current):
                    if owner.check_current(scheduler._get(grant.request_id), conn) != 'ready':
                        raise PermissionError('原故事板重算提交前授权或来源已变化')
                    output = regeneration.commit(job, event, prepared, conn)
                    return self._checkpoint(conn, current, status='succeeded', output=output, stage=stage)
                scheduler.complete_unit(grant, checkpoint_database_path=self.repository.database_path,
                    checkpoint_write=commit_storyboard)
                return

            def valid(current):
                return owner.person_valid(current) if stage == 'person_render' else upstream_stage_valid(self.repository, current, stage) or (stage == 'montage_plan' and montage_waiting_for_confirmation(self.repository, current))
            already_valid = valid(current_task)
            if already_valid and stage == 'montage_plan':
                from app.creation.montage_stage_use_case import verify_saved_montage_preparation
                request = scheduler._get(grant.request_id)
                with self.repository.execution_inputs.creation_execution_read() as reader:
                    observed = self.repository.task_records.get_creation_task(job.workspace_id, job.task_id, connection=reader)
                    base = (self.repository.timeline_records.get_timeline_version(job.workspace_id, observed.current_timeline_version_id,
                        connection=reader) if observed.current_timeline_version_id else None)
                    needs_base = base is None or not isinstance(base.snapshot.get('montage'), dict)
                    if needs_base:
                        saved_payload = self.repository.get_creation_task_montage_plan(job.workspace_id, job.task_id, connection=reader)
                        verify_saved_montage_preparation(self.repository, observed, saved_payload, request, connection=reader)
                if needs_base:
                    saved = creation_task_montage_plan_from_payload(saved_payload)
                    def verify_base(conn, current):
                        persisted = self.repository.get_creation_task_montage_plan(job.workspace_id, job.task_id, connection=conn)
                        verify_saved_montage_preparation(self.repository, current, persisted, request, connection=conn)
                        if owner.check_current(request, conn) != 'ready':
                            raise PermissionError('原故事板基础版本提交前授权已变化')
                    self.montage_stage.metadata.ensure_montage_base(job.workspace_id, current_task, saved,
                        verify_inputs=verify_base)
            if not already_valid:
                if stage == 'person_render':
                    self.person_stage.generate_stage(job.workspace_id, job.task_id, context)
                elif stage == 'narration':
                    raise PermissionError('整阶段配音执行已退役，须使用单段或合并许可')
                else:
                    self.montage_stage.generate(job.workspace_id, job.task_id, grant_context=context)
            context.check()
            task = self.repository.task_records.get_creation_task(job.workspace_id, job.task_id)
            if not valid(task):
                raise ValueError('制作阶段未产生匹配当前文案的可用结果')
            original = CreationExecutionActor.from_event(job.workspace_id, self.repository.execution_records.get_task_event(job.workspace_id, f'event_{job.id}_start').payload)
            preparation_wait = None
            try:
                next_intent = next_creation_intent(self.repository, scheduler, job)
            except CreationStagePreparationRequired as pending:
                preparation_wait = pending
                next_intent = None
            output = task.narration_cache_key if stage == 'narration' else ','.join((item.id for item in self.repository.person_renders.list_person_renders(task.workspace_id, task.id) if item.status == 'ready')) if stage == 'person_render' else task.montage_plan_id
            def checkpoint(conn, current):
                if stage in {'montage_plan', 'person_render'} and owner.check_current(scheduler._get(grant.request_id), conn) != 'ready':
                    raise PermissionError('原制作检查点提交前授权或来源已变化')
                result = self._checkpoint(conn, current, status='queued', output=output, stage=stage,
                    reason='waiting_for_user' if next_intent is None and preparation_wait is None else None)
                if preparation_wait is not None:
                    _wait_for_creation_preparation(self.repository, job, preparation_wait, connection=conn)
                return result
            scheduler.complete_unit(grant, checkpoint_database_path=self.repository.database_path,
                checkpoint_write=checkpoint, next_intent=next_intent, actor=original)
        except HostResourceRefusal as exc:
            if self._pause_for_quit(grant, scheduler):
                return
            self.last_resource_refusal = exc
            if not exc.recoverable_pressure:
                raise
            diagnostics = getattr(exc, 'command_diagnostics', None)
            natural_exit = diagnostics.get('before_termination_returncode') if diagnostics else None
            if natural_exit is not None and natural_exit != 0:
                reason = diagnostics['stderr'].decode('utf-8', errors='replace')[-4000:]
                scheduler.fail_unit(grant, reason=f'creation_{stage}_failed', failure_write=lambda conn, current: self._checkpoint(conn, current, status='failed', reason=reason or f'worker exit {natural_exit}', stage=stage))
            elif self.repository.job_records.get_job_run(job.workspace_id, job.id).status == 'cancelled' or cancellation.is_set():
                scheduler.complete_unit(grant, checkpoint_database_path=self.repository.database_path, checkpoint_write=lambda conn, current: self._checkpoint(conn, current, status='cancelled', stage=stage), cancelled=True)
            else:
                scheduler.defer_unit(grant, reason='resource_pressure',
                    retry_not_before_utc=datetime.now(timezone.utc) + timedelta(seconds=30),
                    owner_database_path=self.repository.database_path,
                    owner_write=lambda conn, current, error=exc: self._write_interrupted(conn, current,
                        scheduler=scheduler, stage=stage, reason="resource_pressure", decision=error.decision))
        except RecoveryBlocked:
            raise
        except GrantedCommandCancelled:
            if self._pause_for_quit(grant, scheduler):
                return
            scheduler.complete_unit(grant, checkpoint_database_path=self.repository.database_path, checkpoint_write=lambda conn, current: self._checkpoint(conn, current, status='cancelled', reason='user_cancelled', stage=stage), cancelled=True)
        except Exception as exc:
            if self._pause_for_quit(grant, scheduler):
                return
            if self.repository.job_records.get_job_run(job.workspace_id, job.id).status == 'cancelled':
                scheduler.complete_unit(grant, checkpoint_database_path=self.repository.database_path, checkpoint_write=lambda conn, current: self._checkpoint(conn, current, status='cancelled', stage=stage), cancelled=True)
            elif isinstance(exc, PermissionError):
                if not self._defer_permission_loss(grant, scheduler):
                    raise
            else:
                reason = str(exc)
                scheduler.fail_unit(grant, reason=f'creation_{stage}_failed', failure_write=lambda conn, current: self._checkpoint(conn, current, status='failed', reason=reason, stage=stage))
        finally:
            with self._cancellation_lock:
                self._cancellations.pop(grant.request_id, None)

    def _person_edit_checkpoint(self, conn, grant, status, *, commit=None, reason=None):
        if status == "succeeded" and self._application_quit.is_set():
            from app.granted_subprocess import GrantedCommandCancelled
            raise GrantedCommandCancelled("应用退出，保存原任务暂停点")
        row = conn.execute("SELECT task_id,status FROM job_runs WHERE workspace_id=? AND id=? AND kind=?",
                           (grant.workspace_id, grant.owner_id, PERSON_EDIT_KIND)).fetchone()
        if row is None or row["status"] not in {"running", "cancelled"}:
            raise ValueError("人物编辑作业不在可提交状态")
        if row["status"] == "cancelled" and status != "cancelled":
            raise ValueError("已取消的人物编辑不能提交版本")
        if status == "succeeded":
            job = self.repository.job_records.get_job_run(grant.workspace_id, grant.owner_id, connection=conn)
            task = self.repository.task_records.get_creation_task(grant.workspace_id, job.task_id, connection=conn)
            event = self.repository.execution_records.get_task_event(grant.workspace_id, f'event_{job.id}_start', connection=conn)
            if event.task_id != task.id or event.job_id != job.id:
                raise PermissionError('编辑开始记录不属于原作业')
            _verify_edit_origin(job, task, event.payload,
                CreationExecutionActor.from_event(grant.workspace_id, event.payload),
                self.source_verifier, connection=conn)
        operation = commit(conn) if status == "succeeded" else None
        now = datetime.now(timezone.utc).isoformat()
        conn.execute("UPDATE job_runs SET status=?,progress=?,failure_reason=?,impact=?,repair_action=?,"
                     "finished_at=?,updated_at=? WHERE workspace_id=? AND id=?",
                     (status, 100 if status == "succeeded" else 0, reason,
                      None if status == "succeeded" else "目标镜头和当前时间线保持不变。",
                      None if status == "succeeded" else "修复原因后重新预览人物修改。",
                      now, now, grant.workspace_id, grant.owner_id))
        event_id = f"event_{grant.owner_id}_person_edit_{status}"
        payload = {"status": status}
        if operation is not None:
            payload.update(operation_id=operation.id, result_version_id=operation.result_version_id)
        if reason:
            payload["reason"] = reason
        conn.execute("INSERT INTO task_events (id,workspace_id,task_id,job_id,event_type,payload_json,created_at) "
                     "VALUES (?,?,?,?,?,?,?)", (event_id, grant.workspace_id, row["task_id"], grant.owner_id,
                     "person_edit_finished", json.dumps(payload, ensure_ascii=False), now))
        return event_id

    def _execute_person_edit(self, grant, scheduler):
        from app.granted_subprocess import GrantedCommandCancelled
        token = set_workspace_context(grant.workspace_id)
        cancellation = threading.Event()
        self.register_cancellation(grant.request_id, cancellation)
        try:
            job = self.repository.job_records.get_job_run(grant.workspace_id, grant.owner_id)
            with self.repository._connect() as conn:
                row = conn.execute('SELECT resources_json FROM device_work_requests WHERE id=?', (grant.request_id,)).fetchone()
                permit = conn.execute('SELECT granted_at_utc FROM device_permit WHERE id=1').fetchone()
            resources = json.loads(row['resources_json'])
            if resources.get('kind') != 'creation_person_render' or not permit['granted_at_utc']:
                raise PermissionError('人物编辑缺少专属资源许可')
            elapsed = max(0, (datetime.now(timezone.utc) - datetime.fromisoformat(permit['granted_at_utc'])).total_seconds())
            context = CreationStageGrantContext(scheduler, grant, time.monotonic() + resources['timeout_seconds'] - elapsed, resources['max_output_bytes'], resources['threads'], cancellation)
            if job.status == 'running':
                with self.repository._connect() as conn:
                    conn.execute("UPDATE job_runs SET status='interrupted' WHERE workspace_id=? AND id=? AND status='running'", (job.workspace_id, job.id))
            if job.status != 'cancelled':
                job = self.repository.job_records.claim_job_run(job.workspace_id, job.id)
            context.check()
            event = self.repository.execution_records.get_task_event(job.workspace_id, f'event_{job.id}_start')
            commit = self.person_stage.prepare_edit(job.workspace_id, job.task_id, context, event.payload['edit_proposal_id'])
            context.check()
            scheduler.complete_unit(grant, checkpoint_database_path=self.repository.database_path, checkpoint_write=lambda conn, current: self._person_edit_checkpoint(conn, current, 'succeeded', commit=commit))
        except RecoveryBlocked:
            raise
        except Exception as exc:
            if self._pause_for_quit(grant, scheduler):
                return
            if isinstance(exc, PermissionError) and self._defer_permission_loss(grant, scheduler):
                return
            cancelled = isinstance(exc, GrantedCommandCancelled) or cancellation.is_set() or self.repository.job_records.get_job_run(grant.workspace_id, grant.owner_id).status == 'cancelled'
            if cancelled:
                scheduler.complete_unit(grant, checkpoint_database_path=self.repository.database_path, checkpoint_write=lambda conn, current: self._person_edit_checkpoint(conn, current, 'cancelled', reason='user_cancelled'), cancelled=True)
            else:
                reason = str(exc)
                scheduler.fail_unit(grant, reason='person_edit_failed', failure_write=lambda conn, current: self._person_edit_checkpoint(conn, current, 'failed', reason=reason))
        finally:
            reset_workspace_context(token)
            with self._cancellation_lock:
                self._cancellations.pop(grant.request_id, None)

    def _narration_edit_checkpoint(self, conn, grant, status, *, commit=None, reason=None):
        if status == "succeeded" and self._application_quit.is_set():
            from app.granted_subprocess import GrantedCommandCancelled
            raise GrantedCommandCancelled("应用退出，保存原任务暂停点")
        row = conn.execute("SELECT task_id,status FROM job_runs WHERE workspace_id=? AND id=? AND kind=?",
                           (grant.workspace_id, grant.owner_id, NARRATION_EDIT_KIND)).fetchone()
        if row is None or row["status"] not in {"running", "cancelled"}:
            raise ValueError("配音编辑作业不在可提交状态")
        if row["status"] == "cancelled" and status != "cancelled":
            raise ValueError("已取消的配音编辑不能提交版本")
        if status == "succeeded":
            job = self.repository.job_records.get_job_run(grant.workspace_id, grant.owner_id, connection=conn)
            task = self.repository.task_records.get_creation_task(grant.workspace_id, job.task_id, connection=conn)
            event = self.repository.execution_records.get_task_event(grant.workspace_id, f'event_{job.id}_start', connection=conn)
            if event.task_id != task.id or event.job_id != job.id:
                raise PermissionError('编辑开始记录不属于原作业')
            _verify_edit_origin(job, task, event.payload,
                CreationExecutionActor.from_event(grant.workspace_id, event.payload),
                self.source_verifier, connection=conn)
        operation = commit(conn) if status == "succeeded" else None
        if operation is not None:
            start = conn.execute("SELECT payload_json FROM task_events WHERE workspace_id=? AND job_id=? AND id=?",
                                 (grant.workspace_id, grant.owner_id, f"event_{grant.owner_id}_start")).fetchone()
            current = conn.execute("SELECT payload FROM creation_tasks WHERE workspace_id=? AND id=?",
                                   (grant.workspace_id, row["task_id"])).fetchone()
            persisted = conn.execute("SELECT proposal_id,base_version_id,result_version_id,status FROM edit_operations "
                                     "WHERE workspace_id=? AND task_id=? AND id=? AND operation_type='RegenerateNarrationSegment'",
                                     (grant.workspace_id, row["task_id"], operation.id)).fetchone()
            if (operation.workspace_id != grant.workspace_id or operation.task_id != row["task_id"]
                    or operation.operation_type != "RegenerateNarrationSegment" or operation.status != "applied"
                    or not operation.result_version_id
                    or operation.proposal_id != json.loads(start["payload_json"])["edit_proposal_id"]
                    or persisted is None
                    or tuple(persisted) != (operation.proposal_id, operation.base_version_id, operation.result_version_id, "applied")
                    or json.loads(current["payload"])["current_timeline_version_id"] != operation.result_version_id):
                raise ValueError("配音编辑检查点未保存当前精确版本")
        elif status == "succeeded":
            raise ValueError("配音编辑缺少已提交的版本操作")
        now = datetime.now(timezone.utc).isoformat()
        conn.execute("UPDATE job_runs SET status=?,progress=?,failure_reason=?,impact=?,repair_action=?,"
                     "finished_at=?,updated_at=? WHERE workspace_id=? AND id=?",
                     (status, 100 if status == "succeeded" else 0, reason,
                      None if status == "succeeded" else "当前时间线与原配音保持不变。",
                      None if status == "succeeded" else "修复原因后重新预览配音修改。",
                      now, now, grant.workspace_id, grant.owner_id))
        event_id = f"event_{grant.owner_id}_narration_edit_{status}"
        payload = {"status": status, "request_id": grant.request_id,
                   "unit_key": grant.unit_key, "attempt_number": grant.attempt_number}
        if operation is not None:
            payload.update(operation_id=operation.id, result_version_id=operation.result_version_id)
        if reason:
            payload["reason"] = reason
        conn.execute("INSERT INTO task_events (id,workspace_id,task_id,job_id,event_type,payload_json,created_at) "
                     "VALUES (?,?,?,?,?,?,?)", (event_id, grant.workspace_id, row["task_id"], grant.owner_id,
                     "narration_edit_finished", json.dumps(payload, ensure_ascii=False), now))
        return event_id

    def _execute_narration_edit(self, grant, scheduler):
        from app.narration import prepared_narration_output_limit

        scheduler.assert_grant(grant)
        with self.repository._connect() as conn:
            row=conn.execute('SELECT * FROM device_work_requests WHERE id=?',(grant.request_id,)).fetchone()
            permit=conn.execute('SELECT granted_at_utc FROM device_permit WHERE id=1 AND request_id=?',(grant.request_id,)).fetchone()
        request = scheduler._request(row)
        resources = request.resources
        if resources.get('input_contract')!='narration_units_v1' or permit is None or not permit['granted_at_utc']:
            raise PermissionError('旧局部配音请求须先按原Job转换为有界单元，未调用模型')
        owner=scheduler.owners
        if hasattr(owner,'registrations'):
            owner=owner.registrations[DEVICE_OWNER_TYPE].owner
        with self.repository.execution_inputs.creation_execution_read() as conn:
            _job, snapshot, event = owner._snapshot_facts(conn, grant.workspace_id, grant.owner_id)
            task, plan = snapshot.task, snapshot.plan
        actor=CreationExecutionActor.from_event(grant.workspace_id,event)
        job,remaining_seconds,remaining_bytes=self.repository.narration_units.start_creation_narration_unit(grant,resources,[])
        started=time.monotonic()-max(0,(datetime.now(timezone.utc)-datetime.fromisoformat(permit['granted_at_utc'])).total_seconds())
        cancellation=threading.Event()
        context=CreationStageGrantContext(scheduler,grant,started+min(remaining_seconds,resources['timeout_seconds']),
            min(remaining_bytes,resources['max_output_bytes']),resources['threads'],cancellation,
            started_monotonic=started,narration_output_usage=[0])
        self.register_cancellation(grant.request_id,cancellation)
        def settle(conn,current):
            measured=context.narration_output_usage[0]
            if measured is None:
                raise RecoveryBlocked('原局部配音的消耗未知，保留原started等待对账')
            return self.repository.narration_units.settle_creation_narration_unit(current,
                elapsed_seconds=max(0,time.monotonic()-started),output_bytes=measured,connection=conn)
        pcm_preparation=None
        adoption_preparation_failed = False
        def next_unit(conn,current):
            current_job=self.repository.job_records.get_job_run(job.workspace_id,job.id,connection=conn)
            current_task=self.repository.task_records.get_creation_task(job.workspace_id,job.task_id,connection=conn)
            key,_=owner.narration_edit_facts(current_job,current_task,event,plan,connection=conn,pcm_preparation=pcm_preparation)
            intent=SubmissionIntent(job.workspace_id,DEVICE_OWNER_TYPE,job.id,job.input_digest,key,SchedulePolicy())
            return intent,owner.verify_submission(intent,actor,connection=conn,pcm_preparation=pcm_preparation)
        try:
            if resources['narration_phase']=='segment_edit':
                proposal=self.repository.edit_records.get_edit_proposal(job.workspace_id,event['edit_proposal_id'])
                payload=proposal.operation['payload']
                segment,artifact=self.narration_stage.generate_segment_edit(workspace_id=job.workspace_id,task=task,
                    segment_id=payload['narration_segment_id'],delivery_instruction=payload.get('delivery_instruction'),
                    generation_identity=proposal.id,context=context,
                    max_output_seconds=prepared_narration_output_limit(resources))
                pcm_preparation=owner.prepare_pcm_sources(job,generated=artifact,section_id=segment.source_section_id)
                context.narration_output_usage[0]=max(context.narration_output_usage[0],Path(artifact.audio_path).stat().st_size)
                def checkpoint(conn,current):
                    settle(conn,current)
                    return self.repository.narration_checkpoints.checkpoint_narration_edit_generated(current,artifact,segment,grant.unit_key,connection=conn)
                scheduler.complete_unit(grant,checkpoint_database_path=self.repository.database_path,
                    checkpoint_write=checkpoint,next_unit_write=next_unit)
            else:
                candidate = self.repository.narration_checkpoints.narration_edit_generated(job.workspace_id, job.id)
                receipt = context.run_pcm_assembly(resources)
                try:
                    commit = self.narration_stage.prepare_edit_adoption(job.workspace_id, job.task_id,
                        event['edit_proposal_id'], candidate, resources, receipt)
                except Exception:
                    # The media receipt is known and adoption has not entered a
                    # transaction. A refusal here cannot make PCM use unknown.
                    adoption_preparation_failed = True
                    raise
                pcm_preparation=owner.prepare_pcm_sources(job) if not receipt['finalized'] else None
                def checkpoint(conn,current):
                    if receipt['finalized'] and owner.check_current(request, conn) != 'ready':
                        raise PermissionError('原局部配音最终采用前身份、授权或依赖已变化')
                    settle(conn,current)
                    if receipt['finalized']:
                        return self._narration_edit_checkpoint(conn,current,'succeeded',commit=commit)
                    return self.repository.narration_checkpoints.checkpoint_creation_narration_merge(current,
                        source_digest=resources['merge_source_digest'],section_ids=resources['merge_section_ids'],
                        input_references=[item['reference'] for item in resources['inputs']],pcm_receipt=receipt,connection=conn)
                scheduler.complete_unit(grant,checkpoint_database_path=self.repository.database_path,
                    checkpoint_write=checkpoint,next_unit_write=None if receipt['finalized'] else next_unit)
        except Exception as exc:
            pcm_started=resources.get('execution_mode')=='cpu_pcm_wav_assembly' and (
                context.narration_output_usage[0] is None or context.narration_output_usage[0]>0
                or Path(resources['pcm_assembly']['receipt_path']+'.manifest.json').exists())
            cancelled=self.repository.job_records.get_job_run(job.workspace_id,job.id).status=='cancelled'
            if context.narration_output_usage[0] is None or (pcm_started and not adoption_preparation_failed):
                context.narration_output_usage[0]=None
                if cancelled:
                    scheduler.complete_unit(grant,checkpoint_database_path=self.repository.database_path,
                        checkpoint_write=lambda conn,current:self._narration_edit_checkpoint(conn,current,'cancelled',
                            reason='user_cancelled_result_unknown'),cancelled=True)
                else:
                    self._release_unknown_pcm(grant,scheduler)
                raise RecoveryBlocked('原局部配音结果或消耗未知，须查询原单元') from exc
            if cancelled:
                def cancel(conn,current):
                    settle(conn,current)
                    return self._narration_edit_checkpoint(conn,current,'cancelled',reason='user_cancelled')
                scheduler.complete_unit(grant,checkpoint_database_path=self.repository.database_path,
                    checkpoint_write=cancel,cancelled=True)
                return
            if self._application_quit.is_set():
                def pause(conn,current):
                    settle(conn,current)
                    return self._write_interrupted(conn,current,scheduler=scheduler,stage='narration_edit',reason='application_quit')
                scheduler.defer_unit(grant,reason='worker_interrupted',
                    retry_not_before_utc=datetime.now(timezone.utc)+timedelta(seconds=1),
                    owner_database_path=self.repository.database_path,owner_write=pause)
                return
            def fail(conn,current, error=exc):
                settle(conn,current)
                return self._narration_edit_checkpoint(conn,current,'failed',reason=str(error))
            scheduler.fail_unit(grant,reason='narration_edit_failed',failure_write=fail)
        finally:
            with self._cancellation_lock:
                self._cancellations.pop(grant.request_id,None)

    def execute(self, grant: Grant, scheduler: DeviceScheduler) -> None:
        if grant.unit_key.startswith('native_command:') and self.native_case is not None:
            return self.native_case.execute(grant,scheduler,self)
        if grant.unit_key.startswith(('segment_video:', 'segment_revision:')) and self.segments is not None:
            return self.segments.execute(grant,scheduler,self)
        if self._pause_for_quit(grant, scheduler):
            return
        try:
            self._execute(grant, scheduler)
        except RecoveryBlocked:
            raise
        except Exception:
            if not self._pause_for_quit(grant, scheduler):
                raise

    def _notify_render_completed(self, job):
        if self._application_quit.is_set() or self.on_render_completed is None:
            return
        try:
            self.on_render_completed(job.workspace_id, job.task_id, job.id)
        except Exception:
            logger.exception("Rendered output committed; independent quality scheduling remains pending")

    def _execute_media_assembly(self, grant, scheduler):
        from app.creation.execution_budget_scope import ExecutionBudgetScopes
        from app.granted_subprocess import GrantedCommandCancelled
        packet_copy = grant.unit_key.startswith('render:packet-copy:v1:')
        sidecar = grant.unit_key.startswith('render:subtitle-sidecar:v1:')
        delivery = sidecar or grant.unit_key.startswith(('render:audio-encode:v1:', 'render:final-mux:v1:'))
        adoption = grant.unit_key.startswith('render:delivery-adopt:v1:')
        picture_leaf = grant.unit_key.startswith('render:picture-fragment:v1:')
        assembly = (self.audio_delivery.adoption_recovery if adoption and self.audio_delivery is not None else
            self.picture_fragments if picture_leaf else self.audio_delivery if delivery else
            self.packet_copy_assembly if packet_copy else self.audio_assembly)
        if assembly is None:
            raise PermissionError('本机媒体组装端口未装配')
        scheduler.assert_grant(grant)
        owner = scheduler.owners
        if hasattr(owner, 'registrations'):
            owner = owner.registrations[DEVICE_OWNER_TYPE].owner
        with self.repository._connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            job, task, event, script, plan = owner._facts(conn, grant.workspace_id, grant.owner_id)
            actor = CreationExecutionActor.from_event(job.workspace_id, event)
            request = conn.execute('SELECT resources_json FROM device_work_requests WHERE id=?', (grant.request_id,)).fetchone()
            permit = conn.execute('SELECT granted_at_utc FROM device_permit WHERE id=1 AND request_id=?', (grant.request_id,)).fetchone()
            if request is None or permit is None or permit['granted_at_utc'] is None:
                raise PermissionError('音频组装缺少原设备许可')
            resources = json.loads(request['resources_json'])
            previous = _unsettled_media_unit(self.repository, conn, job)
            if previous is not None:
                previous_generation = previous.payload.get('permit_generation')
                if (not picture_leaf or not isinstance(previous_generation, int)
                        or previous_generation >= grant.generation
                        or (previous.payload.get('request_id'), previous.payload.get('unit_key')) != (grant.request_id, grant.unit_key)):
                    raise RecoveryBlocked('原组装单元消耗未知，须先核对原回执，不能新许可清账')
                receipt_id = assembly.reconcile_interrupted_unit(job, actor, previous, connection=conn)
                if receipt_id is None:
                    raise RecoveryBlocked('原组装单元消耗未知，须先核对原回执，不能新许可清账')
                from app.creation.execution_budget_scope import ExecutionBudgetScopes
                ExecutionBudgetScopes(self.repository).settle(conn, job.workspace_id, job.id,
                    request_id=previous.payload['request_id'], permit_generation=previous_generation,
                    receipt_id=receipt_id)
            if (packet_copy or delivery or picture_leaf or adoption) and owner.check_current(scheduler._get(grant.request_id), conn) != 'ready':
                raise PermissionError('画面归约在启动前已撤权或父事实变化')
            job = self.repository.job_records.claim_job_run(job.workspace_id, job.id, connection=conn)
            family = ('delivery_adoption' if adoption else 'subtitle_sidecar' if sidecar else
                'picture_fragment' if picture_leaf else 'audio_delivery' if delivery else 'picture_packet' if packet_copy else 'audio_assembly')
            started_id = f'event_{job.id}_{family}_started_{grant.generation}'
            receipt_id = (f'event_{job.id}_{family}_usage_{grant.generation}' if packet_copy or delivery or picture_leaf or adoption else
                f'event_{job.id}_audio_assembly_settled_{grant.generation}')
            self.repository.execution_records.append_task_event(TaskEvent(started_id, job.workspace_id, job.task_id, job.id,
                'task_execution_unit_started', {'usage_id': f'{grant.request_id}:{grant.generation}',
                    'request_id': grant.request_id, 'permit_generation': grant.generation,
                    'unit_key': grant.unit_key, 'phase': 'picture_packet_copy' if packet_copy else family}), connection=conn)
            scopes = ExecutionBudgetScopes(self.repository)
            try:
                binding = scopes.binding(conn, job.workspace_id, job.id)
            except KeyError:
                binding = None
            if binding is not None:
                policy = scopes.current(conn, job.workspace_id, binding.payload['scope_id'])
                scopes.reserve(conn, job.workspace_id, job.id, actor, request_id=grant.request_id,
                    permit_generation=grant.generation, started_event_id=started_id, receipt_id=receipt_id,
                    authorization_revision=policy.payload['revision'], maximum={
                        'execution_seconds': resources['timeout_seconds'], 'generated_bytes': (0 if adoption else
                            resources['picture_generated_bytes_limit'] if picture_leaf else sum(resources['write_allocations'].values())
                            if packet_copy or delivery or picture_leaf else resources['max_output_bytes'])})
        started = time.monotonic() - max(0, (datetime.now(timezone.utc) - datetime.fromisoformat(permit['granted_at_utc'])).total_seconds())
        cancellation = threading.Event()
        self.register_cancellation(grant.request_id, cancellation)
        context = CpuRenderGrantContext(scheduler, grant, started + resources['timeout_seconds'],
            resources['max_output_bytes'], resources['threads'], cancellation)
        rendering = False

        def begin_write():
            nonlocal rendering
            rendering = True

        def settle(conn, current):
            picture_preflight_only = False
            if adoption:
                generated = 0  # This unit reads immutable media and writes only original checkpoint metadata.
            else:
                try:
                    measured = self.repository.execution_records.get_task_event(job.workspace_id,
                        (assembly.measured_event_id(grant) if delivery or picture_leaf else
                         f'event_{grant.request_id}_{grant.generation}_picture_output' if packet_copy else
                         f'event_{job.id}_audio_assembly_measured_{grant.generation}'), connection=conn)
                except KeyError:
                    if rendering:
                        reason = ('画面窗口真实输出计量未知' if picture_leaf else '音频组装真实输出计量未知')
                        raise RecoveryBlocked(f'{reason}，保留原预留与started')
                    generated = 0  # The live executor still knows it did not enter the output write path.
                    picture_preflight_only = picture_leaf
                else:
                    matches = ((measured.payload['request_id'], measured.payload['permit_generation']) ==
                        (current.request_id, current.generation)) if packet_copy or delivery or picture_leaf else measured.payload['usage_id'] == f'{current.request_id}:{current.generation}'
                    if not matches:
                        raise RecoveryBlocked('音频组装原输出计量与许可不一致')
                    if (packet_copy or delivery or picture_leaf) and not measured.payload['consumption_known']:
                        raise RecoveryBlocked('画面归约真实新文件字节未知，保留原预留与started')
                    generated = measured.payload['output_bytes'] if packet_copy or delivery or picture_leaf else measured.payload['generated_bytes']
            self.repository.execution_records.append_task_event(TaskEvent(receipt_id, job.workspace_id, job.task_id, job.id,
                'task_execution_unit_settled', {'usage_id': f'{current.request_id}:{current.generation}',
                    'request_id': current.request_id, 'permit_generation': current.generation, 'unit_key': current.unit_key,
                    'elapsed_seconds': max(0, time.monotonic() - started), 'output_bytes': generated,
                'usage_source': ('read_only_delivery_adoption' if adoption else
                    'picture_fragment_preflight_no_output' if picture_preflight_only else
                    'picture_fragment_worker_output_measurement' if picture_leaf else 'subtitle_sidecar_worker_output_measurement' if sidecar else 'audio_delivery_worker_output_measurement' if delivery else
                                     'picture_packet_worker_output_measurement' if packet_copy else
                                     'audio_assembly_worker_output_measurement')}), connection=conn)
            if binding is not None:
                scopes.settle(conn, job.workspace_id, job.id, request_id=current.request_id,
                    permit_generation=current.generation, receipt_id=receipt_id)
        def next_unit(conn, current):
            latest = self.repository.job_records.get_job_run(job.workspace_id, job.id, connection=conn)
            if latest.status == 'succeeded':
                return None
            if picture_leaf or sidecar:
                intent = next_creation_intent(self.repository, scheduler, latest, connection=conn)
                return (intent, owner.verify_submission(intent, actor, connection=conn)) if intent is not None else None
            if packet_copy or delivery:
                pending = (assembly.next_unit(latest, actor=actor, connection=conn, prepare=True) if delivery else
                    assembly.next_unit(latest, connection=conn, prepare=True))
                if pending is None:
                    if packet_copy and self.picture_fragments is not None:
                        intent = next_creation_intent(self.repository, scheduler, latest, connection=conn)
                        return (intent, owner.verify_submission(intent, actor, connection=conn)) if intent is not None else None
                    return None
                intent = SubmissionIntent(latest.workspace_id, DEVICE_OWNER_TYPE, latest.id, latest.input_digest,
                    pending[0], SchedulePolicy())
            else:
                intent = next_creation_intent(self.repository, scheduler, latest, connection=conn)
            return (intent, owner.verify_submission(intent, actor, connection=conn)) if intent is not None else None
        prepared_next = [None]
        try:
            context.check()
            if adoption:
                recovery_plan = assembly.execute(job, actor=actor, context=context, owner=owner)
                record = self.repository.execution_records.get_artifact_record(job.workspace_id,
                    recovery_plan['video']['parent']['binding']['artifact_id'])
            elif packet_copy or delivery or picture_leaf:
                def publication_guard(conn):
                    current = scheduler._get(grant.request_id)
                    if owner.check_current(current, conn) != 'ready':
                        raise PermissionError('画面归约原许可、来源或授权在发布前已变化')
                if picture_leaf:
                    record = assembly.execute(job, actor=actor, context=context,
                        publication_guard=publication_guard, on_write_started=begin_write)
                else:
                    begin_write()
                    record = (assembly.sidecars.execute(job, actor=actor, context=context,
                        publication_guard=publication_guard, picture_fragments=self.picture_fragments) if sidecar else
                        assembly.execute(job, actor=actor, context=context, publication_guard=publication_guard))
            else:
                montage = creation_task_montage_plan_from_payload(self.repository.get_creation_task_montage_plan(job.workspace_id, job.task_id))
                manifest = assembly.render_assembly(job, montage, actor=actor, budget=owner.narration_audio_budget)
                record = assembly.execute_assembly_unit(job.workspace_id, job.task_id, manifest,
                    resources['assembly_unit_id'], actor=actor, budget=owner.narration_audio_budget, context=context,
                    on_render_started=begin_write)
            context.check()
            def commit(conn, current):
                settle(conn, current)
                if adoption:
                    version = assembly.adopt(conn, job, actor=actor, context=context, plan=recovery_plan,
                        picture_fragments=self.picture_fragments)
                    return self._checkpoint(conn, current, status='succeeded', output=f'{version.id}:{record.logical_ref}',
                        final_output_refs=version.snapshot['output_refs'])
                if delivery and resources['kind'] == 'creation_final_mux' and self.picture_fragments is not None:
                    version = assembly.adopt(conn, job, actor=actor, grant=current, record=record,
                        picture_fragments=self.picture_fragments)
                    return self._checkpoint(conn, current, status='succeeded', output=f'{version.id}:{record.logical_ref}',
                        final_output_refs=version.snapshot['output_refs'])
                # The published unit and its settled usage remain complete when
                # preparing its successor fails. Roll back only successor facts.
                conn.execute('SAVEPOINT media_successor')
                try:
                    prepared_next[0] = next_unit(conn, current)
                except ValueError as error:
                    conn.execute('ROLLBACK TO media_successor')
                    return self._checkpoint(conn, current, status='failed', output=record.logical_ref, reason=str(error))
                finally:
                    conn.execute('RELEASE media_successor')
                return self._checkpoint(conn, current, status='queued', output=record.logical_ref)
            scheduler.complete_unit(grant, checkpoint_database_path=self.repository.database_path,
                checkpoint_write=commit, next_unit_write=lambda conn, current: prepared_next[0])
            if (adoption or delivery and resources['kind'] == 'creation_final_mux') and self.picture_fragments is not None:
                self._notify_render_completed(job)
        except Exception as exc:
            # Desktop shutdown signals the same subprocess stop event as a user cancellation.
            quitting = self._application_quit.is_set()

            def stopped(conn, current):
                settle(conn, current)
                return self._checkpoint(conn, current, status='cancelled', reason='user_cancelled')

            if quitting or isinstance(exc, HostResourceRefusal) and exc.recoverable_pressure:
                def cancel_if_requested(conn, current, request):
                    if (request.wait_reason == 'user_cancelled' or
                            self.repository.job_records.get_job_run(job.workspace_id, job.id, connection=conn).status == 'cancelled'):
                        return stopped(conn, current)
                    return None

                def pause(conn, current):
                    settle(conn, current)
                    return self._write_interrupted(conn, current, scheduler=scheduler, stage='render',
                        reason='application_quit' if quitting else 'resource_pressure')
                scheduler.defer_unit(grant, reason='worker_interrupted', owner_database_path=self.repository.database_path,
                    owner_write=pause, cancel_checkpoint=cancel_if_requested,
                    retry_not_before_utc=datetime.now(timezone.utc) + timedelta(seconds=1))
            elif (isinstance(exc, GrantedCommandCancelled)
                    or self.repository.job_records.get_job_run(job.workspace_id, job.id).status == 'cancelled'):
                scheduler.complete_unit(grant, checkpoint_database_path=self.repository.database_path,
                    checkpoint_write=stopped, cancelled=True)
            else:
                def failed(conn, current, error=exc):
                    settle(conn, current)
                    return self._checkpoint(conn, current, status='failed', reason=str(error))
                scheduler.fail_unit(grant, reason='delivery_adoption_failed' if adoption else 'picture_fragment_failed' if picture_leaf else 'audio_delivery_failed' if delivery else 'picture_packet_copy_failed' if packet_copy else 'audio_assembly_failed', failure_write=failed)
        finally:
            with self._cancellation_lock:
                self._cancellations.pop(grant.request_id, None)

    def _execute(self, grant: Grant, scheduler: DeviceScheduler) -> None:
        if grant.unit_key.startswith(('render:audio-assembly:', 'render:packet-copy:v1:',
                                      'render:audio-encode:v1:', 'render:final-mux:v1:', 'render:picture-fragment:v1:',
                                      'render:delivery-adopt:v1:', 'render:subtitle-sidecar:v1:')):
            return self._execute_media_assembly(grant, scheduler)
        if grant.owner_type == DEVICE_OWNER_TYPE and grant.unit_key.startswith(('narration:segment:v1:', 'narration:merge:v1:')):
            return self._execute_narration_unit(grant, scheduler)
        if grant.owner_type == DEVICE_OWNER_TYPE and grant.unit_key.startswith("cover:") and self.cover is not None:
            return self.cover.execute(grant, scheduler, self)
        if grant.owner_type == DEVICE_OWNER_TYPE and grant.unit_key.startswith("task_media:") and self.task_media is not None:
            return self.task_media.execute(grant, scheduler, self)
        from app.granted_subprocess import GrantedCommandCancelled, GrantedCommandTimeout

        if grant.owner_type == DEVICE_OWNER_TYPE and grant.unit_key.startswith("narration_edit:"):
            return self._execute_narration_edit(grant, scheduler)
        if grant.owner_type == DEVICE_OWNER_TYPE and grant.unit_key.startswith("person_edit:"):
            return self._execute_person_edit(grant, scheduler)
        if grant.owner_type == DEVICE_OWNER_TYPE and grant.unit_key.split(":", 1)[0] in DEVICE_STAGES[:-1]:
            return self._execute_upstream(grant, scheduler, grant.unit_key.split(":", 1)[0])
        if grant.owner_type != DEVICE_OWNER_TYPE or not grant.unit_key.startswith("render:"):
            raise PermissionError("制作执行器只接受已确认的 CPU 成片单元")
        try:
            scheduler.assert_grant(grant)
        except PermissionError:
            if self.repository.job_records.get_job_run(grant.workspace_id, grant.owner_id).status != "cancelled":
                if self._defer_permission_loss(grant, scheduler):
                    return
                raise
            scheduler.complete_unit(grant, checkpoint_database_path=self.repository.database_path,
                                    checkpoint_write=lambda conn, current: self._checkpoint(
                                        conn, current, status="cancelled", reason="user_cancelled"),
                                    cancelled=True)
            return
        with self.repository._connect() as conn:
            row = conn.execute(
                "SELECT resources_json FROM device_work_requests WHERE id=? AND workspace_id=? AND owner_id=? "
                "AND input_digest=? AND unit_key=? AND state='granted'",
                (grant.request_id, grant.workspace_id, grant.owner_id, grant.input_digest, grant.unit_key),
            ).fetchone()
            permit = conn.execute("SELECT granted_at_utc FROM device_permit WHERE id=1").fetchone()
        if row is None or permit is None or not permit["granted_at_utc"]:
            raise PermissionError("CPU 成片许可事实不完整")
        with self.repository.execution_inputs.creation_execution_read() as reader:
            from app.creation.render_generation import published_verification_artifact
            verification = (published_verification_artifact(reader, grant.workspace_id, grant.owner_id, grant.request_id)
                if grant.attempt_number > 1 else None)
        resources = json.loads(row["resources_json"])
        if resources.get("kind") not in {"creation_render", "creation_presenter_render"} or resources.get("execution_mode") != "cpu_ffmpeg":
            raise PermissionError("CPU 成片资源事实不匹配")
        elapsed = max(0, (datetime.now(timezone.utc) - datetime.fromisoformat(permit["granted_at_utc"])).total_seconds())
        timeout = min(30., float(resources["timeout_seconds"])) if verification else float(resources["timeout_seconds"])
        deadline = time.monotonic() + timeout - elapsed
        cancellation = threading.Event()
        self.register_cancellation(grant.request_id, cancellation)
        try:
            job = self.repository.job_records.get_job_run(grant.workspace_id, grant.owner_id)
            if job.status == "running":
                # Host recovery has already proved the prior child tree released.
                with self.repository._connect() as conn:
                    conn.execute("UPDATE job_runs SET status='interrupted' WHERE workspace_id=? AND id=? "
                                 "AND kind=? AND status='running'",
                                 (grant.workspace_id, grant.owner_id, KIND))
            try:
                job = self.repository.job_records.claim_job_run(grant.workspace_id, grant.owner_id)
            except ValueError:
                if self.repository.job_records.get_job_run(grant.workspace_id, grant.owner_id).status != "cancelled":
                    raise
                # No child has been launched by this executor yet. The scheduler
                # still verifies that every previously registered child exited.
                scheduler.complete_unit(grant, checkpoint_database_path=self.repository.database_path,
                                        checkpoint_write=lambda conn, current: self._checkpoint(
                                            conn, current, status="cancelled", reason="user_cancelled"),
                                        cancelled=True)
                return
            context = CpuRenderGrantContext(
                scheduler, grant, deadline, int(resources["max_output_bytes"]),
                int(resources["threads"]), cancellation,
                started_monotonic=deadline - timeout,
                picture_timeout_seconds=resources.get("picture_timeout_seconds"),
            )
            try:
                if deadline <= time.monotonic():
                    raise GrantedCommandTimeout("CPU 成片阶段已超出总时限")
                if not verification:
                    admit_resource("creation_render", {
                        "source_duration_s": float(resources["duration_seconds"]),
                        "input_count": int(resources["clip_count"]),
                        "cpu_threads": int(resources["threads"]),
                        "wall_clock_s": deadline - time.monotonic(),
                    }, capacity=sample_host_capacity())
                task = self.repository.task_records.get_creation_task(job.workspace_id, job.task_id)
                version = (self.repository.timeline_records.get_timeline_version(job.workspace_id, task.current_timeline_version_id)
                           if task.current_timeline_version_id else None)
                # A prior attempt may have published this request's output before
                # pressure interrupted validation. Revalidate it under the new
                # grant; unrelated/older output never skips the requested render.
                own_output = (version is not None
                              and version.snapshot.get("creation_render_request_id") == grant.request_id)
                if grant.attempt_number > 1:
                    with self.repository.execution_inputs.creation_execution_read() as reader:
                        expected = reader.execute("SELECT json_extract(payload_json,'$.timeline_version_id') FROM task_events "
                            "WHERE workspace_id=? AND job_id=? AND event_type='published_render_verification_requested' "
                            "AND json_extract(payload_json,'$.request_id')=? ORDER BY rowid DESC LIMIT 1",
                            (job.workspace_id, job.id, grant.request_id)).fetchone()
                    if expected is not None and (not own_output or version.id != expected[0]):
                        raise ValueError("原请求仅可复验已发布的成片，当前时间线已变化")
                if own_output:
                    if not self.render_is_valid(job.workspace_id, job.task_id, context):
                        raise ValueError("本次已提交成片未通过当前许可内校验，未重复渲染")
                else:
                    self.render_action(job.workspace_id, job.task_id, context)
                    if not cancellation.is_set() and self.repository.job_records.get_job_run(job.workspace_id, job.id).status != "cancelled":
                        if not self.render_is_valid(job.workspace_id, job.task_id, context):
                            raise ValueError("成片产物未通过当前许可内的完整性与媒体校验")
            except GrantedCommandCancelled:
                if self._pause_for_quit(grant, scheduler):
                    return
                cancellation.set()
            except HostResourceRefusal as exc:
                if self._pause_for_quit(grant, scheduler):
                    return
                self.last_resource_refusal = exc
                if not exc.recoverable_pressure:
                    raise
                diagnostics = getattr(exc, "command_diagnostics", None)
                natural_exit = diagnostics.get("before_termination_returncode") if diagnostics else None
                if natural_exit is not None and natural_exit != 0:
                    raise  # A worker error is not a recoverable-pressure retry.
                if cancellation.is_set() or self.repository.job_records.get_job_run(job.workspace_id, job.id).status == "cancelled":
                    cancellation.set()
                else:
                    # This existing gate proves process/resource release before
                    # freeing the permit. Keep the published version untouched.
                    scheduler.defer_unit(grant, reason="resource_pressure",
                        retry_not_before_utc=datetime.now(timezone.utc) + timedelta(seconds=30),
                        owner_database_path=self.repository.database_path,
                        owner_write=lambda conn, current, error=exc: self._write_interrupted(conn, current,
                            scheduler=scheduler, stage="render", reason="resource_pressure", decision=error.decision))
                    return
            except RecoveryBlocked:
                raise
            except Exception as exc:
                if self._pause_for_quit(grant, scheduler):
                    return
                if cancellation.is_set() or self.repository.job_records.get_job_run(job.workspace_id, job.id).status == "cancelled":
                    cancellation.set()
                else:
                    if isinstance(exc, PermissionError) and self._defer_permission_loss(grant, scheduler):
                        return
                    detail = getattr(exc, "detail", None)
                    reason = (str(detail.get("reason") or detail.get("error") or exc)
                              if isinstance(detail, dict)
                              else str(detail or exc).strip() or type(exc).__name__)
                    try:
                        scheduler.fail_unit(grant, reason="creation_render_failed",
                                            failure_write=lambda conn, current: self._checkpoint(
                                                conn, current, status="failed", reason=reason))
                    except ValueError:
                        if self.repository.job_records.get_job_run(job.workspace_id, job.id).status != "cancelled":
                            raise
                        scheduler.complete_unit(grant, checkpoint_database_path=self.repository.database_path,
                                                checkpoint_write=lambda conn, current: self._checkpoint(
                                                    conn, current, status="cancelled", reason="user_cancelled"),
                                                cancelled=True)
                    return
            if cancellation.is_set() or self.repository.job_records.get_job_run(job.workspace_id, job.id).status == "cancelled":
                scheduler.complete_unit(grant, checkpoint_database_path=self.repository.database_path,
                                        checkpoint_write=lambda conn, current: self._checkpoint(
                                            conn, current, status="cancelled", reason="user_cancelled"),
                                        cancelled=True)
                return
            task = self.repository.task_records.get_creation_task(job.workspace_id, job.task_id)
            plan = self.repository.get_creation_task_montage_plan(job.workspace_id, job.task_id)
            if not task.current_timeline_version_id or not plan.get("output_path"):
                raise ValueError("成片未建立可追溯的当前版本")
            output = f"{task.current_timeline_version_id}:{plan['output_path']}"
            try:
                scheduler.complete_unit(grant, checkpoint_database_path=self.repository.database_path,
                                        checkpoint_write=lambda conn, current: self._checkpoint(
                                            conn, current, status="succeeded", output=output))
            except PermissionError:
                if self.repository.job_records.get_job_run(job.workspace_id, job.id).status != "cancelled":
                    if self._defer_permission_loss(grant, scheduler):
                        return
                    raise
                scheduler.complete_unit(grant, checkpoint_database_path=self.repository.database_path,
                                        checkpoint_write=lambda conn, current: self._checkpoint(
                                            conn, current, status="cancelled", reason="user_cancelled"),
                                        cancelled=True)
                return
            self._notify_render_completed(job)
        finally:
            with self._cancellation_lock:
                self._cancellations.pop(grant.request_id, None)


class ExecutionStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    script_id: str | None = Field(min_length=1)
    input_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    requirements_confirmed: bool


def revision_digest(script: CreationTaskScript | None, plan: CreationPlan) -> str:
    """Bind a start intent to the text and making requirements it approved."""
    from app.creation.plan_contracts import creation_plan_payload
    value = {
        "script": asdict(script) if script is not None else None,
        "plan": creation_plan_payload(plan),
    }
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()


class CreationExecution:
    def __init__(
        self,
        repository,
        *,
        run_montage_plan: Callable[[str, str], object],
        run_render: Callable[[str, str], object],
        render_is_valid: Callable[[str, str], bool],
        budget_policy_for=None,
    ) -> None:
        self.repository = repository
        self.budget_policy_for = budget_policy_for
        self.runtime = TaskRuntime(repository.job_records)
        self.actions = {
            "montage_plan": run_montage_plan,
            "render": run_render,
        }
        self.render_is_valid = render_is_valid

    def validate_input_snapshot(self, workspace_id, task_id, script_id, digest, *, connection=None):
        from app.creation.execution_input import validate_execution_relationships
        snapshot = self.repository.execution_inputs.read_creation_execution_snapshot(workspace_id, task_id, connection=connection)
        if snapshot.task.confirmed_script_id != script_id:
            raise ValueError("请先确认当前文案；方案确认不能代替文案确认")
        validate_execution_relationships(snapshot.task, snapshot.script_header, snapshot.plan)
        if snapshot.input_digest != digest:
            raise ValueError("文案或制作要求已变化，请重新检查并确认")
        return snapshot

    def validate_input(
        self, workspace_id: str, task: CreationTask, script_id: str | None, digest: str
    ) -> tuple[CreationTaskScript | None, CreationPlan]:
        if script_id is None:
            snapshot = self.validate_input_snapshot(workspace_id, task.id, script_id, digest)
            return None, snapshot.plan
        if task.confirmed_script_id != script_id:
            raise ValueError("请先确认当前文案；方案确认不能代替文案确认")
        script = self.repository.script_records.get_creation_task_script(workspace_id, script_id)
        if script.task_id != task.id or script.selection_status != "confirmed":
            raise ValueError("当前文案不是已确认的任务文案")
        plan = self.repository.plan_records.get_creation_plan(workspace_id, task.plan_id)
        from app.creation.execution_input import validate_execution_relationships
        validate_execution_relationships(task, script, plan)
        if revision_digest(script, plan) != digest:
            raise ValueError("文案或制作要求已变化，请重新检查并确认")
        return script, plan

    def start(self, workspace_id: str, task_id: str, script_id: str | None, digest: str,
              *, member_id: str | None = None, actor: CreationExecutionActor | None = None, write_guard=None, execution_source=None,
              bind_submission=None) -> JobRun:
        if actor is not None:
            if actor.workspace_id != workspace_id or (member_id is not None and actor.member_id != member_id):
                raise PermissionError("制作身份与工作区不匹配")
            member_id = actor.member_id
        snapshot = self.validate_input_snapshot(workspace_id, task_id, script_id, digest)
        task, plan = snapshot.task, snapshot.plan
        narration = (self.repository.narration_artifacts.get_narration_artifact(workspace_id, task.narration_cache_key)
                     if task.narration_cache_key else None)
        if (plan.source_media is None and plan.selected_voice is None
                and (plan.presenter_share_target != 0 or narration is None
                     or narration.source_kind != "recorded")):
            raise ValueError("请先为本次制作选择已授权声音")
        key = f"creation-execution:{task_id}:{digest}"
        from app.creation.narration_pcm import prepare_narration_source
        existing = any(job.idempotency_key == key for job in self.jobs(workspace_id, task_id))
        source_context = (prepare_narration_source(self.repository, task, plan, actor)
            if plan.source_media is None and actor is not None and task.stage == 'narration' and plan.selected_voice is not None and narration is None and not existing
            else nullcontext(None))
        original = next((job for job in self.jobs(workspace_id, task_id) if job.idempotency_key == key), None)
        policy = (self.repository.execution_records.get_task_event(workspace_id, f'event_{original.id}_start').payload.get('execution_budget_policy')
            if original is not None else self.budget_policy_for(workspace_id, task_id, actor, digest, operation='creation')
            if self.budget_policy_for is not None else None)
        def verify_start(conn):
            if write_guard is not None:
                write_guard(conn)
            self.validate_input_snapshot(workspace_id, task_id, script_id, digest, connection=conn)
        with source_context as source_preparation:
            run = self.repository.creation_execution_jobs.create_creation_execution_job(
                JobRun(
                    id=f"job_{uuid4().hex}",
                    workspace_id=workspace_id,
                    task_id=task_id,
                    kind=KIND,
                    idempotency_key=key,
                    input_digest=digest,
                )
                , start_payload={"script_id":script_id,"plan_id":task.plan_id,"input_digest":digest,
                    **({'execution_budget_policy': policy} if policy is not None else {}),
                    **(actor.identity_payload() if actor is not None else {"member_id":member_id} if member_id is not None else {})},
                write_guard=verify_start,execution_source=execution_source,source_preparation=source_preparation, budget_scope_actor=actor,
                bind_submission=bind_submission)
        if member_id is not None:
            start_event = self.repository.execution_records.get_task_event(workspace_id, f"event_{run.id}_start")
            if start_event.payload.get("member_id") != member_id:
                raise PermissionError("已有制作任务的创建者身份与当前成员不同")
            if actor is not None and CreationExecutionActor.from_event(workspace_id, start_event.payload) != actor:
                raise PermissionError("已有制作任务的原设备账号身份不同")
        return run

    def _has_start_event(self, workspace_id: str, job_id: str) -> bool:
        try:
            self.repository.execution_records.get_task_event(workspace_id, f"event_{job_id}_start")
        except KeyError:
            return False
        return True

    def regenerate_storyboard(self, workspace_id, task_id, inputs, actor, *, stage_facts):
        from app.creation.storyboard_regeneration import StoryboardRegeneration
        task = self.repository.task_records.get_creation_task(workspace_id, task_id)
        return StoryboardRegeneration(self.repository).enqueue(task, inputs, actor,
            validate_input=self.validate_input_snapshot, stage_facts=stage_facts)

    def rerender_current(self, job, actor, scheduler, *, write_guard=None) -> bool:
        from app.creation.render_reopen import rerender_current
        return rerender_current(self, job, actor, scheduler, write_guard=write_guard)

    def retry(self, workspace_id: str, task_id: str, *, member_id: str | None = None, write_guard=None, execution_source=None,
              admission_recheck=None, bind_submission=None, expected_job_id=None) -> JobRun:
        latest = self.latest(workspace_id, task_id)
        if latest is None:
            raise ValueError("请先明确开始制作")
        if expected_job_id is not None and latest.id != expected_job_id:
            raise ValueError("原制作作业已变化，请重新读取")

        def verify_expected_job(conn):
            if expected_job_id is not None and self.latest(workspace_id, task_id, connection=conn) != latest:
                raise ValueError("原制作作业已变化，请重新读取")

        event = self.repository.execution_records.get_task_event(workspace_id, f"event_{latest.id}_start")
        if member_id is not None and event.payload.get("member_id") != member_id:
            raise PermissionError("当前成员不能继续其他成员创建的制作任务")
        if (latest.status in {"queued", "running", "interrupted"}
                or (latest.status == "succeeded" and self.render_is_valid(workspace_id, task_id))):
            if bind_submission is not None:
                with self.repository._connect() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    verify_expected_job(conn)
                    current = self.repository.job_records.get_job_run(workspace_id, latest.id, connection=conn)
                    if current != latest:
                        raise ValueError("原制作作业已变化，请重新读取")
                    bind_submission(current, conn)
            return latest
        if self.repository.narration_units.creation_narration_usage(workspace_id, latest.id)['budget'] is not None:
            raise ValueError('原配音已有累计消耗，须继续原作业单元，不能创建新作业重置额度')
        script_id = event.payload["script_id"]
        snapshot = self.validate_input_snapshot(workspace_id, task_id, script_id, latest.input_digest)
        task, plan = snapshot.task, snapshot.plan
        if task.stage == 'narration' and task.narration_cache_key is None and plan.selected_voice is not None:
            self.repository.creation_execution_jobs.creation_narration_source_binding(workspace_id, latest.id)
        rejection=creation_input_rejection(self.repository.execution_records.list_task_events(workspace_id,task_id),latest.id)
        if rejection is not None and (admission_recheck is None or not admission_recheck(rejection)):
            raise CreationInputRejected(rejection)
        same_input = [
            job for job in self.jobs(workspace_id, task_id)
            if job.input_digest == latest.input_digest
        ]
        retry_number = len(same_input)
        resumed_payload=dict(self.repository.creation_execution_jobs.creation_execution_input(workspace_id, latest.id))
        scoped_render = resumed_payload.get('render_generation_id') is not None
        if scoped_render:
            # A settled attempt may get a new Job under the existing retry
            # policy; its predecessor's output scope is never transferred.
            for field in ('operation', 'render_generation_id', 'render_input_timeline_version_id',
                    'render_request_id', 'render_unit_key'):
                resumed_payload.pop(field, None)
        if resumed_payload.get("operation")=="regenerate_storyboard":
            resumed_payload={key:resumed_payload[key] for key in ("script_id","plan_id","input_digest","member_id","identity_kind","device_id","user_id") if key in resumed_payload}
        def verify_retry(conn):
            verify_expected_job(conn)
            if write_guard is not None:
                write_guard(conn)
            self.validate_input_snapshot(workspace_id, task_id, script_id, latest.input_digest, connection=conn)
            if scoped_render:
                original = self.repository.job_records.get_job_run(workspace_id, latest.id, connection=conn)
                unknown = conn.execute("SELECT 1 FROM task_events s WHERE s.workspace_id=? AND s.job_id=? "
                    "AND s.event_type='task_execution_unit_started' AND NOT EXISTS (SELECT 1 FROM task_events e "
                    "WHERE e.workspace_id=s.workspace_id AND e.job_id=s.job_id AND e.event_type='task_execution_unit_settled' "
                    "AND json_extract(e.payload_json,'$.usage_id')=json_extract(s.payload_json,'$.usage_id')) LIMIT 1",
                    (workspace_id, latest.id)).fetchone()
                pending = conn.execute("SELECT 1 FROM device_work_requests WHERE workspace_id=? "
                    "AND owner_type='creation_job' AND owner_id=? AND state IN ('waiting','blocked','granted','yield_requested')",
                    (workspace_id, latest.id)).fetchone()
                if original != latest or latest.status not in {'failed', 'cancelled'} or unknown is not None or pending is not None:
                    raise RecoveryBlocked('原重新输出的消耗或请求仍未结清，仅可查询原请求')
        run = self.repository.creation_execution_jobs.create_creation_execution_job(
            JobRun(
                id=f"job_{uuid4().hex}",
                workspace_id=workspace_id,
                task_id=task_id,
                kind=KIND,
                idempotency_key=f"creation-execution:{task_id}:{latest.input_digest}:retry:{retry_number}",
                input_digest=latest.input_digest,
            )
, start_payload=resumed_payload,event_type="creation_execution_resumed",
            write_guard=verify_retry,execution_source=execution_source,
            budget_scope_actor=CreationExecutionActor.from_event(workspace_id, resumed_payload),
            bind_submission=bind_submission)
        if member_id is not None:
            resume_event = self.repository.execution_records.get_task_event(workspace_id, f"event_{run.id}_start")
            if resume_event.payload.get("member_id") != member_id:
                raise PermissionError("已有继续任务的创建者身份与当前成员不同")
        return run

    def jobs(self, workspace_id: str, task_id: str, *, connection=None) -> list[JobRun]:
        return [job for job in self.repository.job_records.list_job_runs(workspace_id, task_id, connection=connection)
                if job.kind == KIND]

    def latest(self, workspace_id: str, task_id: str, *, connection=None) -> JobRun | None:
        jobs = self.jobs(workspace_id, task_id, connection=connection)
        return jobs[-1] if jobs else None

    def execute(self, workspace_id: str, job_id: str) -> JobRun:
        job = self.repository.job_records.get_job_run(workspace_id, job_id)
        if job.kind != KIND:
            raise ValueError("不是连续制作作业")
        event = self.repository.execution_records.get_task_event(workspace_id, f"event_{job.id}_start")
        if event.payload.get('script_id') is None:
            raise PermissionError('原声来源制作必须由现有设备队列取得许可后执行')
        if event.payload.get("operation") == "regenerate_storyboard":
            raise PermissionError("故事板重算必须由现有设备队列取得许可后执行")
        token = set_workspace_context(workspace_id)
        try:
            return self.runtime.resume(workspace_id, job_id, self._work)
        finally:
            reset_workspace_context(token)

    def cancel(self, workspace_id: str, task_id: str, *, member_id: str | None = None, write_guard=None) -> JobRun:
        job = self.latest(workspace_id, task_id)
        if job is None:
            raise ValueError("尚未开始制作")
        if member_id is not None:
            event = self.repository.execution_records.get_task_event(workspace_id, f"event_{job.id}_start")
            if event.payload.get("member_id") != member_id:
                raise PermissionError("当前成员不能停止其他成员创建的制作任务")
        if write_guard is not None:
            if job.status in {"succeeded","failed","cancelled"}:
                return job
            return self.repository.job_records.finish_job_run(workspace_id,job.id,status="cancelled",failure_reason="user_cancelled",
                impact="当前阶段在下一个安全边界停止；此前有效产物保留。",repair_action="需要时点击继续制作。",write_guard=write_guard)
        return self.runtime.cancel(
            workspace_id, job.id,
            impact="当前阶段在下一个安全边界停止；此前有效产物保留。",
            repair_action="需要时点击继续制作。",
        )

    def _work(self, context: JobContext) -> JobResult:
        job = self.repository.job_records.get_job_run(context.workspace_id, context.job_id)
        event = self.repository.execution_records.get_task_event(context.workspace_id, f"event_{job.id}_start")
        script_id = str(event.payload["script_id"])
        workspace_id, task_id = context.workspace_id, job.task_id
        for stage in STAGES:
            context.raise_if_cancelled()
            task = self.repository.task_records.get_creation_task(workspace_id, task_id)
            try:
                self.validate_input(workspace_id, task, script_id, job.input_digest)
            except (KeyError, ValueError) as exc:
                raise JobFailure(str(exc), "制作输入已变化，未继续执行下游阶段。", "重新确认文案与制作要求后开始。") from exc
            if self._stage_has_matching_output(job, task, stage):
                self._stage_event(context, stage, "reused", output=self._output_identity(workspace_id, task, stage))
            else:
                if stage == 'narration':
                    raise JobFailure('配音必须通过原作业的逐段设备队列执行',
                        '旧整阶段回调已退役，未调用声音模型。', '使用开始或继续制作入口。')
                self._stage_event(context, stage, "running")
                try:
                    self.actions[stage](workspace_id, task_id)
                except Exception as exc:
                    detail = getattr(exc, "detail", None)
                    if isinstance(detail, dict):
                        reason = str(detail.get("reason") or detail.get("error") or exc)
                        impact = str(detail.get("impact") or "当前阶段未完成，上游有效产物保留。")
                        repair = str(detail.get("repair_action") or "修复当前阶段后点击继续制作。")
                    else:
                        reason = str(detail or exc) or type(exc).__name__
                        impact = "当前阶段未完成，上游有效产物保留。"
                        repair = "修复当前阶段后点击继续制作。"
                    self._stage_event(context, stage, "failed", reason=reason)
                    raise JobFailure(reason, impact, repair) from exc
                completed_task = self.repository.task_records.get_creation_task(workspace_id, task_id)
                self._stage_event(
                    context, stage, "completed",
                    output=self._output_identity(workspace_id, completed_task, stage),
                )
        self.repository.get_creation_task_montage_plan(workspace_id, task_id)
        if not self.render_is_valid(workspace_id, task_id):
            raise JobFailure("成片产物不可用", "渲染完成状态不能作为可播放成片。", "检查渲染产物后继续制作。")
        self._stage_event(context, "cover", "pending", reason="尚未生成封面，请单独制作或选择封面。")
        return JobResult()

    def _valid_stage(self, workspace_id: str, task: CreationTask, stage: str) -> bool:
        if stage == "narration":
            if not task.narration_cache_key:
                return False
            artifact = self.repository.narration_artifacts.get_narration_artifact(workspace_id, task.narration_cache_key)
            return (
                artifact is not None and artifact.task_id == task.id
                and artifact.script_id == task.confirmed_script_id
                and Path(artifact.audio_path).is_file()
            )
        if stage == "montage_plan":
            if not task.montage_plan_id:
                return False
            try:
                plan = self.repository.get_creation_task_montage_plan(workspace_id, task.id)
            except KeyError:
                return False
            return plan.get("script_id") == task.confirmed_script_id and plan.get("status") in {"ready", "rendering", "rendered", "failed"}
        if not task.montage_plan_id:
            return False
        plan = self.repository.get_creation_task_montage_plan(workspace_id, task.id)
        return plan.get("script_id") == task.confirmed_script_id and self.render_is_valid(workspace_id, task.id)

    def _stage_has_matching_output(self, job: JobRun, task: CreationTask, stage: str) -> bool:
        if not self._valid_stage(job.workspace_id, task, stage):
            return False
        current_output = self._output_identity(job.workspace_id, task, stage)
        if not current_output:
            return False
        matching_ids = {
            prior.id for prior in self.jobs(job.workspace_id, job.task_id)
            if prior.input_digest == job.input_digest
        }
        return any(
            event.job_id in matching_ids
            and event.event_type == "creation_execution_stage"
            and event.payload.get("stage") == stage
            and event.payload.get("status") in {"completed", "reused"}
            and event.payload.get("output") == current_output
            for event in self.repository.execution_records.list_task_events(job.workspace_id, job.task_id)
        )

    def _output_identity(self, workspace_id: str, task: CreationTask, stage: str) -> str | None:
        if stage == "narration":
            return task.narration_cache_key
        if stage == "montage_plan":
            return task.montage_plan_id
        if not task.current_timeline_version_id:
            return None
        plan = self.repository.get_creation_task_montage_plan(workspace_id, task.id)
        output = plan.get("output_path")
        return f"{task.current_timeline_version_id}:{output}" if isinstance(output, str) else None

    def _stage_event(
        self, context: JobContext, stage: str, status: str,
        *, reason: str | None = None, output: str | None = None,
    ) -> None:
        self.repository.execution_records.append_task_event(
            TaskEvent(
                id=f"event_{uuid4().hex}", workspace_id=context.workspace_id,
                task_id=self.repository.job_records.get_job_run(context.workspace_id, context.job_id).task_id,
                job_id=context.job_id, event_type="creation_execution_stage",
                payload={"stage": stage, "status": status,
                         **({"reason": reason} if reason else {}),
                         **({"output": output} if output else {})},
            )
        )
