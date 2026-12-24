"""One finite subtitle family; publication and the existing joint save keep their owners."""

from app.schemas import CreationTaskExactEditRequest
import re
from app.creation.editing.command_compile import subtitle_text_from_command
from dataclasses import asdict, dataclass, replace
from app.creation.editing.metadata_use_case import EditPreviewRejected, edit_preview_failure, metadata_edit_command
from app.production import TimelineVersionConflict
from app.subtitle_tracks import SubtitleTranslationService
from uuid import uuid4

from app.canvas import canvas_size
from app.creation.contracts import EditCommand, EditIntent, EditProposal, SubtitleTrack, SubtitleCue, TaskEvent
from app.creation.editing.metadata import check_command, make_metadata_proposal
from app.creation.editing.metadata_use_case import (MetadataEditUseCase, MetadataEditResult,
    SubtitleNoChange, SubtitleTargetMissing, normalized_subtitle_text, execution_subtitle_track,
    logical_montage_output_refs, prepare_changed_montage, refresh_montage_review_state,
    LegacyMontageReference, InvalidMontage, default_subtitle_style)
from app.creation.editing.picture import EditConflict
from app.creation.editing.sources import EditSourceVerifier
from app.creation.editing.subtitle_changes import (prepare_subtitle_content_proposal,
    apply_subtitle_content_command, calculate_subtitle_style, prepare_subtitle_style_proposal,
    apply_subtitle_style_command)
from app.creation.editing.subtitles import apply_subtitle_cue, subtitle_display_selection
from app.creation.transactions import clone_subtitle_track, clone_cover_asset
from app.compound_edits import subtitle_review_effects, synchronize_linked_subtitle_cue
from app.subtitle_alignment import apply_aligned_timings, synchronize_translated_subtitles
from app.models import utc_now
from app.montage import creation_task_montage_plan_from_payload, _subtitle_font_and_lines
from app.subtitle_schedule import subtitle_schedule, new_subtitle_gap_intervals
from app.subtitle_tracks import render_srt

SUBTITLE_CONTENT_OPERATIONS = frozenset({'ReplaceSubtitleText', 'SplitSubtitleCue', 'MergeSubtitleCue', 'DeleteSubtitleCue'})


def first_subtitle_rejected(status_code, reason):
    return EditPreviewRejected(status_code, {'error': 'first_subtitle_rejected',
        'reason': reason, 'submission_effect': 'not_submitted'})


def subtitle_translation_rejected(status_code, *, error, reason, impact, repair_action, retryable):
    return EditPreviewRejected(status_code, {'error': error, 'reason': reason, 'impact': impact,
        'repair_action': repair_action, 'retryable': retryable, 'submission_effect': 'not_applied'})


def is_subtitle_edit(operation_type, values):
    return (operation_type in SUBTITLE_CONTENT_OPERATIONS
        or (operation_type == 'ConfigureSubtitleTrack' and values.get('style') is not None
            and values.get('subtitle_display') is None and values.get('target_language') is None)
        or (operation_type == 'UpdateSubtitleCue' and isinstance(values.get('track_id'), str)))


@dataclass(frozen=True)
class PreparedSubtitleEdit:
    task: object
    base: object
    montage: object
    intent: object
    proposal: object
    style_change: object | None = None


class SubtitlePreviewFailed(ValueError):
    def __init__(self, original):
        self.original = original
        super().__init__(str(original))


class SubtitleEditUseCase:
    def __init__(self, repository, montage_edits: MetadataEditUseCase):
        if montage_edits.repository is not repository:
            raise ValueError('字幕编辑必须绑定同一仓储负责人')
        self.repository = repository
        self.montage_edits = montage_edits

    def add_first_cue(self, task, command: EditCommand, *, connection=None, on_publish=None):
        check_command(task, command)
        workspace_id, task_id = command.workspace_id, command.task_id
        base = self.repository.timeline_records.get_timeline_version(workspace_id, command.base_version_id)
        if not isinstance(base.snapshot.get('montage'), dict):
            raise first_subtitle_rejected(409, '当前版本尚无可编辑的时间线')
        montage = creation_task_montage_plan_from_payload(
            self.repository.get_creation_task_montage_plan(workspace_id, task_id))
        plan = self.repository.plan_records.get_creation_plan(workspace_id, task.plan_id)
        source = plan.source_media
        if not source or type(source.get('preserve_audio')) is not bool:
            raise first_subtitle_rejected(409, '请在已确认原片来源的作品中添加首条字幕')
        if source['preserve_audio'] and (montage.audio_timeline is None
                or not any(track.role == 'original' and track.clips for track in montage.audio_timeline.tracks)):
            raise first_subtitle_rejected(409, '当前作品选择保留原声，但未找到原声片段，请先核对时间线')
        if montage.status == 'rendering':
            raise first_subtitle_rejected(409, '正在生成成片，完成后再添加字幕')
        if montage.cues or self.montage_edits.current_subtitle_tracks(
                workspace_id, task, current_version=base, montage=montage):
            raise first_subtitle_rejected(409, '当前版本已有字幕，请使用字幕编辑')
        values = command.values
        start, end = values['start_seconds'], values['end_seconds']
        if not 0 <= start < end <= montage.duration_seconds or round(start * 1000) >= round(end * 1000):
            raise first_subtitle_rejected(422, '字幕区间必须位于作品内，且结束时间晚于开始时间')
        try:
            text, breaks = normalized_subtitle_text(values['text'].strip(), None)
            if not text.strip():
                raise ValueError('请输入字幕文字')
        except ValueError as exc:
            raise first_subtitle_rejected(422, str(exc)) from exc
        cue = SubtitleCue(f'cue_{uuid4().hex}', None, text, start, end, line_breaks=breaks)
        version_id = f'timeline_{uuid4().hex}'
        track = SubtitleTrack(f'subtitle_{uuid4().hex}', workspace_id, task_id, version_id,
            values['language'], None, default_subtitle_style(), [cue], 'timeline', None, None, None, 'valid')
        operation_payload = {**values, 'cue_id': cue.id, 'text': cue.text, 'line_breaks': cue.line_breaks}
        intent, proposal = make_metadata_proposal(
            command, [f'cue:{cue.id}'], '添加首条字幕', operation_payload)
        proposal = replace(proposal, invalidated_refs=logical_montage_output_refs(montage))
        try:
            content = render_srt(execution_subtitle_track(track))
        except ValueError as exc:
            raise first_subtitle_rejected(422, str(exc)) from exc
        reference, transform = self.montage_edits.publish_subtitle_text(
            workspace_id=workspace_id, task_id=task_id, proposal_id=proposal.id,
            kind='subtitle_cue_add', input_refs=[f'timeline:{base.id}'],
            content=content, engine='subtitle-srt/v1', parameters={'language': track.language},
            connection=connection, on_publish=on_publish)
        track = replace(track, artifact_ref=reference, transform_id=transform)
        verifier = EditSourceVerifier(self.repository, identity=command.actor_identity)
        command = verifier.bind_affected(command, montage, montage)
        prepare_changed_montage(montage, message='字幕已保存；生成成片后写入画面。')
        try:
            return self.montage_edits.persist_montage_edit(
                workspace_id=workspace_id, task=task, proposal=proposal, base_version=base,
                updated_plan=montage, operation_type=command.operation_type, operation_payload=operation_payload,
                edited_subtitle_tracks=[track], direct_command=command, direct_intent=intent,
                direct_source_verifier=verifier, result_version_id=version_id, connection=connection,
                on_publish=on_publish)
        except EditConflict as exc:
            if not isinstance(exc.__cause__, TimelineVersionConflict):
                raise
            raise first_subtitle_rejected(409, '时间线已变化，请重新读取当前作品') from exc

    def prepare_preview(self, command: EditCommand, *, connection=None) -> PreparedSubtitleEdit:
        if not is_subtitle_edit(command.operation_type, command.values):
            raise ValueError('提案不是纯字幕编辑')
        task = self.repository.task_records.get_creation_task(command.workspace_id, command.task_id, connection=connection)
        montage = creation_task_montage_plan_from_payload(self.repository.get_creation_task_montage_plan(command.workspace_id, task.id, connection=connection))
        base = self.montage_edits.ensure_montage_base(command.workspace_id, task, montage, source=command.source, connection=connection)
        task = self.repository.task_records.get_creation_task(command.workspace_id, task.id, connection=connection)
        command_base = command.base_version_id if command.base_version_id is not None else base.id
        command = replace(command, base_version_id=command_base, values={**command.values, 'base_version_id': command_base})
        tracks = self.montage_edits.current_subtitle_tracks(command.workspace_id, task, current_version=base, montage=montage, connection=connection)
        style_change = None
        if command.operation_type in SUBTITLE_CONTENT_OPERATIONS:
            change, intent, proposal = prepare_subtitle_content_proposal(task, montage, tracks, command,
                output_refs=logical_montage_output_refs(montage))
            if command.operation_type == 'ReplaceSubtitleText':
                render_srt(execution_subtitle_track(change.changed_tracks[0]))
            else:
                for track in change.changed_tracks:
                    if track.cues:
                        render_srt(execution_subtitle_track(track))
        elif command.operation_type == 'ConfigureSubtitleTrack':
            style_change = calculate_subtitle_style(tracks, command.values['style'], montage.duration_seconds,
                validate_layout=lambda text, style: _subtitle_font_and_lines(text, style, size=canvas_size(montage.aspect_ratio)))
            intent, proposal = prepare_subtitle_style_proposal(task, command, style_change,
                output_refs=logical_montage_output_refs(montage))
        else:
            check_command(task, command)
            intent, proposal = self._prepare_cue(task, montage, base, tracks, command)
        return PreparedSubtitleEdit(task, base, montage, intent, proposal, style_change)

    def save_preview(self, prepared: PreparedSubtitleEdit, *, connection=None):
        if prepared.proposal.operation['operation_type'] == 'UpdateSubtitleCue':
            # This original exact-cue inlet registers intent then proposal separately.
            intent = self.repository.edit_records.create_edit_intent(prepared.intent, source=prepared.intent.constraints.get('request_source'), connection=connection)
            proposal = self.repository.edit_records.create_edit_proposal(prepared.proposal, connection=connection)
            return intent, proposal
        return self.repository.edit_adoption.save_clip_preview_proposal(prepared.intent, prepared.proposal,
            expected_version_id=prepared.base.id, connection=connection)

    def _binding(self, command, proposal_id, *, connection=None):
        task = self.repository.task_records.get_creation_task(command.workspace_id, command.task_id, connection=connection)
        check_command(task, EditCommand(command.workspace_id, command.task_id, command.actor_identity,
            task.current_timeline_version_id, 'Subtitle', {}))
        proposal = self.repository.edit_records.get_edit_proposal(command.workspace_id, proposal_id, connection=connection)
        if proposal.task_id != command.task_id:
            raise KeyError(proposal_id)
        operation, payload = proposal.operation.get('operation_type'), proposal.operation.get('payload')
        if not isinstance(payload, dict) or not is_subtitle_edit(operation, payload):
            raise EditConflict('提案不是纯字幕编辑')
        if operation != command.operation_type or payload != command.values:
            raise EditConflict('原字幕提案输入已变化')
        source = self.repository.edit_records.get_edit_intent(command.workspace_id, proposal.intent_id, connection=connection).constraints.get('request_source')
        if source != command.source:
            raise EditConflict('原提案来源已变化')
        member = command.actor_identity.get('user_id') or command.actor_identity['member_id']
        if source is not None and source['member_id'] != member:
            raise PermissionError('提案不属于当前请求成员')
        return task, proposal

    def confirm_legacy(self, task, proposal, *, translation_provider, connection=None, on_publish=None):
        workspace_id, task_id = task.workspace_id, task.id
        operation_type = proposal.operation.get('operation_type')
        operation_payload = proposal.operation.get('payload')
        if operation_type == 'AlignSubtitleTiming' and isinstance(operation_payload, dict):
            if task.current_timeline_version_id != operation_payload['base_version_id']:
                raise EditPreviewRejected(status_code=409, detail='时间线已变化，请重新校准字幕')
            montage = creation_task_montage_plan_from_payload(self.repository.get_creation_task_montage_plan(workspace_id, task_id, connection=connection))
            base = self.repository.timeline_records.get_timeline_version(workspace_id, task.current_timeline_version_id, connection=connection)
            tracks = self.montage_edits.current_subtitle_tracks(workspace_id, task, current_version=base, montage=montage, connection=connection)
            track = next((item for item in tracks if item.id == operation_payload['track_id']), None)
            if track is None:
                raise EditPreviewRejected(status_code=409, detail='字幕轨已变化，请重新校准')
            changed = apply_aligned_timings(track, operation_payload['timings'], montage.duration_seconds)
            changed_tracks = synchronize_translated_subtitles(tracks, changed, montage.duration_seconds) if operation_payload.get('include_translation') else [changed if item.id == track.id else item for item in tracks]
            prepare_changed_montage(montage, message='字幕时间已校准，可重新渲染；撤销恢复原时间。')
            return self._persist_legacy_montage(workspace_id=workspace_id, task=task, proposal=proposal, base_version=base, updated_plan=montage, operation_type='AlignSubtitleTiming', operation_payload=operation_payload, edited_subtitle_tracks=changed_tracks, connection=connection, on_publish=on_publish)
        if operation_type == 'ConfigureSubtitleTrack' and isinstance(operation_payload, dict) and ('subtitle_display' in operation_payload):
            if task.current_timeline_version_id != operation_payload.get('base_version_id'):
                raise EditPreviewRejected(status_code=409, detail='creation task edit proposal is stale')
            base_version = self.repository.timeline_records.get_timeline_version(workspace_id, task.current_timeline_version_id, connection=connection)
            montage = creation_task_montage_plan_from_payload(self.repository.get_creation_task_montage_plan(workspace_id, task.id, connection=connection))
            tracks = self.montage_edits.current_subtitle_tracks(workspace_id, task, current_version=base_version, montage=montage, connection=connection)
            selection = subtitle_display_selection(tracks, operation_payload['subtitle_display'])
            version_id = f'timeline_{uuid4().hex}'
            updated_tracks = [clone_subtitle_track(track, timeline_version_id=version_id, style={**track.style, 'enabled': selection[track.id]}) for track in tracks]
            cover = self.montage_edits.cover_asset_for_version(workspace_id, task.id, base_version)
            prepare_changed_montage(montage, message='字幕显示已更新，请重新渲染成片。')
            try:
                return self.montage_edits.persist_subtitle_edit(workspace_id=workspace_id, task=task, proposal=proposal, base_version=base_version, result_version_id=version_id, operation_type=operation_type, operation_payload=operation_payload, subtitle_tracks=updated_tracks, cover_asset=clone_cover_asset(cover, timeline_version_id=version_id) if cover else None, updated_plan=montage, connection=connection)
            except ValueError as exc:
                raise EditPreviewRejected(status_code=409, detail=str(exc)) from exc
        if operation_type == 'ConfigureSubtitleTrack' and isinstance(operation_payload, dict):
            source_track_id = operation_payload.get('source_track_id')
            base_version_id = operation_payload.get('base_version_id')
            if not isinstance(source_track_id, str) or not source_track_id or (not isinstance(base_version_id, str)) or (not base_version_id) or (operation_payload.get('target_language') != 'en-US'):
                raise EditPreviewRejected(status_code=409, detail='invalid subtitle track configuration')
            if task.current_timeline_version_id != base_version_id:
                raise EditPreviewRejected(status_code=409, detail='creation task edit proposal is stale')
            base_version = self.repository.timeline_records.get_timeline_version(workspace_id, base_version_id, connection=connection)
            try:
                montage = creation_task_montage_plan_from_payload(self.repository.get_creation_task_montage_plan(workspace_id, task.id, connection=connection))
            except KeyError as exc:
                raise EditPreviewRejected(status_code=409, detail='subtitle edit base no longer exists') from exc
            current_tracks = self.montage_edits.current_subtitle_tracks(workspace_id, task, current_version=base_version, montage=montage, connection=connection)
            source = next((track for track in current_tracks if track.id == source_track_id), None)
            if source is None or source.language != 'zh-CN' or source.status != 'valid':
                raise EditPreviewRejected(status_code=409, detail='subtitle source track has changed')
            result_version_id = f'timeline_{uuid4().hex}'
            service = SubtitleTranslationService(translation_provider(workspace_id, observed=False))
            execution = service.translate_zh_to_en(execution_subtitle_track(source), translated_track_id=f'subtitle_{result_version_id}_en-us', timeline_version_id=result_version_id)
            self.repository.execution_records.append_task_event(TaskEvent(id=f'event_{execution.execution_id}', workspace_id=workspace_id, task_id=task.id, job_id=None, event_type='subtitle_translation_returned', payload={'proposal_id': proposal.id, 'source_track_id': source.id, 'provider_name': execution.provider_name, 'model_id': execution.model_id, 'status': execution.status, 'failure_code': execution.failure_code, 'failure_reason': execution.failure_reason, 'impact': execution.impact, 'repair_action': execution.repair_action, 'retryable': execution.retryable}), connection=connection)
            if execution.status != 'succeeded' or execution.translated_track is None:
                raise subtitle_translation_rejected(503,
                    error=execution.failure_code or 'subtitle_translation_failed',
                    reason=execution.failure_reason or '英文字幕没有生成可信结果。',
                    impact=execution.impact or '中文字幕和当前成片保持不变。',
                    repair_action=execution.repair_action or '检查文字模型后重试。',
                    retryable=bool(execution.retryable))
            try:
                english_ref, transform_id = self.montage_edits.publish_subtitle_text(workspace_id=workspace_id, task_id=task.id, proposal_id=proposal.id, kind='subtitle_translation', input_refs=[source.artifact_ref or f'subtitle-track:{source.id}'], content=render_srt(execution.translated_track), engine=f'{execution.provider_name}:{execution.model_id}', parameters={'prompt_schema_version': execution.prompt_schema_version, 'provider_execution_id': execution.provider_execution_id, 'source_track_id': source.id, 'target_language': 'en-US'}, connection=connection, on_publish=on_publish)
            except (OSError, ValueError) as exc:
                raise subtitle_translation_rejected(503, error='subtitle_artifact_failed',
                    reason='英文字幕已返回，但未能保存为可信字幕产物。', impact='当前时间线和成片保持不变。',
                    repair_action=str(exc), retryable=True) from exc
            translated = execution.translated_track
            english_track = SubtitleTrack(id=translated.id, workspace_id=workspace_id, task_id=task.id, timeline_version_id=result_version_id, language='en-US', source_language='zh-CN', style=asdict(translated.style), cues=[SubtitleCue(id=cue.id, source_cue_id=cue.source_cue_id, text=cue.text, start_seconds=cue.start_seconds, end_seconds=cue.end_seconds, speaker=cue.speaker, line_breaks=list(cue.line_breaks), emphasis=list(cue.emphasis)) for cue in translated.cues], generation_method='translation', model_id=execution.model_id, artifact_ref=english_ref, transform_id=transform_id, status='valid')
            chinese_track = clone_subtitle_track(source, timeline_version_id=result_version_id, track_id=f'subtitle_{result_version_id}_zh-cn')
            current_cover = self.montage_edits.cover_asset_for_version(workspace_id, task.id, base_version)
            carried_cover = clone_cover_asset(current_cover, timeline_version_id=result_version_id) if current_cover is not None else None
            montage, _ = prepare_changed_montage(montage, message='中英字幕已生成并保持原时间轴；请重新渲染以写入成片。')
            try:
                return self.montage_edits.persist_subtitle_edit(workspace_id=workspace_id, task=task, proposal=proposal, base_version=base_version, result_version_id=result_version_id, operation_type='ConfigureSubtitleTrack', operation_payload=dict(operation_payload), subtitle_tracks=[chinese_track, english_track], cover_asset=carried_cover, updated_plan=montage, connection=connection)
            except ValueError as exc:
                raise EditPreviewRejected(status_code=409, detail=str(exc)) from exc
        if operation_type == 'UpdateSubtitleCue' and isinstance(operation_payload, dict):
            cue_id = operation_payload.get('cue_id')
            text = operation_payload.get('text')
            expected_text = operation_payload.get('expected_text')
            base_version_id = operation_payload.get('base_version_id')
            if any((not isinstance(value, str) or not value for value in (cue_id, text, expected_text, base_version_id))):
                raise EditPreviewRejected(status_code=409, detail='invalid subtitle edit operation')
            if task.current_timeline_version_id != base_version_id:
                raise EditPreviewRejected(status_code=409, detail='creation task edit proposal is stale')
            base_version = self.repository.timeline_records.get_timeline_version(workspace_id, base_version_id, connection=connection)
            try:
                montage = creation_task_montage_plan_from_payload(self.repository.get_creation_task_montage_plan(workspace_id, task.id, connection=connection))
                cue = next((item for item in montage.cues if item.id == cue_id))
            except (KeyError, StopIteration) as exc:
                raise EditPreviewRejected(status_code=409, detail='subtitle edit base no longer exists') from exc
            if cue.text != expected_text:
                raise EditPreviewRejected(status_code=409, detail='subtitle edit target has changed')
            cue.text = text
            refresh_montage_review_state(montage)
            montage, _ = prepare_changed_montage(montage, message='字幕已修改；配音和镜头保持不变，可以重新渲染。')
            narration_segments = self.repository.narration_records.list_narration_segments(workspace_id, task.id, task.confirmed_script_id) if task.confirmed_script_id else []
            return self._persist_legacy_montage(workspace_id=workspace_id, task=task, proposal=proposal, base_version=base_version, updated_plan=montage, operation_type='UpdateSubtitleCue', operation_payload=dict(operation_payload), narration_segments=narration_segments,
                connection=connection, on_publish=on_publish)
        raise EditPreviewRejected(status_code=409, detail='unsupported legacy subtitle confirmation operation')

    def _persist_legacy_montage(self, *, workspace_id, task, proposal, base_version,
            updated_plan, operation_type, operation_payload, edited_subtitle_tracks=None,
            narration_segments=None, connection=None, on_publish=None):
        try:
            return self.montage_edits.persist_montage_edit(workspace_id=workspace_id, task=task,
                proposal=proposal, base_version=base_version, updated_plan=updated_plan,
                operation_type=operation_type, operation_payload=operation_payload,
                edited_subtitle_tracks=edited_subtitle_tracks, narration_segments=narration_segments,
                connection=connection, on_publish=on_publish)
        except (LegacyMontageReference, InvalidMontage):
            raise
        except PermissionError as exc:
            raise EditPreviewRejected(status_code=403, detail=str(exc)) from exc
        except (ValueError, OSError) as exc:
            raise EditPreviewRejected(status_code=409, detail=str(exc)) from exc

    def read_result(self, command: EditCommand, proposal_id):
        task, proposal = self._binding(command, proposal_id)
        operations = [item for item in self.repository.edit_records.list_edit_operations(command.workspace_id, task.id)
            if item.proposal_id == proposal.id]
        if not operations:
            return None
        operation = operations[0]
        version = self.repository.timeline_records.get_timeline_version(command.workspace_id, operation.result_version_id)
        montage = creation_task_montage_plan_from_payload(version.snapshot['montage'])
        return MetadataEditResult(operation, montage, task, None)

    def confirm(self, command: EditCommand, proposal_id, *, connection=None, on_publish=None):
        task, proposal = self._binding(command, proposal_id, connection=connection)
        if proposal.status != 'proposed':
            raise EditConflict('creation task edit proposal is not confirmable')
        operation_type, operation_payload = proposal.operation['operation_type'], proposal.operation['payload']
        if operation_type == 'UpdateSubtitleCue':
            if any(not isinstance(operation_payload.get(key), str) or not operation_payload.get(key)
                    for key in ('cue_id', 'text', 'expected_text', 'base_version_id')):
                raise EditConflict('invalid subtitle edit operation')
        if task.current_timeline_version_id != operation_payload.get('base_version_id'):
            message = ('字幕版本已变化，请重新预览样式' if operation_type == 'ConfigureSubtitleTrack'
                else 'creation task edit proposal is stale' if operation_type == 'UpdateSubtitleCue'
                else '字幕版本已变化，请重新预览修改')
            raise EditConflict(message)
        if command.source is not None:
            EditSourceVerifier(self.repository, identity=command.actor_identity).verify(command, connection)
        check_command(task, command)
        base = self.repository.timeline_records.get_timeline_version(command.workspace_id, task.current_timeline_version_id, connection=connection)
        montage = creation_task_montage_plan_from_payload(self.repository.get_creation_task_montage_plan(command.workspace_id, task.id, connection=connection))
        tracks = self.montage_edits.current_subtitle_tracks(command.workspace_id, task, current_version=base, montage=montage, connection=connection)
        version_id = f'timeline_{uuid4().hex}'
        if operation_type in SUBTITLE_CONTENT_OPERATIONS:
            montage, content = apply_subtitle_content_command(task, montage, tracks, command)
            changed_tracks, changes = content.changed_tracks, content.text_changes
            published_tracks = []
            for changed in changed_tracks:
                original = next(item for item in tracks if item.id == changed.id)
                if changed.cues:
                    subtitle_ref, transform_id = self.montage_edits.publish_subtitle_text(workspace_id=command.workspace_id,
                        task_id=task.id, proposal_id=proposal.id, kind='subtitle_text_edit',
                        input_refs=[original.artifact_ref or f'subtitle-track:{original.id}'],
                        content=render_srt(execution_subtitle_track(changed)), engine='local-subtitle-edit/v1',
                        parameters={'track_id': original.id, 'changes': changes}, connection=connection, on_publish=on_publish)
                    published_tracks.append(clone_subtitle_track(changed, timeline_version_id=version_id,
                        artifact_ref=subtitle_ref, transform_id=transform_id))
            retained = [clone_subtitle_track(other, timeline_version_id=version_id) for other in content.retained_tracks]
            updated_tracks = published_tracks + retained
            message = '字幕修改已保存，配音未改；请重新渲染。'
        elif operation_type == 'ConfigureSubtitleTrack':
            calculated = apply_subtitle_style_command(task, tracks, command)
            updated_tracks = [clone_subtitle_track(track, timeline_version_id=version_id) for track in calculated]
            message = '字幕样式已保存；重新渲染后写入成片。'
        else:
            montage, updated_tracks = self._apply_cue(command, task, proposal, montage, tracks, version_id,
                connection=connection, on_publish=on_publish)
            message = '字幕已修改；请重新渲染以写入成片。'
        cover = self.montage_edits.cover_asset_for_version(command.workspace_id, task.id, base, connection=connection)
        prepare_changed_montage(montage, message=message)
        return self.montage_edits.persist_subtitle_edit(workspace_id=command.workspace_id, task=task, proposal=proposal,
            base_version=base, result_version_id=version_id, operation_type=operation_type,
            operation_payload=operation_payload, subtitle_tracks=updated_tracks,
            cover_asset=clone_cover_asset(cover, timeline_version_id=version_id) if cover else None, updated_plan=montage, connection=connection)

    def apply(self, command: EditCommand, *, connection=None, on_publish=None):
        try:
            prepared = self.prepare_preview(command, connection=connection)
            _intent, proposal = self.save_preview(prepared, connection=connection)
        except (PermissionError, EditConflict, SubtitleTargetMissing):
            raise
        except (ValueError, OSError) as exc:
            raise SubtitlePreviewFailed(exc) from exc
        payload = proposal.operation['payload']
        return self.confirm(replace(command, base_version_id=payload['base_version_id'], values=payload), proposal.id,
            connection=connection, on_publish=on_publish)

    def _prepare_cue(self, task, montage, base_version, tracks, command):
        values = command.values
        if not values.get('cue_id'):
            raise ValueError("subtitle edit requires cue_id")
        track = next(
            (
                item
                for item in tracks
                if (values.get('track_id') is None or item.id == values.get('track_id'))
                and any(cue.id == values.get('cue_id') for cue in item.cues)
            ),
            None,
        )
        if track is None:
            raise SubtitleTargetMissing("subtitle track or cue not found")
        cue = next(cue for cue in track.cues if cue.id == values.get('cue_id'))
        if track.language == "en-US" and values.get('style') is not None and values.get('style') != track.style:
            raise ValueError("双语字幕共用样式，请在中文轨调整；英文轨支持文字、断行和强调词。")
        confirm_review = values.get('confirm_review', False)
        if confirm_review:
            if values.get('text', cue.text) != cue.text or any(values.get(key) is not None for key in
                    ('start_seconds', 'end_seconds', 'line_breaks', 'emphasis', 'style')):
                raise ValueError('核对时会保留原文。要修改字幕，请单独保存修改。')
            normalized_text, normalized_line_breaks = cue.text, cue.line_breaks
        else:
            normalized_text, normalized_line_breaks = normalized_subtitle_text(
                values.get('text') if values.get('text') is not None else cue.text,
                values.get('line_breaks') if values.get('line_breaks') is not None else (cue.line_breaks if values.get('text') is None or values.get('text') == cue.text else None),
            )
        start = values.get('start_seconds') if values.get('start_seconds') is not None else cue.start_seconds
        end = values.get('end_seconds') if values.get('end_seconds') is not None else cue.end_seconds
        candidate = replace(cue, text=normalized_text, start_seconds=start, end_seconds=end)
        style = {**track.style, **(values.get('style') or {})}
        candidate_track = replace(track, style=style, cues=[candidate if item.id == cue.id else item for item in track.cues])
        try:
            subtitle_schedule([replace(candidate_track, status="valid", style={**style, "enabled": True})],
                              montage.duration_seconds)
            changed_tracks = synchronize_linked_subtitle_cue(tracks, track, candidate_track, cue.id, montage.duration_seconds,
                                                            confirm_review=confirm_review)
        except ValueError as exc:
            raise EditPreviewRejected(422, {'error': 'subtitle_cue_rejected',
                'reason': str(exc), 'submission_effect': 'not_submitted'}) from exc
        changed = (
            start != cue.start_seconds or end != cue.end_seconds
            or
            normalized_text != cue.text
            or normalized_line_breaks != cue.line_breaks
            or values.get('emphasis') is not None
            or style != track.style
        )
        if not changed and not confirm_review:
            raise SubtitleNoChange(True)
        summary = "确认这句英文无误，保留原文。" if confirm_review else "修改所选字幕，配音和镜头保持不变。"
        target_refs = [f"subtitle-cue:{track.id}:{cue.id}"]
        operation_payload = {
            "track_id": track.id,
            "cue_id": cue.id,
            "text": normalized_text,
            "start_seconds": start,
            "end_seconds": end,
            "line_breaks": normalized_line_breaks,
            "emphasis": values.get('emphasis') if values.get('emphasis') is not None else cue.emphasis,
            "style": style,
            "expected_text": cue.text,
            "base_version_id": base_version.id,
        }
        preview = {
            "before": {"ref": target_refs[0], "label": "当前字幕", "detail": f"{cue.start_seconds:.2f}–{cue.end_seconds:.2f} 秒 · {cue.text}"},
            "after": {"ref": target_refs[0], "label": "修改后字幕", "detail": f"{start:.2f}–{end:.2f} 秒 · {normalized_text}"},
        }
        positions = {"top": "顶部", "middle": "居中", "bottom": "底部"}
        before = track.style.get("position", "bottom")
        after = style.get("position", "bottom")
        if before != after and before in positions and after in positions:
            preview["before"]["detail"] = f"{positions[before]} · {preview['before']['detail']}"
            preview["after"]["detail"] = f"{positions[after]} · {preview['after']['detail']}"
        if confirm_review:
            operation_payload['confirm_review'] = True
            preview['before']['label'] = '待核对'
            preview['after']['label'] = '已核对'
        effects = ['保存后请重新生成成片。']
        effects.extend(
            f"{'中文' if before.language == 'zh-CN' else '英文'}字幕新增无字幕时段：{start:.2f}–{end:.2f} 秒。"
            for before in tracks for after in changed_tracks if before.id == after.id
            for start, end in new_subtitle_gap_intervals(before, after, montage.duration_seconds)
        )
        effects.extend(subtitle_review_effects(tracks, changed_tracks))
        now = utc_now()
        intent = EditIntent(id=f'intent_{uuid4().hex}', workspace_id=command.workspace_id, task_id=task.id,
            raw_command=f'精确操作：{summary}', context_stage='review' if task.stage == 'review' else 'montage',
            selected_object_refs=target_refs, playhead_ms=None, intent_type='exact_subtitle_cover_edit',
            scope={'kind': 'UpdateSubtitleCue'}, constraints={'preserve_narration': True, 'preserve_clips': True,
                **({'request_source': command.source} if command.source is not None else {})},
            confidence=1.0, status='interpreted', created_at=now)
        proposal = EditProposal(id=f'proposal_{uuid4().hex}', workspace_id=command.workspace_id, task_id=task.id,
            intent_id=intent.id, summary=summary, target_refs=target_refs,
            operation={'operation_type': 'UpdateSubtitleCue', 'payload': operation_payload},
            invalidated_refs=logical_montage_output_refs(montage), preview=preview, external_effects=effects,
            created_at=now, updated_at=now)
        return intent, proposal

    def _apply_cue(self, command, task, proposal, montage, current_tracks, result_version_id, *, connection=None, on_publish=None):
        operation_payload = command.values
        operation_payload['track_id']
        cue_id, text = operation_payload['cue_id'], operation_payload['text']
        track, updated_track, linked_tracks = apply_subtitle_cue(current_tracks, operation_payload, montage.duration_seconds)
        if operation_payload.get('confirm_review'):
            return montage, [clone_subtitle_track(item, timeline_version_id=result_version_id) for item in linked_tracks]
        cue = next(item for item in track.cues if item.id == cue_id)
        updated_cues, updated_style = updated_track.cues, updated_track.style
        provisional = clone_subtitle_track(track, timeline_version_id=result_version_id,
            cues=updated_cues, style=dict(updated_style))
        subtitle_ref, transform_id = self.montage_edits.publish_subtitle_text(workspace_id=command.workspace_id,
            task_id=task.id, proposal_id=proposal.id, kind='subtitle_cue_update',
            input_refs=[track.artifact_ref or f'subtitle-track:{track.id}'],
            content=render_srt(execution_subtitle_track(provisional)), engine='subtitle-srt/v1',
            parameters={'track_id': track.id, 'cue_id': cue.id}, connection=connection, on_publish=on_publish)
        changed_track = clone_subtitle_track(track, timeline_version_id=result_version_id,
            cues=updated_cues, style=dict(updated_style), artifact_ref=subtitle_ref, transform_id=transform_id)
        retained = []
        previous_tracks = {item.id: item for item in current_tracks}
        for item in linked_tracks:
            if item.id == track.id:
                continue
            previous = previous_tracks[item.id]
            if item.artifact_ref is None and item.cues != previous.cues:
                linked_ref, linked_transform_id = self.montage_edits.publish_subtitle_text(workspace_id=command.workspace_id,
                    task_id=task.id, proposal_id=proposal.id, kind='subtitle_linked_timing_update',
                    input_refs=[previous.artifact_ref or f'subtitle-track:{previous.id}'],
                    content=render_srt(execution_subtitle_track(item)), engine='subtitle-srt/v1',
                    parameters={'track_id': item.id, 'source_track_id': track.id, 'cue_id': cue.id},
                    connection=connection, on_publish=on_publish)
                retained.append(clone_subtitle_track(item, timeline_version_id=result_version_id,
                    artifact_ref=linked_ref, transform_id=linked_transform_id))
            else:
                retained.append(clone_subtitle_track(item, timeline_version_id=result_version_id))
        if track.source_language is None:
            montage_cue = next((item for item in montage.cues if item.id == cue.id), None)
            if montage_cue is not None:
                montage_cue.text = str(text)
        return montage, [changed_track, *retained]


    def legacy_description(self, task, montage, base_version, tracks, payload, translation_provider):
        if payload.operation_type == 'ConfigureSubtitleTrack' and payload.subtitle_display is not None:
            selection = preview_subtitle_display_selection(tracks, payload.subtitle_display)
            if all((track.style.get('enabled', True) == selection[track.id] for track in tracks)):
                raise EditPreviewRejected(status_code=409, detail='字幕显示设置没有变化')
            labels = {'none': '不显示字幕', 'zh': '仅中文字幕', 'en': '仅英文字幕', 'zh-en': '中英双语字幕'}
            summary = f'成片改为{labels[payload.subtitle_display]}，保留字幕文字与时轴。'
            target_refs = [f'subtitle-track:{track.id}' for track in tracks]
            operation_payload = {'subtitle_display': payload.subtitle_display, 'base_version_id': base_version.id}
            preview = {'before': {'ref': f'timeline:{base_version.id}', 'label': '当前显示', 'detail': '、'.join((track.language for track in tracks if track.style.get('enabled', True))) or '无字幕'}, 'after': {'ref': f'subtitle-display:{payload.subtitle_display}', 'label': '修改后', 'detail': labels[payload.subtitle_display]}}
            effects = ['只修改字幕显示；不调用模型。关闭全部字幕后仍保留可下载的字幕文件。']
        elif payload.operation_type == 'ConfigureSubtitleTrack':
            source = next((track for track in tracks if track.language == 'zh-CN'), None)
            if source is None:
                raise subtitle_translation_rejected(409, error='subtitle_source_missing', reason='当前时间线没有可用的中文字幕轨。', impact='没有调用文字模型，当前成片保持不变。', repair_action='先生成带中文字幕的成片，再启用双语字幕。', retryable=True)
            if any((track.language == 'en-US' and track.status == 'valid' for track in tracks)):
                raise subtitle_translation_rejected(409, error='edit_no_change', reason='当前时间线已经启用中英双语字幕。', impact='没有创建新的时间线版本。', repair_action='可直接编辑具体字幕，或先撤销到上一版本。', retryable=False)
            provider = translation_provider(task.workspace_id, observed=True)
            if not provider.ready:
                raise subtitle_translation_rejected(409, error='subtitle_translation_unavailable', reason='文字模型翻译能力不可用。', impact='未生成英文字幕，中文字幕和成片保持不变。', repair_action=provider.message, retryable=True)
            summary = '把当前中文字幕逐条翻译为英文，保持原时间轴，并启用中英双语字幕。'
            target_refs = [f'subtitle-track:{source.id}']
            operation_payload = {'source_track_id': source.id, 'target_language': 'en-US', 'base_version_id': base_version.id}
            preview = {'before': {'ref': target_refs[0], 'label': '中文字幕', 'detail': f'{len(source.cues)} 条'}, 'after': {'ref': 'subtitle-track:en-US', 'label': '中英双语字幕', 'detail': '逐条对齐原时间轴，确认后调用一次文字模型'}}
            effects = ['确认后调用一次当前已配置文字模型；不会改写字幕时间轴。']
        elif payload.operation_type == 'UpdateSubtitleCue' and payload.track_id is None:
            if not payload.cue_id:
                raise EditPreviewRejected(status_code=422, detail='subtitle edit requires cue_id')
            track = next((item for item in tracks if (payload.track_id is None or item.id == payload.track_id) and any((cue.id == payload.cue_id for cue in item.cues))), None)
            if track is None:
                raise EditPreviewRejected(status_code=404, detail='subtitle track or cue not found')
            cue = next((cue for cue in track.cues if cue.id == payload.cue_id))
            if track.language == 'en-US' and payload.style is not None and (payload.style != track.style):
                raise EditPreviewRejected(status_code=422, detail='双语字幕共用样式，请在中文轨调整；英文轨支持文字、断行和强调词。')
            normalized_text, normalized_line_breaks = preview_subtitle_text(payload.text if payload.text is not None else cue.text, payload.line_breaks if payload.line_breaks is not None else cue.line_breaks if payload.text is None or payload.text == cue.text else None)
            start = payload.start_seconds if payload.start_seconds is not None else cue.start_seconds
            end = payload.end_seconds if payload.end_seconds is not None else cue.end_seconds
            candidate = replace(cue, text=normalized_text, start_seconds=start, end_seconds=end)
            candidate_track = replace(track, cues=[candidate if item.id == cue.id else item for item in track.cues])
            try:
                subtitle_schedule([replace(track, status='valid', style={**track.style, 'enabled': True}, cues=[candidate if item.id == cue.id else item for item in track.cues])], montage.duration_seconds)
                changed_tracks = synchronize_linked_subtitle_cue(tracks, track, candidate_track, cue.id, montage.duration_seconds)
            except ValueError as exc:
                raise EditPreviewRejected(status_code=422, detail=str(exc)) from exc
            changed = start != cue.start_seconds or end != cue.end_seconds or normalized_text != cue.text or (normalized_line_breaks != cue.line_breaks) or (payload.emphasis is not None) or (payload.style is not None)
            if not changed:
                raise edit_preview_failure(status_code=409, error='edit_no_change', reason='字幕文字、时轴和样式没有变化。', impact='没有创建新的时间线版本。', repair_action='修改文字、断行、强调词或字幕样式后再预览。', retryable=False)
            summary = '修改所选字幕，配音和镜头保持不变。'
            target_refs = [f'subtitle-cue:{track.id}:{cue.id}']
            operation_payload = {'track_id': track.id, 'cue_id': cue.id, 'text': normalized_text, 'start_seconds': start, 'end_seconds': end, 'line_breaks': normalized_line_breaks, 'emphasis': payload.emphasis if payload.emphasis is not None else cue.emphasis, 'style': payload.style if payload.style is not None else track.style, 'expected_text': cue.text, 'base_version_id': base_version.id}
            preview = {'before': {'ref': target_refs[0], 'label': '当前字幕', 'detail': f'{cue.start_seconds:.2f}–{cue.end_seconds:.2f} 秒 · {cue.text}'}, 'after': {'ref': target_refs[0], 'label': '修改后字幕', 'detail': f'{start:.2f}–{end:.2f} 秒 · {normalized_text}'}}
            effects = ['保存后请重新生成成片。']
            effects.extend((f"{('中文' if before.language == 'zh-CN' else '英文')}字幕新增无字幕时段：{start:.2f}–{end:.2f} 秒。" for before in tracks for after in changed_tracks if before.id == after.id for start, end in new_subtitle_gap_intervals(before, after, montage.duration_seconds)))
            effects.extend(subtitle_review_effects(tracks, changed_tracks))
        return (summary, target_refs, operation_payload, preview, effects)


    def preview(self, workspace_id, task_id, payload, *, identity, source, draft_only, execution):
        values = subtitle_values(payload)
        task = self.montage_edits.task_or_missing(workspace_id, task_id)
        command = metadata_edit_command(task, identity, payload.operation_type, {'base_version_id': task.current_timeline_version_id, **values}, source=source)
        case = self
        try:
            prepared = case.prepare_preview(command)
            if prepared.style_change is not None:
                changed = prepared.style_change
                records = []
                if not draft_only:
                    records = [self.montage_edits.picture_renderer.publish_picture(workspace_id, prepared.task, prepared.base, prepared.montage, captions, kind='subtitle_style_preview', parameters={'side': side, 'style': changed.patch}, execution=execution) for side, captions in (('before', changed.original_tracks), ('after', changed.changed_tracks))]
                proposal = replace(prepared.proposal, preview={**prepared.proposal.preview, **{side: {'ref': record.logical_ref, 'label': label, 'detail': '当前成片的字幕样式预览；文字、声音和镜头保持不变。', 'video_url': f'/api/creation-tasks/{task_id}/visual/artifacts/{record.id}'} for side, label, record in zip(('before', 'after'), ('当前样式', '修改后样式'), records)}})
                prepared = replace(prepared, proposal=proposal)
            intent, proposal = case.save_preview(prepared)
        except SubtitleNoChange as exc:
            raise edit_preview_failure(**exc.details) from exc
        except SubtitleTargetMissing as exc:
            raise EditPreviewRejected(status_code=404, detail=exc.args[0]) from exc
        except PermissionError as exc:
            raise EditPreviewRejected(status_code=403, detail=str(exc)) from exc
        except (EditConflict, TimelineVersionConflict) as exc:
            raise EditPreviewRejected(status_code=409, detail=str(exc)) from exc
        except (ValueError, OSError) as exc:
            raise EditPreviewRejected(status_code=422, detail=str(exc)) from exc
        return (intent, proposal)


    def command_cue(self, task, payload, selected_ref, command, *, identity, request_source, draft_only, execution, actor):
        workspace_id, _unused_task_id = (task.workspace_id, task.id)
        if payload.context_stage not in {'montage', 'review', 'subtitle_cover'}:
            raise edit_preview_failure(status_code=409, error='edit_scope_unavailable', reason='当前步骤不能修改字幕。', impact='任务内容没有发生变化。', repair_action='进入视频剪辑或检查成片后选择一条字幕。', retryable=True)
        shift = re.fullmatch('(?:把)?(?:这条|这句|当前)?字幕(?:整体)?(?:向前|往前|提前|向后|往后|延后|推迟)\\s*(\\d+(?:\\.\\d+)?)\\s*(毫秒|秒)[。！]?', command)
        if shift:
            montage = creation_task_montage_plan_from_payload(self.repository.get_creation_task_montage_plan(workspace_id, task.id))
            tracks = self.montage_edits.current_subtitle_tracks(workspace_id, task, montage=montage)
            track_ref = next((ref.removeprefix('subtitle-track:') for ref in payload.selected_object_refs if ref.startswith('subtitle-track:')), None)
            candidates = [(track, cue) for track in tracks if track_ref is None or track.id == track_ref for cue in track.cues if selected_ref == f'cue:{cue.id}']
            if len(candidates) != 1:
                raise EditPreviewRejected(status_code=409, detail='请明确选择一条字幕及其语言轨。')
            track, cue = candidates[0]
            offset = float(shift.group(1)) / (1000 if shift.group(2) == '毫秒' else 1)
            if any((word in command for word in ('向前', '往前', '提前'))):
                offset = -offset
            try:
                edit = CreationTaskExactEditRequest(operation_type='UpdateSubtitleCue', cue_id=cue.id, track_id=track.id, start_seconds=round(cue.start_seconds + offset, 3), end_seconds=round(cue.end_seconds + offset, 3))
            except ValueError as exc:
                raise EditPreviewRejected(status_code=422, detail='字幕移动后的时间必须有效，且不能早于成片开始。') from exc
            return edit
        timing = re.fullmatch('(?:把)?(?:这条|这句|当前)?字幕(?:的)?(?:时间)?(?:调整为|设为|改为|改成|从)?\\s*(\\d+(?:\\.\\d+)?)\\s*秒?\\s*(?:到|至|–|-)\\s*(\\d+(?:\\.\\d+)?)\\s*秒[。！]?', command)
        if timing:
            return CreationTaskExactEditRequest(operation_type='UpdateSubtitleCue', cue_id=selected_ref.removeprefix('cue:'), track_id=next((ref.removeprefix('subtitle-track:') for ref in payload.selected_object_refs if ref.startswith('subtitle-track:')), None), start_seconds=float(timing.group(1)), end_seconds=float(timing.group(2)))
        new_text = subtitle_text_from_command(command)
        if new_text is None:
            raise edit_preview_failure(status_code=409, error='edit_intent_unsupported', reason='没有识别出新的字幕文字。', impact='字幕和成片保持不变。', repair_action='输入“把这句字幕改成……”并保留要显示的完整文字。', retryable=True)
        cue_id = selected_ref.removeprefix('cue:')
        try:
            montage = creation_task_montage_plan_from_payload(self.repository.get_creation_task_montage_plan(workspace_id, task.id))
            tracks = self.montage_edits.current_subtitle_tracks(workspace_id, task, montage=montage)
            track_ref = next((ref.removeprefix('subtitle-track:') for ref in payload.selected_object_refs if ref.startswith('subtitle-track:')), None)
            selected_track = next((track for track in tracks if (track_ref is None or track.id == track_ref) and any((cue.id == cue_id for cue in track.cues))), None)
            if track_ref is not None and selected_track is None:
                raise EditPreviewRejected(status_code=409, detail='所选字幕不属于当前语言轨，请重新选择')
            if selected_track is not None:
                return CreationTaskExactEditRequest(operation_type='UpdateSubtitleCue', track_id=selected_track.id, cue_id=cue_id, text=new_text)
            cue = next((item for item in montage.cues if item.id == cue_id))
        except (KeyError, StopIteration) as exc:
            raise EditPreviewRejected(status_code=404, detail='creation task subtitle edit target not found') from exc
        if new_text == cue.text:
            raise edit_preview_failure(status_code=409, error='edit_no_change', reason='新字幕与当前字幕相同。', impact='没有创建新的时间线版本。', repair_action='输入不同的字幕文字后再试。', retryable=True)
        base_version = self.montage_edits.ensure_montage_base(workspace_id, task, montage, source=request_source)
        task = self.repository.task_records.get_creation_task(workspace_id, task.id)
        subtitle_track = next((track for track in self.montage_edits.current_subtitle_tracks(workspace_id, task, current_version=base_version, montage=montage) if any((track_cue.id == cue.id for track_cue in track.cues))), None)
        now = utc_now()
        intent = self.repository.edit_records.create_edit_intent(EditIntent(id=f'intent_{uuid4().hex}', workspace_id=workspace_id, task_id=task.id, raw_command=command, context_stage=payload.context_stage, selected_object_refs=[selected_ref], playhead_ms=payload.playhead_ms, intent_type='update_subtitle_cue', scope={'kind': 'subtitle_cue', 'cue_id': cue.id}, constraints={'preserve_narration': True, 'preserve_clips': True}, confidence=0.99, status='interpreted', created_at=now), source=request_source)
        proposal = self.repository.edit_records.create_edit_proposal(EditProposal(id=f'proposal_{uuid4().hex}', workspace_id=workspace_id, task_id=task.id, intent_id=intent.id, summary='只修改所选字幕；配音和镜头保持不变。', target_refs=[selected_ref], operation={'operation_type': 'UpdateSubtitleCue', 'payload': {'cue_id': cue.id, 'text': new_text, 'expected_text': cue.text, 'base_version_id': base_version.id, **({'track_id': subtitle_track.id, 'line_breaks': next((item.line_breaks for item in subtitle_track.cues if item.id == cue.id)), 'emphasis': next((item.emphasis for item in subtitle_track.cues if item.id == cue.id)), 'style': subtitle_track.style} if subtitle_track is not None else {})}}, invalidated_refs=logical_montage_output_refs(montage), preview={'before': {'ref': selected_ref, 'label': '当前字幕', 'detail': cue.text}, 'after': {'ref': selected_ref, 'label': '修改后字幕', 'detail': new_text}}, external_effects=['确认后只更新字幕版本；重新渲染前不会执行媒体进程。'], created_at=now, updated_at=now))
        return (intent, proposal)


    def command_batch_or_structure(self, task, payload, selected_ref, command, *, identity, request_source, draft_only, execution, actor):
        workspace_id, _unused_task_id = (task.workspace_id, task.id)
        batch_match = re.fullmatch('全文把[“"](.+?)[”"](?:替换成|替换为|改成|改为)[“"](.*)[”"][。！]?', command)
        if batch_match and payload.context_stage == 'subtitle_cover':
            montage = creation_task_montage_plan_from_payload(self.repository.get_creation_task_montage_plan(workspace_id, task.id))
            tracks = self.montage_edits.current_subtitle_tracks(workspace_id, task, montage=montage)
            track_ref = next((ref.removeprefix('subtitle-track:') for ref in payload.selected_object_refs if ref.startswith('subtitle-track:')), None)
            matching = [track for track in tracks if track.id == track_ref] if track_ref else [track for track in tracks if selected_ref == f'subtitle-track:{track.id}' or any((selected_ref == f'cue:{cue.id}' for cue in track.cues))]
            if len(matching) != 1:
                raise EditPreviewRejected(status_code=409, detail='请先选择要全文替换的字幕语言轨')
            if len(batch_match.group(1)) > 96 or len(batch_match.group(2)) > 96:
                raise EditPreviewRejected(status_code=422, detail='单次查找和替换文字最多96字')
            return CreationTaskExactEditRequest(operation_type='ReplaceSubtitleText', track_id=matching[0].id, find_text=batch_match.group(1), replacement_text=batch_match.group(2))
        structure_command = re.fullmatch('(?:把)?(?:当前|这条)字幕(?:在第(\\d+)字后(?:、|，|,)?(?:在)?([0-9.]+)秒拆分|与下一条合并|删除)[。！]?', command)
        delete_command = command.rstrip('。！') in {'删除当前字幕', '删除这条字幕'}
        if (structure_command or delete_command) and payload.context_stage == 'subtitle_cover':
            track_ref = next((ref.removeprefix('subtitle-track:') for ref in payload.selected_object_refs if ref.startswith('subtitle-track:')), None)
            if not selected_ref.startswith('cue:') or not track_ref:
                raise EditPreviewRejected(status_code=409, detail='请先选择当前语言轨中的字幕')
            operation = 'DeleteSubtitleCue' if delete_command or '删除' in command else 'MergeSubtitleCue'
            extra = {}
            if structure_command and structure_command.group(1):
                operation = 'SplitSubtitleCue'
                try:
                    extra = {'split_offset': int(structure_command.group(1)), 'split_time_seconds': float(structure_command.group(2))}
                except ValueError as exc:
                    raise EditPreviewRejected(status_code=422, detail='拆分时间须为有效秒数') from exc
            return CreationTaskExactEditRequest(operation_type=operation, track_id=track_ref, cue_id=selected_ref.removeprefix('cue:'), **extra)
        return None


    def preview_alignment(self, task, payload, language_label):
        raise EditPreviewRejected(status_code=503, detail='本地字幕识别缺少独立模型资源预算，未开始校准。')


def subtitle_values(payload):
    if payload.operation_type == 'ConfigureSubtitleTrack':
        if payload.model_fields_set - {'operation_type', 'style'}:
            raise EditPreviewRejected(status_code=422, detail='样式应用于全部字幕轨，不能同时翻译或切换显示')
    elif payload.operation_type == 'ReplaceSubtitleText':
        if not payload.track_id or payload.find_text is None or payload.replacement_text is None or payload.model_fields_set - {'operation_type', 'track_id', 'find_text', 'replacement_text'}:
            raise EditPreviewRejected(status_code=422, detail='全文替换需要指定字幕轨、查找文字和替换文字')
    elif payload.operation_type in {'SplitSubtitleCue', 'MergeSubtitleCue', 'DeleteSubtitleCue'}:
        allowed = {'operation_type', 'track_id', 'cue_id'}
        if payload.operation_type == 'SplitSubtitleCue':
            allowed |= {'split_offset', 'split_time_seconds'}
        if not payload.track_id or not payload.cue_id or payload.model_fields_set - allowed:
            raise EditPreviewRejected(status_code=422, detail='请指定当前语言轨和字幕，拆分时同时指定文字位置与时间')
    return payload.model_dump(exclude_unset=True, exclude={'operation_type'})


def preview_subtitle_text(text, line_breaks):
    try:
        return normalized_subtitle_text(text, line_breaks)
    except ValueError as exc:
        raise EditPreviewRejected(status_code=422, detail=str(exc)) from exc


def preview_subtitle_display_selection(tracks, mode):
    try:
        return subtitle_display_selection(tracks, mode)
    except EditConflict as exc:
        raise EditPreviewRejected(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise EditPreviewRejected(status_code=422, detail=str(exc)) from exc
