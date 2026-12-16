"""Creation render publication, recovery and current/historical output validity."""
from __future__ import annotations

from contextlib import closing, contextmanager, ExitStack
from dataclasses import asdict, dataclass, replace
import hashlib
import json
import os
from pathlib import Path
import stat
from tempfile import mkdtemp, TemporaryDirectory
from uuid import uuid4

from app.artifact_store import ArtifactStore, PublishedArtifact
from app.creation.duration_requirement import DurationRequirement, DurationConflict
from app.creation.picture_fragment_layers import PICTURE_LAYER_CONTRACT
from app.canvas import canvas_size
from app.creation.contracts import (
    ArtifactRecord,
    DependencyEdge,
    JobRun,
    TaskEvent,
    TimelineVersion,
    TransformRun,
)
from app.creation.editing.metadata_use_case import InvalidMontage
from app.creation.staged_publication import StagedPublication
from app.creation.transactions import clone_subtitle_track as _clone_subtitle_track, clone_cover_asset as _clone_cover_asset
from app.creation_execution import CpuRenderGrantContext, CreationExecutionActor
from app.creation.source_task_use_case import MANUAL_SCENE_PROOF, resolve_adopted_manual_source
from app.media.picture_preview import PicturePreviewRejected
from app.models import utc_now
from app.montage import CreationTaskMontagePlan, creation_task_montage_plan_from_payload, creation_task_montage_plan_to_payload, _validate_rendered_media
from app.task_audio import is_silent_source_render
from app.materials.contracts import MediaAuthorityError
from app.creation.contracts import CreationTask
from app.task_runtime import JobFailure, JobResult
from app.video_tracks import default_video_tracks

CREATION_TASK_MONTAGE_RENDER_CONTRACT_VERSION = "creation-task-montage-render/v23"


class RenderRejected(Exception):
    def __init__(self, *, status_code, detail):
        self.status_code, self.detail = status_code, detail
        super().__init__(f'{status_code}: {detail}')


def stage_failure(*, status_code, error, reason, impact, repair_action, retryable):
    return RenderRejected(status_code=status_code, detail={
        'error': error, 'reason': reason, 'impact': impact,
        'repair_action': repair_action, 'retryable': retryable,
    })

def render_input_payload(
    plan, *, subtitles_visible: bool, subtitle_tracks: list[dict[str, object]],
    timeline_version_id: str | None = None, bind_timeline_version: bool = False,
    portrait_runtime_fingerprint: str | None = None,
) -> dict[str, object]:
    payload = creation_task_montage_plan_to_payload(plan)
    for transient_key in ("status", "message", "output_path", "subtitle_path", "updated_at"):
        payload.pop(transient_key, None)
    payload["render_contract_version"] = CREATION_TASK_MONTAGE_RENDER_CONTRACT_VERSION
    payload["picture_layer_contract"] = PICTURE_LAYER_CONTRACT
    if bind_timeline_version:
        payload["timeline_version_id"] = timeline_version_id
    payload["subtitles_visible"] = subtitles_visible
    payload["subtitle_tracks"] = subtitle_tracks
    if portrait_runtime_fingerprint is not None:
        payload["portrait_runtime_fingerprint"] = portrait_runtime_fingerprint
    return payload


def render_input_refs(task: CreationTask, plan) -> list[str]:
    return list(dict.fromkeys([
        f"montage-plan://{task.id}/{plan.id}",
        *([plan.narration_audio_path] if plan.narration_audio_path else []),
        *(clip.source_path for clip in plan.clips),
        *((clip.source_ref for track in plan.audio_timeline.tracks for clip in track.clips) if plan.audio_timeline else ()),
        *(f"person-render://{clip.person_render_id}" for clip in plan.clips if clip.person_render_id),
        *(item["source_ref"] for item in plan.graphic_overlays if item.get("kind") == "image"),
    ]))


def render_input_digest_for(payload: dict[str, object]) -> str:
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def readback_render_input_payload(plan, *, original_montage, sealed_digest, subtitles_visible,
                                  subtitle_tracks, timeline_version_id):
    payload = render_input_payload(plan, subtitles_visible=subtitles_visible, subtitle_tracks=subtitle_tracks,
        timeline_version_id=timeline_version_id, bind_timeline_version=True)
    if ("video_tracks" in original_montage
            or any("video_track_id" in clip or "linked_audio_clip_ids" in clip for clip in original_montage["clips"])
            or plan.video_tracks != default_video_tracks()
            or any(clip.video_track_id != "v1" or clip.linked_audio_clip_ids for clip in plan.clips)
            or render_input_digest_for(payload) == sealed_digest):
        return payload
    # Old receipts predate these defaults. An explicitly edited track must
    # still be covered by the digest, including after a timeline restore.
    del payload["video_tracks"]
    for clip in payload["clips"]:
        del clip["video_track_id"], clip["linked_audio_clip_ids"]
    return payload


def render_input_for_version(plan, version, tracks, *, bind_timeline_version, portrait_runtime_fingerprint=None):
    explicit = version is not None and "subtitle_track_ids" in version.snapshot
    visible = (any(track.status == "valid" and track.style.get("enabled", True) for track in tracks)
        if tracks or explicit else bool(plan.cues))
    return render_input_payload(
        plan, subtitles_visible=visible, subtitle_tracks=[
            {"language": track.language, "style": track.style, "cues": [asdict(cue) for cue in track.cues]}
            for track in tracks if track.status == "valid"
        ], timeline_version_id=version.id if version is not None else None,
        bind_timeline_version=bind_timeline_version, portrait_runtime_fingerprint=portrait_runtime_fingerprint,
    )


def _file_revision(info: os.stat_result) -> tuple[int, int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@dataclass(frozen=True)
class _RenderArtifact:
    published: PublishedArtifact
    revision: tuple[int, int, int, int, int] | None = None
    staged: StagedPublication | None = None

    def require_current(self, store: ArtifactStore) -> None:
        if self.revision is None and self.staged is None:
            return
        try:
            target = store.resolve_file(self.published.logical_ref)
            if self.staged is not None:
                current = (target == self.staged.target
                           and self.staged.measured_bytes(self.published) == self.published.size_bytes)
            else:
                current = _file_revision(target.lstat()) == self.revision
        except FileNotFoundError as exc:
            raise OSError("成片文件在登记前已移除") from exc
        if not current:
            raise OSError("成片或原暂存文件在登记前已变化")


def _retire_staged_file(directory: int, name: str, revision: tuple[int, int, int, int, int]) -> None:
    # A renderer may reuse its public scratch name after the first stat. Move
    # that entry into a fresh private directory before deciding what to unlink.
    current = os.stat(name, dir_fd=directory, follow_symlinks=False)
    if not stat.S_ISREG(current.st_mode) or current.st_nlink != 1 or _file_revision(current) != revision:
        return
    retired = f".retired-{uuid4().hex}"
    os.mkdir(retired, 0o700, dir_fd=directory)
    private = os.open(retired, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
    try:
        os.rename(name, "payload", src_dir_fd=directory, dst_dir_fd=private)
        moved = os.stat("payload", dir_fd=private, follow_symlinks=False)
        # Rename may change ctime. A replacement must survive for reconciliation.
        if (stat.S_ISREG(moved.st_mode) and moved.st_nlink == 1
                and _file_revision(moved)[:4] == revision[:4]):
            os.unlink("payload", dir_fd=private)
    finally:
        os.close(private)
    os.rmdir(retired, dir_fd=directory)


@contextmanager
def _render_staging_directory(root: Path, prefix: str):
    path = Path(mkdtemp(prefix=prefix, dir=root.resolve()))
    directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    owned: dict[str, tuple[int, int, int, int, int]] = {}
    try:
        yield path, owned
    finally:
        try:
            if os.path.samestat(path.lstat(), os.fstat(directory)):
                for name, revision in owned.items():
                    try:
                        _retire_staged_file(directory, name, revision)
                    except FileNotFoundError:
                        continue
                # Never traverse an occupied directory after publication.
                if os.path.samestat(path.lstat(), os.fstat(directory)):
                    path.rmdir()
        except OSError:
            # Reoccupied, moved and unreadable staging must stay for reconciliation.
            pass
        finally:
            os.close(directory)


class RenderStageUseCase:
    def __init__(self, repository, metadata, person_preview, video_job_runner, settings):
        self.repository = repository
        self.metadata = metadata
        self.person_preview = person_preview
        self.video_job_runner = video_job_runner
        self.settings = settings

    def _describe_render_artifact(
        self, logical_ref: str, context: CpuRenderGrantContext | None,
    ) -> _RenderArtifact:
        store = self.metadata.artifact_store
        if context is None:
            return _RenderArtifact(store.describe(logical_ref))
        context.check_execution_limits()
        path = store.resolve_file(logical_ref)
        with context.scheduler.stream_dependency_check(context.grant) as verify_dependencies:
            # Capture the dependency before the full resource sample can block.
            context.check()

            def check():
                context.check_execution_limits()
                verify_dependencies()
                context.check_execution_limits()

            check()
            try:
                before = path.lstat()
                revision = _file_revision(before)
                descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(descriptor, "rb") as stream:
                    opened = os.fstat(stream.fileno())
                    if not stat.S_ISREG(opened.st_mode) or _file_revision(opened) != revision:
                        raise OSError("成片产物在回读前已变化")
                    digest = hashlib.sha256()
                    size = 0
                    while True:
                        check()
                        block = stream.read(1024 * 1024)
                        if not block:
                            break
                        digest.update(block)
                        size += len(block)
                    context.check()
                    check()
                    if (size != before.st_size or _file_revision(os.fstat(stream.fileno())) != revision
                            or _file_revision(store.resolve_file(logical_ref).lstat()) != revision):
                        raise OSError("成片产物在回读期间已变化")
            except FileNotFoundError as exc:
                raise OSError("成片产物在回读期间已移除") from exc
        return _RenderArtifact(PublishedArtifact(logical_ref, digest.hexdigest(), size), revision=revision)

    def _publish_render_artifact(
        self, logical_ref: str, staged_path: Path, context: CpuRenderGrantContext | None,
    ) -> _RenderArtifact:
        try:
            return self._describe_render_artifact(logical_ref, context)
        except FileNotFoundError:
            pass
        store = self.metadata.artifact_store
        if context is None:
            return _RenderArtifact(store.publish_file(logical_ref, staged_path))
        # Rendering and publication share the output root. Consuming the
        # staged file on that volume leaves no second file to charge as scratch.
        staged = StagedPublication(
            {"staging": staged_path, "published": staged_path.with_suffix(".copying")},
            store.storage_root / logical_ref,
            with_manifest=False,
        )
        artifact = _RenderArtifact(staged.publish(store, logical_ref, context), staged=staged)
        artifact.require_current(store)
        return artifact

    def _manual_source_for_render(self, task, creation_plan, context):
        if MANUAL_SCENE_PROOF not in (creation_plan.source_media or {}):
            return {}
        if (context is None or context.grant.workspace_id != task.workspace_id
                or context.grant.owner_type != "creation_job" or not context.grant.unit_key.startswith("render:")):
            raise PermissionError("原片采用仅限当前任务的正式成片许可")
        job = self.repository.job_records.get_job_run(task.workspace_id, context.grant.owner_id)
        start = self.repository.execution_records.get_task_event(task.workspace_id, f"event_{job.id}_start")
        if job.task_id != task.id or start.task_id != task.id:
            raise PermissionError("成片许可不属于原片采用任务")
        actor = CreationExecutionActor.from_event(task.workspace_id, start.payload)
        verdict = context.task_authorization_verdict(actor, task.id)
        if (self.metadata.picture_renderer.verify_identity(actor) if verdict is None else verdict) != "ready":
            raise PermissionError("当前成片成员许可不可核验")
        context.check()
        return {"manual_source": resolve_adopted_manual_source(self.repository, task, creation_plan, actor)}

    def render(
        self,
        workspace_id: str, task_id: str, *, render_context: CpuRenderGrantContext | None = None,
    ) -> CreationTaskMontagePlan:
        task = self.task_or_missing(workspace_id, task_id)
        try:
            plan = creation_task_montage_plan_from_payload(
                self.repository.get_creation_task_montage_plan(workspace_id, task_id)
            )
        except KeyError as exc:
            raise RenderRejected(status_code=404, detail="creation task montage plan not found") from exc
        creation_plan = self.repository.plan_records.get_creation_plan(workspace_id, task.plan_id)
        try:
            DurationRequirement.require_timeline(creation_plan, plan)
        except DurationConflict as exc:
            raise RenderRejected(status_code=409, detail=str(exc)) from exc
        if any(clip.needs_confirmation for clip in plan.clips) or plan.status not in {"ready", "rendering", "rendered", "failed"}:
            raise RenderRejected(status_code=409, detail="仍有镜头等待确认，请先检查并确认这些镜头。")
        if not plan.narration_audio_path and not (
            creation_plan.source_media is not None and plan.audio_timeline is not None
            and plan.script_id is None and task.confirmed_script_id is None
            and task.narration_cache_key is None
        ):
            raise RenderRejected(status_code=409, detail="creation task narration missing")
        if render_context is not None:
            self.graphic_source_paths(workspace_id, task_id, plan.graphic_overlays, render_context)
        if render_context is not None and any(
            clip.visual_effects.get("beauty_strength") or clip.visual_effects.get("skin_exposure")
            for clip in plan.clips
        ):
            raise RenderRejected(status_code=409, detail="本机人像效果尚无受许可执行路径，请先移除该效果")
        try:
            adopted = self._manual_source_for_render(task, creation_plan, render_context)
            self.metadata.picture_renderer.validate_material_use(workspace_id, plan, **adopted)
        except (ValueError, PermissionError) as exc:
            raise RenderRejected(status_code=409,detail=str(exc)) from exc
        active_subtitle_tracks = self.current_subtitle_tracks(workspace_id, task, montage=plan)
        active_version = (
            self.repository.timeline_records.get_timeline_version(workspace_id, task.current_timeline_version_id)
            if task.current_timeline_version_id
            else None
        )
        explicit_subtitles = active_version is not None and "subtitle_track_ids" in active_version.snapshot
        active_cover = (
            self.metadata.cover_asset_for_version(workspace_id, task.id, active_version)
            if active_version is not None
            else None
        )
        portrait_runtime_fingerprint = None
        if any(clip.visual_effects.get("beauty_strength") or clip.visual_effects.get("skin_exposure") for clip in plan.clips):
            try:
                portrait_runtime_fingerprint = self.metadata.picture_renderer.portrait_processor(workspace_id).fingerprint()
            except ValueError as exc:
                raise RenderRejected(status_code=422,detail=str(exc)) from exc
        plan_input = render_input_for_version(
            plan, active_version, active_subtitle_tracks,
            bind_timeline_version=render_context is not None,
            portrait_runtime_fingerprint=portrait_runtime_fingerprint,
        )
        subtitles_visible = plan_input["subtitles_visible"]
        input_refs = render_input_refs(task, plan)
        input_digest = render_input_digest_for(plan_input)
        if (render_context is not None and active_version is not None
                and active_version.snapshot.get("creation_render_request_id") == render_context.grant.request_id):
            # The published version owns output subtitle tracks. They were not an
            # input to this render, so bind recovery to the input captured before
            # publication instead of hashing those newly generated tracks.
            snapshot = active_version.snapshot
            original_tracks = snapshot.get("render_input_subtitle_tracks")
            original_visible = snapshot.get("render_input_subtitles_visible")
            original_digest = snapshot.get("render_input_digest")
            if (not isinstance(original_tracks, list) or not isinstance(original_visible, bool)
                    or "render_input_timeline_version_id" not in snapshot
                    or active_version.parent_version_id != snapshot["render_input_timeline_version_id"]):
                raise ValueError("成片恢复缺少原始字幕输入")
            plan_input["timeline_version_id"] = snapshot["render_input_timeline_version_id"]
            plan_input["subtitle_tracks"] = original_tracks
            plan_input["subtitles_visible"] = original_visible
            input_digest = render_input_digest_for(plan_input)
            transform_id = snapshot.get("transform_run_id")
            if not isinstance(transform_id, str) or not transform_id.startswith("transform_job_"):
                raise ValueError("成片恢复缺少内层渲染记录")
            inner_id = transform_id.removeprefix("transform_")
            inner_job = self.repository.job_records.get_job_run(workspace_id, inner_id)
            transform = self.repository.lineage_records.get_transform_run(workspace_id, transform_id)
            output_refs = [plan.output_path, plan.subtitle_path]
            if (input_digest != original_digest or inner_job.task_id != task.id
                    or inner_job.kind != "creation_task_montage_render"
                    or inner_job.status != "succeeded" or inner_job.input_digest != input_digest
                    or inner_job.output_refs != output_refs
                    or transform.task_id != task.id or transform.job_id != inner_id
                    or transform.status != "succeeded" or transform.input_digest != input_digest
                    or transform.output_refs != output_refs
                    or plan.status != "rendered" or not all(isinstance(ref, str) and ref for ref in output_refs)
                    or snapshot.get("output_refs") != output_refs):
                raise ValueError("成片恢复输入或已发布产物不匹配")
            subtitle_record = self.repository.execution_records.get_artifact_record(workspace_id, f"artifact_{inner_id}_subtitles")
            published_subtitle = self._describe_render_artifact(plan.subtitle_path, render_context).published
            if (subtitle_record.producer_job_id != inner_id or subtitle_record.logical_ref != plan.subtitle_path
                    or subtitle_record.sha256 != published_subtitle.sha256
                    or subtitle_record.size_bytes != published_subtitle.size_bytes):
                raise ValueError("成片恢复字幕产物校验失败")
            return plan
        base_idempotency_key = f"montage-render:{task.id}:{input_digest}"
        matching_jobs = [
            existing
            for existing in self.repository.job_records.list_job_runs(workspace_id, task.id)
            if existing.kind == "creation_task_montage_render"
            and existing.input_digest == input_digest
        ]
        latest_matching_job = matching_jobs[-1] if matching_jobs else None
        if latest_matching_job is not None and latest_matching_job.status in {
            "queued",
            "running",
        }:
            raise RenderRejected(status_code=409, detail="montage render is already running")
        if (
            plan.status == "rendering"
            and (latest_matching_job is None or latest_matching_job.status != "interrupted")
        ):
            raise RenderRejected(status_code=409, detail="montage render is not resumable")
        if (render_context is None and latest_matching_job is not None
                and latest_matching_job.status == "succeeded"):
            reusable_records = [
                record
                for record in self.repository.execution_records.list_artifact_records(workspace_id, task.id)
                if record.producer_job_id == latest_matching_job.id
                and record.logical_ref in latest_matching_job.output_refs
            ]
            reusable_by_kind = {record.kind: record for record in reusable_records}
            reusable_video = reusable_by_kind.get("rendered_video")
            reusable_subtitles = reusable_by_kind.get("subtitle_track")
            if reusable_video is not None and reusable_subtitles is not None:
                try:
                    self.metadata.artifact_store.describe(reusable_video.logical_ref)
                    self.metadata.artifact_store.describe(reusable_subtitles.logical_ref)
                except FileNotFoundError:
                    pass
                else:
                    plan.status = "rendered"
                    plan.output_path = reusable_video.logical_ref
                    plan.subtitle_path = reusable_subtitles.logical_ref
                    plan.message = "已复用输入一致且通过校验的成片，等待检查。"
                    rendered_payload = creation_task_montage_plan_to_payload(plan)
                    self.repository.montage_plan_adoption.save_creation_task_montage_plan(
                        workspace_id, task.id, plan.id, rendered_payload
                    )
                    versions = self.repository.timeline_records.list_timeline_versions(workspace_id, task.id)
                    current_task = self.repository.task_records.get_creation_task(workspace_id, task.id)
                    version_id = f"timeline_{uuid4().hex}"
                    inherited_cover = (
                        _clone_cover_asset(active_cover, timeline_version_id=version_id)
                        if active_cover is not None else None
                    )
                    version = self.repository.timeline_records.create_timeline_version(
                        TimelineVersion(
                            id=version_id,
                            workspace_id=workspace_id,
                            task_id=task.id,
                            parent_version_id=current_task.current_timeline_version_id,
                            sequence=(versions[-1].sequence + 1) if versions else 1,
                            snapshot={
                                "montage": rendered_payload,
                                **self.metadata.current_narration_snapshot(workspace_id, current_task),
                            **({"subtitle_track_ids": []} if explicit_subtitles and not active_subtitle_tracks else {}),
                                "output_refs": [
                                    reusable_video.logical_ref,
                                    reusable_subtitles.logical_ref,
                                ],
                                "reused_job_id": latest_matching_job.id,
                                **({"cover_asset_id": inherited_cover.id} if inherited_cover else {}),
                            },
                            created_by_operation_id=None,
                        )
                    )
                    if inherited_cover is not None:
                        self.repository.cover_records.create_cover_asset(inherited_cover)
                    if not self.repository.subtitle_records.list_subtitle_tracks(
                        workspace_id, task.id, timeline_version_id=version.id
                    ):
                        if active_subtitle_tracks:
                            for active_track in active_subtitle_tracks:
                                self.repository.subtitle_records.create_subtitle_track(
                                    _clone_subtitle_track(
                                        active_track,
                                        timeline_version_id=version.id,
                                        artifact_ref=(
                                            reusable_subtitles.logical_ref
                                            if active_track.source_language is None
                                            else active_track.artifact_ref
                                        ),
                                        transform_id=(
                                            f"transform_{latest_matching_job.id}"
                                            if active_track.source_language is None
                                            else active_track.transform_id
                                        ),
                                    )
                                )
                        elif not explicit_subtitles:
                            initial_track = self.subtitle_track_from_montage(
                                workspace_id, task, version, plan
                            )
                            if initial_track is not None:
                                self.repository.subtitle_records.create_subtitle_track(initial_track)
                    self.repository.execution_records.append_task_event(
                        TaskEvent(
                            id=f"event_{version.id}_render_reused",
                            workspace_id=workspace_id,
                            task_id=task.id,
                            job_id=latest_matching_job.id,
                            event_type="render_reused",
                            payload={
                                "timeline_version_id": version.id,
                                "output_refs": [
                                    reusable_video.logical_ref,
                                    reusable_subtitles.logical_ref,
                                ],
                            },
                        )
                    )
                    return plan
        idempotency_key = (
            latest_matching_job.idempotency_key
            if latest_matching_job is not None
            and latest_matching_job.status == "interrupted"
            else f"{base_idempotency_key}:retry:{len(matching_jobs)}"
            if matching_jobs
            else base_idempotency_key
        )
        job = JobRun(
            id=f"job_{uuid4().hex}",
            workspace_id=workspace_id,
            task_id=task.id,
            kind="creation_task_montage_render",
            idempotency_key=idempotency_key,
            input_digest=input_digest,
        )

        def render_job(context) -> JobResult:
            staging_cleanup = ExitStack()
            running_job = self.repository.job_records.get_job_run(
                context.workspace_id, context.job_id
            )
            try:
                video_ref = f"artifacts/{task.id}/{context.job_id}/preview.mp4"
                subtitle_ref = f"artifacts/{task.id}/{context.job_id}/subtitles.srt"
                try:
                    published_video = self._describe_render_artifact(video_ref, render_context)
                    published_subtitles = self._describe_render_artifact(subtitle_ref, render_context)
                    rendered = plan
                    rendered.status = "rendered"
                except FileNotFoundError:
                    narration_path = (self.repository.narration_artifacts.resolve_authorized_narration_audio_reference(
                        workspace_id, plan.narration_audio_path
                    ) if plan.narration_audio_path else None)
                    rendering_payload = creation_task_montage_plan_to_payload(plan)
                    rendering_payload["status"] = "rendering"
                    self.repository.montage_plan_adoption.save_creation_task_montage_plan(
                        workspace_id, task.id, plan.id, rendering_payload,
                        **({"expected_current_version_id": plan_input["timeline_version_id"]}
                           if render_context is not None else {}),
                    )
                    plan.status = "ready"
                    staging_root = Path(self.settings.video_output_path).expanduser() / ".job-staging"
                    staging_root.mkdir(parents=True, exist_ok=True)
                    if render_context is None:
                        staging = staging_cleanup.enter_context(
                            TemporaryDirectory(prefix=f"{context.job_id}-", dir=staging_root)
                        )
                        staging_path, owned = Path(staging).resolve(), None
                    else:
                        staging_path, owned = staging_cleanup.enter_context(
                            _render_staging_directory(staging_root, f"{context.job_id}-")
                        )
                    rendering_plan = creation_task_montage_plan_from_payload(
                        creation_task_montage_plan_to_payload(plan)
                    )
                    rendered_variant = self.render_montage(
                        workspace_id,
                        rendering_plan,
                        narration_path,
                        job_staging_path=staging_path,
                        subtitle_tracks=active_subtitle_tracks if active_subtitle_tracks or explicit_subtitles else None,
                        **({"render_context": render_context} if render_context is not None else {}),
                        **adopted,
                    )
                    rendered = plan
                    rendered.status = rendered_variant.status
                    if owned is not None:
                        # A failed renderer has not handed over any file identities.
                        names = ["preview.mp4", "subtitles.srt"]
                        if rendering_plan.audio_timeline is not None:
                            names.append("timeline-mix.wav")
                        for name in names:
                            try:
                                file_stat = (staging_path / name).lstat()
                            except FileNotFoundError:
                                continue
                            if stat.S_ISREG(file_stat.st_mode) and file_stat.st_nlink == 1:
                                owned[name] = _file_revision(file_stat)
                    published_video = self._publish_render_artifact(
                        video_ref, staging_path / "preview.mp4", render_context
                    )
                    if owned is not None and published_video.staged is not None:
                        owned.pop("preview.mp4", None)
                    published_subtitles = self._publish_render_artifact(
                        subtitle_ref, staging_path / "subtitles.srt", render_context
                    )
                    if owned is not None and published_subtitles.staged is not None:
                        owned.pop("subtitles.srt", None)

                store = self.metadata.artifact_store
                if render_context is not None:
                    render_context.check()
                    render_context.check_execution_limits()
                with closing(self.repository.connection_factory()) as conn, conn:
                    conn.execute("BEGIN IMMEDIATE")
                    published_video.require_current(store)
                    published_subtitles.require_current(store)
                    for artifact_id, kind, output in (
                        (f"artifact_{context.job_id}_video", "rendered_video", published_video),
                        (f"artifact_{context.job_id}_subtitles", "subtitle_track", published_subtitles),
                    ):
                        published = output.published
                        try:
                            previous = self.repository.execution_records.get_artifact_record(
                                workspace_id, artifact_id, connection=conn
                            )
                        except KeyError:
                            self.repository.execution_records.create_artifact_record(
                                ArtifactRecord(
                                    id=artifact_id,
                                    workspace_id=workspace_id,
                                    task_id=task.id,
                                    kind=kind,
                                    logical_ref=published.logical_ref,
                                    sha256=published.sha256,
                                    size_bytes=published.size_bytes,
                                    producer_job_id=context.job_id,
                                    input_refs=input_refs,
                                ),
                                connection=conn,
                            )
                        else:
                            if render_context is not None and (
                                previous.logical_ref != published.logical_ref
                                or previous.sha256 != published.sha256
                                or previous.size_bytes != published.size_bytes
                            ):
                                raise OSError("成片回读与原登记摘要或大小不一致")
                    published_video.require_current(store)
                    published_subtitles.require_current(store)

                output_refs = [video_ref, subtitle_ref]
                active_transform_id = f"transform_{context.job_id}"
                try:
                    transform = self.repository.lineage_records.get_transform_run(
                        workspace_id, active_transform_id
                    )
                except KeyError:
                    transform = self.repository.lineage_records.create_transform_run(
                        TransformRun(
                            id=active_transform_id,
                            workspace_id=workspace_id,
                            task_id=task.id,
                            job_id=context.job_id,
                            transform_type="montage_render",
                            input_digest=input_digest,
                            input_refs=input_refs,
                            output_refs=output_refs,
                            engine="ffmpeg+ffprobe",
                            parameters={
                                "aspect_ratio": plan.aspect_ratio,
                                "subtitle_burned_in": subtitles_visible,
                                "render_contract_version": CREATION_TASK_MONTAGE_RENDER_CONTRACT_VERSION,
                            },
                            status="succeeded",
                            started_at=running_job.started_at or utc_now(),
                            finished_at=utc_now(),
                        )
                    )
                for upstream_ref in input_refs:
                    for downstream_ref in output_refs:
                        edge_digest = hashlib.sha256(
                            f"{upstream_ref}\n{downstream_ref}".encode("utf-8")
                        ).hexdigest()[:24]
                        edge_id = f"edge_{context.job_id}_{edge_digest}"
                        try:
                            self.repository.lineage_records.get_dependency_edge(workspace_id, edge_id)
                        except KeyError:
                            self.repository.lineage_records.create_dependency_edge(
                                DependencyEdge(
                                    id=edge_id,
                                    workspace_id=workspace_id,
                                    task_id=task.id,
                                    upstream_ref=upstream_ref,
                                    downstream_ref=downstream_ref,
                                    created_by_transform_id=transform.id,
                                )
                            )

                rendered.output_path = video_ref
                rendered.subtitle_path = subtitle_ref
                rendered.message = "带字幕的成片已生成，等待检查。"
                rendered_payload = creation_task_montage_plan_to_payload(rendered)
                version_id = f"timeline_{context.job_id}"
                try:
                    version = self.repository.timeline_records.get_timeline_version(
                        workspace_id, version_id
                    )
                except KeyError:
                    versions = self.repository.timeline_records.list_timeline_versions(workspace_id, task.id)
                    current_task = self.repository.task_records.get_creation_task(workspace_id, task.id)
                    parent_version_id = current_task.current_timeline_version_id
                    if (render_context is not None
                            and parent_version_id != plan_input["timeline_version_id"]):
                        raise ValueError("渲染期间当前时间线已变化，请重新安排成片")
                    if parent_version_id is None and versions:
                        parent_version_id = versions[-1].id
                    version = TimelineVersion(
                        id=version_id,
                        workspace_id=workspace_id,
                        task_id=task.id,
                        parent_version_id=parent_version_id,
                        sequence=(versions[-1].sequence + 1) if versions else 1,
                        snapshot={
                            "montage": rendered_payload,
                            **self.metadata.current_narration_snapshot(workspace_id, current_task),
                            **({"subtitle_track_ids": []} if explicit_subtitles and not active_subtitle_tracks else {}),
                            "output_refs": output_refs,
                            "transform_run_id": transform.id,
                            **({
                                "creation_render_request_id": render_context.grant.request_id,
                                "render_input_digest": input_digest,
                                "render_input_timeline_version_id": plan_input["timeline_version_id"],
                                "render_input_subtitle_tracks": plan_input["subtitle_tracks"],
                                "render_input_subtitles_visible": subtitles_visible,
                            } if render_context is not None else {}),
                            **({"cover_asset_id": f"cover_{version_id}"} if active_cover else {}),
                        },
                        created_by_operation_id=None,
                    )
                if render_context is not None:
                    render_context.check()
                    render_context.check_execution_limits()
                    published_video.require_current(store)
                    published_subtitles.require_current(store)
                self.repository.montage_plan_adoption.publish_creation_task_render(
                    workspace_id, task.id, rendered.id, rendered_payload, version,
                    **({"expected_current_version_id": plan_input["timeline_version_id"]}
                       if render_context is not None else {}),
                )
                event_id = f"event_{context.job_id}_render_succeeded"
                try:
                    self.repository.execution_records.get_task_event(workspace_id, event_id)
                except KeyError:
                    self.repository.execution_records.append_task_event(
                        TaskEvent(
                            id=event_id,
                            workspace_id=workspace_id,
                            task_id=task.id,
                            job_id=context.job_id,
                            event_type="render_succeeded",
                            payload={
                                "transform_run_id": transform.id,
                                "timeline_version_id": version.id,
                                "output_refs": output_refs,
                            },
                        )
                    )
                # The selected cover is an immutable image with its own source reference;
                # rendering a video must not silently discard or retarget that selection.
                if active_cover is not None and not self.repository.cover_records.list_cover_assets(
                    workspace_id, task.id, timeline_version_id=version.id
                ):
                    self.repository.cover_records.create_cover_asset(
                        replace(
                            _clone_cover_asset(active_cover, timeline_version_id=version.id),
                            id=version.snapshot["cover_asset_id"],
                        )
                    )
                persisted_tracks = self.repository.subtitle_records.list_subtitle_tracks(
                    workspace_id, task.id, timeline_version_id=version.id
                )
                if not persisted_tracks:
                    if active_subtitle_tracks:
                        for active_track in active_subtitle_tracks:
                            self.repository.subtitle_records.create_subtitle_track(
                                _clone_subtitle_track(
                                    active_track,
                                    timeline_version_id=version.id,
                                    artifact_ref=(
                                        subtitle_ref
                                        if active_track.source_language is None
                                        else active_track.artifact_ref
                                    ),
                                    transform_id=(
                                        transform.id
                                        if active_track.source_language is None
                                        else active_track.transform_id
                                    ),
                                )
                            )
                    elif not explicit_subtitles:
                        initial_track = self.subtitle_track_from_montage(
                            workspace_id, task, version, rendered
                        )
                        if initial_track is not None:
                            self.repository.subtitle_records.create_subtitle_track(initial_track)
                context.report_progress(100)
                return JobResult(tuple(output_refs))
            except JobFailure:
                raise
            except MediaAuthorityError as exc:
                raise JobFailure(exc.reason, exc.impact, exc.repair_action) from exc
            except (OSError, ValueError) as exc:
                raise JobFailure(
                    str(exc) or type(exc).__name__,
                    "当前任务仍没有可播放的可信成片。",
                    "检查素材、旁白和 FFmpeg 后重新渲染。",
                ) from exc
            finally:
                staging_cleanup.close()

        result = self.video_job_runner.run(job, render_job)
        if result.status != "succeeded":
            transform_id = f"transform_{result.id}"
            try:
                self.repository.lineage_records.get_transform_run(workspace_id, transform_id)
            except KeyError:
                self.repository.lineage_records.create_transform_run(
                    TransformRun(
                        id=transform_id,
                        workspace_id=workspace_id,
                        task_id=task.id,
                        job_id=result.id,
                        transform_type="montage_render",
                        input_digest=input_digest,
                        input_refs=input_refs,
                        output_refs=[],
                        engine="ffmpeg+ffprobe",
                        parameters={"aspect_ratio": plan.aspect_ratio, "subtitle_burned_in": subtitles_visible},
                        status="failed",
                        started_at=result.started_at or result.created_at,
                        finished_at=result.finished_at or utc_now(),
                        failure_reason=result.failure_reason,
                        remediation=result.repair_action,
                    )
                )
            plan.status = "failed"
            plan.output_path = None
            plan.subtitle_path = None
            plan.message = f"成片渲染失败：{result.failure_reason or '未知错误'}"
            self.repository.montage_plan_adoption.save_failed_creation_task_render_if_current(
                workspace_id, task.id, plan.id, creation_task_montage_plan_to_payload(plan),
                **({"expected_current_version_id": plan_input["timeline_version_id"]}
                   if render_context is not None else {}),
            )
            raise stage_failure(
                status_code=500,
                error="montage_render_failed",
                reason=result.failure_reason or "FFmpeg 没有生成通过校验的成片。",
                impact=result.impact or "当前任务仍没有可播放 MP4。",
                repair_action=result.repair_action or "检查输入后重新渲染。",
                retryable=result.status in {"failed", "interrupted"},
            )

        rendered = creation_task_montage_plan_from_payload(
            self.repository.get_creation_task_montage_plan(workspace_id, task.id)
        )
        current_task = self.repository.task_records.get_creation_task(workspace_id, task.id)
        self.record_usage(
            workspace_id,
            rendered,
            task_id=current_task.id,
            timeline_version_id=current_task.current_timeline_version_id,
            artifact_ref=rendered.output_path,
            trace={"job_id": result.id},
        )
        return rendered

    def valid(
        self,
        workspace_id: str, task_id: str, *, verify_media: bool = True,
        render_context: CpuRenderGrantContext | None = None,
        timeline_version: TimelineVersion | None = None,
    ) -> bool:
        try:
            task = self.repository.task_records.get_creation_task(workspace_id, task_id)
            if not task.current_timeline_version_id:
                return False
            version = timeline_version or self.repository.timeline_records.get_timeline_version(workspace_id, task.current_timeline_version_id)
            plan = version.snapshot["montage"] if timeline_version is not None else self.repository.get_creation_task_montage_plan(workspace_id, task_id)
            ref = plan.get("output_path")
            if (plan.get("status") != "rendered" or not isinstance(ref, str)
                    or plan.get("script_id") != task.confirmed_script_id):
                return False
            if version.task_id != task_id or ref not in version.snapshot.get("output_refs", []):
                return False
            if 'audio_delivery' in version.snapshot:
                from app.creation.final_delivery_adoption import valid_delivery
                return valid_delivery(self.repository, self.metadata.artifact_store, task, version, plan,
                    metadata=self.metadata, render_context=render_context if verify_media else None)
            transform_id = version.snapshot.get("transform_run_id")
            if not isinstance(transform_id, str):
                return False
            transform = self.repository.lineage_records.get_transform_run(workspace_id, transform_id)
            if (transform.task_id != task_id or transform.status != "succeeded"
                    or ref not in transform.output_refs
                    or transform.output_refs != version.snapshot.get("output_refs")):
                return False
            render_input_digest = version.snapshot.get("render_input_digest")
            if render_input_digest is not None:
                input_version_id = version.snapshot.get("render_input_timeline_version_id")
                if (not isinstance(render_input_digest, str) or not render_input_digest
                        or not isinstance(input_version_id, str)
                        or version.parent_version_id != input_version_id
                        or not isinstance(version.snapshot.get("creation_render_request_id"), str)
                        or not version.snapshot.get("creation_render_request_id")
                        or not transform_id.startswith("transform_job_")
                        or version.id != f"timeline_{transform_id.removeprefix('transform_')}"
                        or not isinstance(version.snapshot.get("render_input_subtitles_visible"), bool)
                        or not isinstance(version.snapshot.get("render_input_subtitle_tracks"), list)
                        or transform.input_digest != render_input_digest):
                    return False
                input_version = self.repository.timeline_records.get_timeline_version(workspace_id, input_version_id)
                if input_version.task_id != task_id:
                    return False
            input_plan = creation_task_montage_plan_from_payload(plan)
            input_refs = None
            if timeline_version is not None:
                if not isinstance(render_input_digest, str) or not render_input_digest:
                    return False
                input_version_id = version.snapshot.get("render_input_timeline_version_id")
                if not isinstance(input_version_id, str) or version.parent_version_id != input_version_id:
                    return False
                input_version = self.repository.timeline_records.get_timeline_version(workspace_id, input_version_id)
                input_plan_payload = input_version.snapshot.get("montage")
                subtitle_tracks = version.snapshot.get("render_input_subtitle_tracks")
                subtitles_visible = version.snapshot.get("render_input_subtitles_visible")
                if (input_version.task_id != task_id or not isinstance(input_plan_payload, dict)
                        or not isinstance(subtitle_tracks, list) or not isinstance(subtitles_visible, bool)):
                    return False
                input_plan = creation_task_montage_plan_from_payload(input_plan_payload)
                if any(clip.visual_effects.get("beauty_strength") or clip.visual_effects.get("skin_exposure")
                       for clip in input_plan.clips):
                    # The fingerprint is produced by the licensed renderer and is not sealed separately.
                    return False
                input_payload = readback_render_input_payload(
                    input_plan,
                    original_montage=input_plan_payload,
                    sealed_digest=render_input_digest,
                    subtitles_visible=subtitles_visible,
                    subtitle_tracks=subtitle_tracks,
                    timeline_version_id=input_version_id,
                )
                expected_digest = render_input_digest_for(input_payload)
                input_refs = render_input_refs(task, input_plan)
                if expected_digest != render_input_digest:
                    return False
                person_clips = [clip for clip in input_plan.clips if clip.person_render_id]
                if person_clips:
                    narration_segments = self.metadata.narration_segments_from_snapshot(version.snapshot)
                    if narration_segments is None:
                        return False
                    segments_by_id = {segment.id: segment for segment in narration_segments}
                    cues_by_id = {cue.id: cue for cue in input_plan.cues}
                    person_transforms = self.repository.lineage_records.list_transform_runs(workspace_id, task_id)
                    for clip in person_clips:
                        cue = cues_by_id.get(clip.cue_id)
                        segment = segments_by_id.get(cue.narration_segment_id) if cue and cue.narration_segment_id else None
                        if segment is None:
                            return False
                        person_render = self.repository.person_renders.get_person_render(workspace_id, task_id, clip.person_render_id)
                        if (person_render.status != "ready"
                                or person_render.narration_segment_id != segment.id
                                or not self.person_preview.render_matches_narration(person_render, segment, person_transforms)):
                            return False
            registered = next(
                (artifact for artifact in self.repository.execution_records.list_artifact_records(workspace_id, task_id)
                 if artifact.logical_ref == ref and artifact.kind == "rendered_video"),
                None,
            )
            if registered is None or registered.producer_job_id != transform.job_id:
                return False
            job = self.repository.job_records.get_job_run(workspace_id, registered.producer_job_id)
            if (job.status != "succeeded" or job.task_id != task_id
                    or (render_input_digest is not None and job.kind != "creation_task_montage_render")
                    or job.output_refs != transform.output_refs
                    or job.input_digest != transform.input_digest):
                return False
            if render_input_digest is not None and job.input_digest != render_input_digest:
                return False
            if input_refs is not None and (
                transform.transform_type != "montage_render"
                or transform.input_refs != input_refs
                or registered.input_refs != input_refs
            ):
                return False
            path = self.metadata.artifact_store.resolve_file(ref)
            creation_plan = self.repository.plan_records.get_creation_plan(workspace_id, task.plan_id)
            adopted = self._manual_source_for_render(task, creation_plan, render_context)
            self.metadata.picture_renderer.validate_material_use(workspace_id, input_plan, **adopted)
            published = self._describe_render_artifact(ref, render_context).published
            if published.sha256 != registered.sha256 or published.size_bytes != registered.size_bytes:
                return False
            if not verify_media:
                return True
            media_options = (
                {"scheduler": render_context.scheduler, "grant": render_context.grant,
                 "cancel_event": render_context.cancel_event,
                 "deadline_monotonic": render_context.command_deadline_monotonic}
                if render_context is not None else {}
            )
            audio_expected = True
            if is_silent_source_render(input_plan, creation_plan.source_media):
                # Legacy deliveries may include a silent AAC stream. New video-only
                # grants must validate the absence of audio on every media check.
                resources = (render_context.scheduler.resources._grant_resources(render_context.grant)
                             if render_context is not None else None)
                audio_expected = False if resources and resources.get("video_only") is True else None
            _validate_rendered_media(path, expected_size=canvas_size(str(plan["aspect_ratio"])),
                                     expected_duration_seconds=float(plan["duration_seconds"]),
                                     audio_expected=audio_expected,
                                     duration_requirement=DurationRequirement.for_output(creation_plan, input_plan),
                                     **media_options)
            return True
        except (KeyError, FileNotFoundError, ValueError, OSError):
            return False

    def valid_with_grant(self, workspace_id: str, task_id: str, grant: CpuRenderGrantContext) -> bool:
        valid = self.valid(workspace_id, task_id, render_context=grant)
        if valid:
            task = self.repository.task_records.get_creation_task(workspace_id, task_id)
            version = self.repository.timeline_records.get_timeline_version(workspace_id, task.current_timeline_version_id)
            if 'audio_delivery' not in version.snapshot:
                plan = self.repository.get_creation_task_montage_plan(workspace_id, task_id)
                self.graphic_source_paths(workspace_id, task_id, plan.get("graphic_overlays", []), grant)
        return valid

    def record_usage(self, workspace_id: str, plan, *, task_id: str | None = None,
                     timeline_version_id: str | None = None, artifact_ref: str | None = None,
                     trace: dict[str, object] | None = None) -> None:
        for clip in plan.clips:
            if clip.person_render_id or clip.segment_id is None:
                continue
            self.repository.material_assets.record_segment_usage(
                workspace_id,
                clip.asset_id,
                clip.segment_id,
                plan_id=plan.id,
                clip_id=clip.id,
                task_id=task_id,
                timeline_version_id=timeline_version_id,
            )
            if (hasattr(self.repository, "resource_governance") and task_id
                    and timeline_version_id and artifact_ref):
                asset = self.repository.get_asset(workspace_id, clip.asset_id)
                self.repository.resource_governance.record_material_usage(
                    workspace_id=workspace_id, asset=asset, segment_id=clip.segment_id,
                    stage="render", task_id=task_id, timeline_version_id=timeline_version_id,
                    artifact_ref=artifact_ref, trace=trace,
                )

    def task_or_missing(self, workspace_id: str, task_id: str) -> CreationTask:
        try:
            return self.repository.task_records.get_creation_task(workspace_id, task_id)
        except KeyError as exc:
            raise RenderRejected(status_code=404, detail="creation task not found") from exc

    def current_subtitle_tracks(self, workspace_id, task, *, current_version=None, montage=None):
        try:
            return self.metadata.current_subtitle_tracks(workspace_id, task, current_version=current_version, montage=montage)
        except InvalidMontage as exc:
            raise RenderRejected(status_code=422, detail=str(exc)) from exc

    def subtitle_track_from_montage(self, workspace_id, task, version, montage):
        try:
            return self.metadata.subtitle_track_from_montage(workspace_id, task, version, montage)
        except InvalidMontage as exc:
            raise RenderRejected(status_code=422, detail=str(exc)) from exc

    def graphic_source_paths(self, workspace_id, task_id, overlays, context):
        try:
            return self.metadata.picture_renderer.graphic_source_paths(workspace_id, task_id, overlays, context)
        except PicturePreviewRejected as exc:
            raise RenderRejected(status_code=exc.status_code, detail=exc.detail) from exc

    def render_montage(self, workspace_id, plan, narration_audio_path, *, job_staging_path=None, subtitle_tracks=None, render_context=None, manual_source=None):
        original_requirement = plan.duration_requirement
        task = self.repository.task_records.get_creation_task(workspace_id, plan.task_id)
        plan.duration_requirement = DurationRequirement.for_output(
            self.repository.plan_records.get_creation_plan(workspace_id, task.plan_id), plan).payload()
        try:
            adopted = {"manual_source": manual_source} if manual_source is not None else {}
            return self.metadata.picture_renderer.render_montage(workspace_id, plan, narration_audio_path, job_staging_path=job_staging_path, subtitle_tracks=subtitle_tracks, render_context=render_context, **adopted)
        except PicturePreviewRejected as exc:
            raise RenderRejected(status_code=exc.status_code, detail=exc.detail) from exc
        finally:
            plan.duration_requirement = original_requirement
