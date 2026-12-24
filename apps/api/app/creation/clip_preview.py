"""Prepare and seal picture-only edits without executing media or changing drafts."""
from contextlib import closing, nullcontext
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from uuid import uuid4

from app.creation.editing.clips import ClipPreviewCommand as ClipPreviewCommand, ClipPreviewConflict, prepare_clip_edit, needs_full_visual_preview
from app.canvas import preview_size
from app.clip_preview_resource_contract import clip_preview_scope_digest
from app.models import utc_now
from app.montage import creation_task_montage_plan_from_payload
from app.source_policy import knowledge_item_readable as content_readable
from app.production import material_allows_footage, material_segment_eligible, effective_segment_usage_role
from app.creation.contracts import (EditIntent, EditProposal, EditCommand)
from app.visual_effects import VisualEffects


CANDIDATE_CLIP_PREVIEW = "candidate_clip_preview"


@dataclass(frozen=True)
class CandidateClipPreviewTarget:
    candidate_id: str
    version_id: str
    sequence: int
    clip_id: str | None


@dataclass(frozen=True)
class CandidateClipPreviewCommand(CandidateClipPreviewTarget):
    request_id: str
    with_audio: bool = False
    whole_candidate: bool = False


class ClipPreviewUnavailable(ValueError):
    """A required measured execution profile is absent."""

    def for_preparation(self, shape):
        self.detail = {"code": "clip_preview_preparation_required", "message": str(self),
            "submission_effect": "not_submitted", "prepare_endpoint": "/api/device/resource-preparations",
            "kind": "clip_preview", "shape": shape}
        return self




class ClipPreviewUseCase:
    def __init__(self, repository, *, resolve_presenter_source, budget, candidate_picture_renderer=None,
                 candidate_picture_budgets=None):
        self.repository = repository
        self.resolve_presenter_source = resolve_presenter_source
        self.budget = budget
        self.candidate_picture_renderer = candidate_picture_renderer
        self.candidate_picture_budgets = candidate_picture_budgets

    def prepare(self, actor, command):
        task = self.repository.task_records.get_creation_task(actor.workspace_id, command.task_id)
        if task.owner_user_id and task.owner_user_id != (actor.user_id or actor.member_id):
            raise PermissionError("当前成员不能修改此任务")
        if task.current_timeline_version_id != command.base_version_id:
            raise ClipPreviewConflict("时间线已经变化，请刷新后重新预览")
        version = self.repository.timeline_records.get_timeline_version(actor.workspace_id, command.base_version_id)
        if version.task_id != task.id:
            raise ClipPreviewConflict("基础时间线不属于当前任务")
        if command.source is not None and (command.source["workspace_id"], command.source["task_id"],
                command.source["member_id"], command.source["expected_timeline_version_id"],
                command.source["expected_timeline_sequence"]) != (actor.workspace_id, task.id,
                actor.user_id or actor.member_id, version.id, version.sequence):
            raise ClipPreviewConflict("封存的类型化编辑输入或成员已失效")
        if command.source is not None and command.source.get("actor_identity") != actor.identity_payload():
            raise PermissionError("封存的编辑操作者身份已失效")
        plan = creation_task_montage_plan_from_payload(
            self.repository.get_creation_task_montage_plan(actor.workspace_id, task.id))
        before, after = prepare_clip_edit(plan, command)
        for clip, candidate in zip(before, after, strict=True):
            _source, asset = self.authorized_source(actor, task, clip)
            if command.operation_type != "ChangeClipSpeed":
                continue
            changes_speed = abs(command.values["playback_rate"] - 1) > .001
            if task.scenario == "source_video_edit" and clip.segment_id is not None:
                selection = self.repository.clip_sources.resolve(actor.workspace_id, task.id, clip, {},
                    user_id=actor.user_id or actor.member_id, local_diagnostic=False)
                if selection.is_speech and changes_speed:
                    raise ClipPreviewConflict("保留原声的镜头不能只改变画面速度；请先调整音轨。")
                if not selection.start_seconds <= candidate.source_start_seconds < candidate.source_end_seconds <= selection.end_seconds:
                    raise ClipPreviewConflict("变速后的源片段超出该镜头采用的证据区间")
            elif asset is not None:
                segment = next((item for item in asset.segments if item.id == clip.segment_id), None)
                if segment is None or not material_segment_eligible(asset, segment, actor.workspace_id):
                    raise ClipPreviewConflict("素材片段当前不可用，请检查来源、范围和使用限制")
                if changes_speed and effective_segment_usage_role(asset, segment) == "a_roll":
                    raise ClipPreviewConflict("人物口型镜头不能只改变画面速度；请调整配音后重新对口型。")
                if candidate.source_start_seconds < segment.start_seconds - 1e-6 or candidate.source_end_seconds > segment.end_seconds + 1e-6:
                    raise ValueError("变速后的源片段超出当前可用素材区间")
            if clip.person_render_id and changes_speed:
                raise ClipPreviewConflict("人物口型镜头不能只改变画面速度；请调整配音后重新对口型。")
        return task, version, plan, before, after

    def _picture_snapshot(self, task, version_id):
        if task.current_timeline_version_id != version_id:
            raise ClipPreviewConflict("作品已更新，请刷新后再预览")
        version = self.repository.timeline_records.get_timeline_version(task.workspace_id, version_id)
        if version.task_id != task.id:
            raise ClipPreviewConflict("请刷新作品后再预览")
        return version.snapshot["montage"]

    def picture_image(self, task, version_id, overlay_id, store):
        from app.graphic_sources import resolve_graphic_source

        snapshot = self._picture_snapshot(task, version_id)
        overlay = next((item for item in snapshot.get('graphic_overlays', [])
                        if item['id'] == overlay_id and item.get('kind') == 'image'), None)
        if overlay is None:
            raise KeyError(overlay_id)
        path = resolve_graphic_source(self.repository, store, task.workspace_id, task.id, overlay['source_ref'])
        if self.repository.task_records.get_creation_task(task.workspace_id, task.id).current_timeline_version_id != version_id:
            raise ClipPreviewConflict("作品已更新，请刷新后再预览")
        return path

    def picture_source(self, task, member_id, version_id, clip_id):
        from app.media.video_track_picture import picture_composition_plan

        repo = self.repository
        snapshot = self._picture_snapshot(task, version_id)
        plan = creation_task_montage_plan_from_payload(snapshot)
        if not any(clip_id in span["clip_ids"] for span in picture_composition_plan(plan)):
            raise KeyError(clip_id)
        clip = next(item for item in plan.clips if item.id == clip_id)
        selection = repo.clip_sources.resolve(task.workspace_id, task.id, clip, {},
            user_id=member_id, local_diagnostic=False)
        if not (selection.start_seconds - 1e-6 <= clip.source_start_seconds < clip.source_end_seconds
                <= selection.end_seconds + 1e-6):
            raise ClipPreviewConflict("镜头已超出可用片段，请检查素材范围")
        if clip.person_render_id:
            path = self.resolve_presenter_source(task, clip)
        else:
            facts = repo.clip_sources.facts(task.workspace_id, task.id, clip_ids=[clip_id], replacement=None,
                user_id=member_id, local_diagnostic=False, montage=snapshot)
            if facts[0]["reference"] != clip.source_path:
                raise PermissionError("镜头素材已变化")
            path = repo.resolve_clip_media_reference(task.workspace_id, clip.asset_id, clip.source_path)
        if repo.task_records.get_creation_task(task.workspace_id, task.id).current_timeline_version_id != version_id:
            raise ClipPreviewConflict("作品已更新，请刷新后再预览")
        return path

    def authorized_source(self, actor, task, clip):
        if clip.person_render_id:
            return self.resolve_presenter_source(task, clip), None
        asset = self.repository.get_asset(actor.workspace_id, clip.asset_id)
        if not material_allows_footage(asset) or not content_readable(user_id=actor.user_id or actor.member_id,
                local_diagnostic=False, visibility=asset.visibility, owner_user_id=asset.owner_user_id):
            raise PermissionError("当前成员或素材使用状态不允许预览此镜头")
        return self.repository.resolve_clip_media_reference(actor.workspace_id, clip.asset_id, clip.source_path), asset

    def legacy_result_current(self, job, event, actor):
        """Read-only retirement boundary. An old declaration never authorizes new execution."""
        if job.status != "succeeded":
            return False
        task = self.repository.task_records.get_creation_task(job.workspace_id, job.task_id)
        facts = event["input_facts"]
        if task.current_timeline_version_id != facts["base_version_id"]:
            return False
        plan = creation_task_montage_plan_from_payload(
            self.repository.get_creation_task_montage_plan(job.workspace_id, job.task_id))
        clip = next((item for item in plan.clips if item.id == facts["clip"]["id"]), None)
        if clip is None or asdict(clip) != {"compositing":"replace", "layout":None, **facts["clip"]} or plan.aspect_ratio != facts["aspect_ratio"]:
            return False
        source, _asset = self.authorized_source(actor, task, clip)
        if source is None:
            return False
        stat = Path(source).stat()
        return [clip.source_path, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns] == facts["source"]

    def seal(self, actor, command):
        facts, resources = self.prepare_edit_pair(actor, command)
        try:
            return self._with_pair_budget(facts, resources)
        except ClipPreviewUnavailable as exc:
            raise exc.for_preparation({"task_id": command.task_id, "base_version_id": command.base_version_id,
                "operation_type": command.operation_type, "clip_ids": command.clip_ids, "values": command.values})

    def prepare_edit_pair(self, actor, command):
        task, version, plan, before, after = self.prepare(actor, command)
        if command.operation_type == "AdjustVisualEffects" and needs_full_visual_preview(before[0], after[0]):
            raise ValueError("结尾淡出需要完整镜头预览，不能封存为开头静音窗口")
        facts, resources = self._pair_inputs(actor, task, version, plan, before, after)
        if command.operation_type == "AdjustVisualEffects":
            clip = before[0]
            facts["visual_preview"] = {"representative_clip_id":clip.id,
                "selected_clip_ids":[item.id for item in before], "start_seconds":clip.timeline_start_seconds,
                "end_seconds":clip.timeline_end_seconds, "scope":"independent_clip", "adjacent_transitions_included":False}
        return facts, resources

    def require_candidate_head(self, actor, task_id, command, *, connection):
        task = self.repository.task_records.get_creation_task(actor.workspace_id, task_id, connection=connection)
        if task.owner_user_id != (actor.user_id or actor.member_id):
            raise PermissionError("只有作品所有者可预览剪辑候选")
        timelines = self.repository.timeline_records
        candidate = timelines.get_candidate(actor.workspace_id, task_id, command.candidate_id, connection=connection)
        if candidate.head_version_id != command.version_id:
            raise ClipPreviewConflict("候选时间线已变化，请重新读取候选")
        version = timelines.get_candidate_version(candidate, command.version_id, connection=connection)
        if version.sequence != command.sequence:
            raise ClipPreviewConflict("预览未绑定当前候选版本序号")
        return task, candidate, version

    def seal_candidate(self, actor, task_id, command, *, connection=None):
        facts, resources = self._candidate_inputs(actor, task_id, command, connection=connection)
        if resources["kind"] == "task_clip_preview":
            try:
                return self._with_pair_budget(facts, resources)
            except ClipPreviewUnavailable as exc:
                raise exc.for_preparation({"task_id": task_id, "candidate_id": command.candidate_id,
                    "version_id": command.version_id, "sequence": command.sequence, "clip_id": command.clip_id})
        return facts, resources

    def prepare_candidate_pair(self, actor, task_id, command, *, connection=None):
        """Read the same silent pair as production before a short-preview profile exists."""
        if command.with_audio or command.whole_candidate:
            raise ClipPreviewConflict("设备准备需要一个镜头的静音双侧比较")
        return self._candidate_inputs(actor, task_id, command, connection=connection)

    def _candidate_inputs(self, actor, task_id, command, *, connection=None):
        with (closing(self.repository.connection_factory()) if connection is None else nullcontext(connection)) as conn:
            if connection is None:
                conn.execute("BEGIN")
            task, candidate, version = self.require_candidate_head(actor, task_id, command, connection=conn)
            baseline = self.repository.timeline_records.get_candidate_version(candidate, candidate.base_version_id, connection=conn)
            montage = version.snapshot["montage"]
            plan = creation_task_montage_plan_from_payload(montage)
            original = creation_task_montage_plan_from_payload(baseline.snapshot["montage"])
            if command.whole_candidate:
                if command.clip_id is not None or not command.with_audio:
                    raise ClipPreviewConflict("整段候选预览需要完整范围和音轨")
                from app.creation.editing.candidate_preview_audio import seal_whole_candidate_picture
                facts, resources = seal_whole_candidate_picture(
                    self, task, actor, version, plan, baseline, original, connection=conn)
                facts.update(base_version_id=version.id, candidate_id=candidate.id,
                    formal_base_version_id=baseline.id)
                return facts, resources
            if command.clip_id is None:
                raise ClipPreviewConflict("候选预览缺少镜头范围")
            clip = next((item for item in plan.clips if item.id == command.clip_id), None)
            before = next((item for item in original.clips if item.id == command.clip_id), None)
            if clip is None or before is None:
                raise ClipPreviewConflict("候选或正式基线缺少所选镜头")
            if clip.person_render_id or before.person_render_id:
                raise ClipPreviewConflict("候选短预览目前支持素材镜头")
            if (original.aspect_ratio != plan.aspect_ratio or
                    replace(clip, fit_mode=before.fit_mode, crop_x=before.crop_x, crop_y=before.crop_y) != before):
                raise ClipPreviewConflict("候选短预览目前仅支持同一镜头范围的画面裁切")
            source_facts = self.repository.clip_sources.facts(actor.workspace_id, task_id,
                clip_ids=[clip.id], replacement=None, user_id=actor.user_id or actor.member_id,
                local_diagnostic=False, montage=montage, connection=conn)
            source = self.repository.resolve_clip_media_reference(
                actor.workspace_id, clip.asset_id, clip.source_path, connection=conn)
            if command.with_audio:
                from app.creation.editing.candidate_preview_audio import seal_candidate_picture
                facts, resources = seal_candidate_picture(self, task, actor, plan, clip, source, connection=conn)
                facts.update(base_version_id=version.id, candidate_id=candidate.id,
                    formal_base_version_id=baseline.id, source_facts=source_facts)
                return facts, resources
            facts, resources = self._pair_inputs(actor, task, version, plan, [before], [clip], source=source)
        facts.update(candidate_id=candidate.id, formal_base_version_id=baseline.id, source_facts=source_facts)
        return facts, resources

    def _pair_inputs(self, actor, task, version, plan, before, after, *, source=None):
        if any(VisualEffects.model_validate(clip.visual_effects).beauty_strength or
               VisualEffects.model_validate(clip.visual_effects).skin_exposure for clip in after):
            raise ValueError("本机人像效果尚无受许可执行路径，请先移除该效果")
        clip = before[0]
        if source is None:
            source, _asset = self.authorized_source(actor, task, clip)
        if source is None:
            raise ValueError("当前镜头媒体不可用")
        source = Path(source).resolve()
        stat = source.stat()
        width, height = preview_size(plan.aspect_ratio)
        duration = min(5., clip.timeline_end_seconds - clip.timeline_start_seconds)
        facts = {"base_version_id":version.id, "timeline_sequence":version.sequence,
            "clip":asdict(clip), "aspect_ratio":plan.aspect_ratio,
            "source":[clip.source_path, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns],
            "source_path":str(source), "source_inode":stat.st_ino, "source_device":stat.st_dev,
            "selected_clips":[asdict(item) for item in before], "candidates":[asdict(item) for item in after]}
        resources = {"kind":"task_clip_preview", "execution_mode":"cpu_ffmpeg", "duration_seconds":duration,
            "width_px":width, "height_px":height, "input_bytes":stat.st_size, "clip_count":1, "overlay_count":0,
            "clip_preview":True, "silent":True, "preview_window_limit_seconds":5., "output_count":2}
        return facts, resources

    def _with_pair_budget(self, facts, resources):
        budget = self.budget()
        if budget is None:
            raise ClipPreviewUnavailable("CPU 短镜头预览预算尚未标定，请先准备当前镜头。未接收媒体作业。")
        scope_digest = getattr(budget, "preparation_scope_digest", None)
        if scope_digest is not None:
            if scope_digest != clip_preview_scope_digest(facts):
                raise ClipPreviewUnavailable("设备资源档尚未准备此静音双侧预览。请为当前镜头准备后重新提交。")
            resources = {**resources, "preparation_scope_digest": scope_digest}
        return facts, {**resources, "max_output_bytes":budget.max_output_bytes, "threads":budget.max_threads,
            "timeout_seconds":budget.max_timeout_seconds}

    def proposal(self, actor, command, *, records=(), job=None):
        task, base, plan, before, after = self.prepare(actor, command)
        refs = [f"clip:{clip.id}" for clip in before]
        source = command.source
        if source is not None and job is not None:
            source = {**source, "media_job_id":job.id, "actor_identity":actor.identity_payload()}
        from copy import deepcopy
        from app.creation.editing.sources import EditSourceVerifier
        candidate = deepcopy(plan)
        changed = {clip.id:clip for clip in after}
        candidate.clips = [changed.get(clip.id, clip) for clip in candidate.clips]
        action = ({'clip_ids':command.clip_ids, 'effects':command.values} if command.operation_type == 'AdjustVisualEffects'
            else {'clip_id':command.clip_ids[0], **command.values})
        metadata = EditCommand(actor.workspace_id, command.task_id,
            {'member_id':actor.user_id or actor.member_id, 'local_diagnostic':False}, command.base_version_id,
            command.operation_type, action, source)
        verifier = EditSourceVerifier(self.repository, identity=metadata.actor_identity)
        metadata = verifier.bind_affected(metadata, plan, candidate)
        source_scope = verifier.scope_payload(metadata)
        now = job.created_at if job is not None else utc_now()
        suffix = job.id if job is not None else uuid4().hex
        intent = EditIntent(id=f"intent_clip_{suffix}", workspace_id=actor.workspace_id, task_id=task.id,
            raw_command=(source.get("raw_command") if source else None) or command.raw_command,
            context_stage="montage", selected_object_refs=refs, playhead_ms=round(before[0].timeline_start_seconds * 1000),
            intent_type="visual_adjustment" if command.operation_type == "AdjustVisualEffects" else "exact_montage_edit",
            scope={"kind":"clips", "clip_ids":command.clip_ids},
            constraints={"preserve_timing":True, "preserve_audio":True, "affected_source_scope":source_scope,
                **({"request_source":source} if source else {})},
            confidence=1, status="interpreted", created_at=now)
        labels = {"AdjustVisualEffects":f"调整 {len(before)} 个镜头的画面效果", "ChangeCrop":"调整画面适配", "ChangeClipSpeed":"改变画面速度，保留成片时长、声音和字幕"}
        if command.operation_type == "AdjustVisualEffects":
            values = {"base_version_id":base.id, "effects":command.values,
                "expected_clips":{clip.id:asdict(clip) for clip in before}}
        else:
            values = {"base_version_id":base.id, "clip_id":before[0].id, "expected_asset_id":before[0].asset_id,
                "expected_segment_id":before[0].segment_id, **command.values}
            if command.operation_type == "ChangeCrop":
                values.update(asset_id=before[0].asset_id, segment_id=before[0].segment_id, source_start_seconds=before[0].source_start_seconds)
        previews = {side:{"ref":f"timeline:{base.id}", "label":label, "detail":"草稿参数已计算；应用时保存新版本，不自动生成媒体。"}
            for side, label in (("before","当前草稿"), ("after","修改后草稿"))}
        for side, record in zip(("before", "after"), records):
            previews[side].update(ref=record.logical_ref, video_url=f"/api/creation-tasks/{task.id}/visual/artifacts/{record.id}",
                detail=f"仅预览代表镜头 {plan.clips.index(before[0])+1} 的开头（最多 5 秒，静音画面，不含字幕和图层）；未覆盖相邻转场。确认将应用到 {len(before)} 个指定镜头，不改变声音和时长。")
        if command.operation_type in {'ChangeCrop', 'ChangeClipSpeed'}:
            from app.creation.editing.metadata import describe_clip_settings
            for side, clip in (('before', before[0]), ('after', after[0])):
                previews[side]['detail'] = describe_clip_settings(clip, plan.clips, command.operation_type)
        invalidated = [ref for ref in (plan.output_path, plan.subtitle_path) if ref]
        if any(Path(ref).is_absolute() or ".." in Path(ref).parts for ref in invalidated):
            raise ClipPreviewConflict("当前成片仍使用迁移前的文件引用，不能建立可撤销修改")
        proposal = EditProposal(id=f"proposal_clip_{suffix}", workspace_id=actor.workspace_id, task_id=task.id,
            intent_id=intent.id, summary=labels[command.operation_type], target_refs=refs,
            operation={"operation_type":command.operation_type, "payload":values}, invalidated_refs=invalidated,
            external_effects=["已在本地生成开头最多5秒的静音画面对比；声音、字幕和任务版本尚未改变。"] if records else [],
            preview=previews, created_at=now, updated_at=now)
        return self.repository.edit_adoption.save_clip_preview_proposal(intent, proposal, expected_version_id=base.id)
