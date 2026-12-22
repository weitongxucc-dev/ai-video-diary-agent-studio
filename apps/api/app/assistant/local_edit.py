"""Resolve complete literal edits against the admitted timeline, before opening Pi."""
from dataclasses import asdict, dataclass
from math import isclose
from urllib.parse import quote

from app.assistant.edit_evidence import has_local_edit_scope, local_request_id
from app.assistant.failures import AssistantUnavailable, FAILURE_TOOL_FAILED, LOCAL_EDIT_REFUSALS
from app.assistant.local_edit_completion import parse_gain_change
from app.assistant.subtitle_completion import SUBTITLE_REPLACEMENT, matches_saved_scope, subtitle_index
from app.assistant.turn_admission_use_case import TurnRejected
from app.assistant.turn_control import AssistantStopped
from app.creation.editing.fixed_command import compile_fixed_command
from app.creation.editing.fixed_edit_policy import EXACT_EDIT_POLICY, fixed_edit_rule
from app.creation.editing.bound_commands import bind_command, needs_edit_details
from app.creation.editing.command_compile import CommandParseRejected
from app.creation.editing.picture import EditConflict
from app.creation.editing.clips import PictureSpeedSyncConflict, SourceWindowOutOfRange, check_source_window
from app.montage import creation_task_montage_plan_from_payload
from app.visual_effects import clip_playback_rate
from app.creation.editing.audio_edit_use_case import AudioEditRejected
from app.creation.editing.metadata_use_case import EditPreviewRejected
from app.schemas import CreationTaskExactEditRequest
from app.subtitle_style import compile_subtitle_style_command, style_matches


MEDIA_EDIT_REFUSED = '无法访问原素材，这次修改未保存。请到设置核对素材目录后再试。'


def is_media_edit_refusal(detail):
    return (isinstance(detail, dict) and detail.get('error') == 'edit_media_authorization_rejected'
            and detail.get('submission_effect') == 'rejected')


@dataclass(frozen=True)
class LocalEdit:
    action: dict
    target: str
    description: str
    unchanged: bool = False
    proposal_only: bool = False


def invalid_edit(code='local_edit_invalid_parameters'):
    return TurnRejected(422, {'error': code, 'submission_effect': 'not_submitted', 'message': LOCAL_EDIT_REFUSALS[code]})


def validate_source_timing(edit, version, resolve_source):
    # Admission reads the caller's original source. Save validates it again under
    # the editor's existing guards; readback never needs to reopen a media file.
    if edit.unchanged or edit.action['operation_type'] not in {'ChangeClipSpeed', 'TrimClip'}:
        return
    plan = creation_task_montage_plan_from_payload(version.snapshot['montage'])
    clip = next(c for c in plan.clips if c.id == edit.action['clip_id'])
    try:
        source = resolve_source(clip)
        if source.source_adoption_id != clip.source_adoption_id:
            raise invalid_edit()
        start = edit.action.get('source_start_seconds', clip.source_start_seconds)
        rate = edit.action.get('playback_rate', clip_playback_rate(clip))
        check_source_window(clip, source, start, rate)
    except PictureSpeedSyncConflict as exc:
        raise invalid_edit('local_edit_speed_sync') from exc
    except SourceWindowOutOfRange as exc:
        raise invalid_edit('local_edit_source_range') from exc
    except (ValueError, KeyError, OSError) as exc:
        raise invalid_edit() from exc


def resolve_local_edit(message, context, version, *, read_tracks, read_asset=None):
    """Return a single typed operation or leave the entire instruction to the agent."""
    snapshot = context.get('target_snapshot') or {}
    if (not version or context.get('stage') not in ('montage', 'review', 'subtitle_cover')
            or context.get('expected_timeline_version_id') != version.id
            or context.get('expected_timeline_sequence') != version.sequence
            or context.get('task_id') != version.task_id or snapshot.get('timeline_version_id') != version.id
            or snapshot.get('timeline_sequence') != version.sequence
            or not has_local_edit_scope(context)):
        return None
    montage = version.snapshot.get('montage')
    if not montage:
        return None
    def current_tracks():
        tracks = [t for t in read_tracks() if t.timeline_version_id == version.id
                  and t.task_id == version.task_id and t.workspace_id == version.workspace_id]
        if sorted(t.id for t in tracks) != sorted(version.snapshot.get('subtitle_track_ids') or []):
            raise invalid_edit()
        return tracks

    try:
        bound = bind_command(message, version, current_tracks, read_asset=read_asset)
    except (EditConflict, ValueError, KeyError) as exc:
        raise invalid_edit() from exc
    if bound:
        policy = EXACT_EDIT_POLICY[bound.action['operation_type']]
        edit = LocalEdit(bound.action, bound.target, bound.description, unchanged=bound.unchanged,
                         proposal_only=not policy.direct or bound.confirm)
    else:
        edit = _compile_local_edit(message, context['stage'], montage, version, current_tracks)
    if not edit and needs_edit_details(message):
        raise invalid_edit('local_edit_not_resolved')
    if edit and (fixed_edit_rule(edit.action, admission=True) is None or (not edit.unchanged and montage['status'] == 'rendering')):
        raise invalid_edit()
    return edit


def _compile_local_edit(message, stage, montage, version, current_tracks):
    replacement = SUBTITLE_REPLACEMENT.fullmatch(message)
    try:
        style_patch = compile_subtitle_style_command(message, single_track_edit=True)
    except ValueError as exc:
        raise invalid_edit('local_edit_invalid_style') from exc
    if style_patch or (replacement and replacement['target'] not in ('刚才那句', '这句')):
        limits = ((replacement['limits'] or '').strip('。！!，,；; \t') if replacement else '')
        bare_ordinal = (replacement and replacement['number'] and replacement['target'].endswith('字幕')
                        and limits in ('', '其他不变'))
        ids = version.snapshot.get('subtitle_track_ids') or []
        if not ids and (style_patch or bare_ordinal):
            raise invalid_edit()
        if len(ids) != 1:
            if style_patch or not limits:
                raise invalid_edit('local_edit_not_resolved')
            return None
        tracks = current_tracks()
        if len(tracks) != 1:
            return None
        track = tracks[0]
        if track.status != 'valid' or not track.cues:
            return None
        if style_patch:
            if not track.style.get('enabled', True):
                return None
            return LocalEdit(dict(operation_type='ConfigureSubtitleTrack', style=style_patch),
                             f'subtitle-track:{track.id}', '只调整字幕样式',
                             unchanged=style_matches(track.style, style_patch))
        text = replacement['literal'][1:-1]
        index = subtitle_index(replacement, len(track.cues))
        if index is None and bare_ordinal:
            raise invalid_edit()
        if index is None and not limits:
            raise invalid_edit('local_edit_not_resolved')
        if index is None or not matches_saved_scope(replacement, asdict(track), montage):
            return None
        if not text.strip() or text != text.strip() or len(text) > 96:
            raise invalid_edit()
        cue = track.cues[index]
        if cue.text != text and (cue.line_breaks or cue.emphasis):
            return None
        return LocalEdit(dict(operation_type='UpdateSubtitleCue', track_id=track.id, cue_id=cue.id, text=text),
                         f'cue:{cue.id}', '只替换当前字幕文字，保留时段和样式', unchanged=cue.text == text)
    try:
        command = compile_fixed_command(stage, message, montage, current_tracks)
    except (EditConflict, CommandParseRejected) as exc:
        raise invalid_edit() from exc
    if command:
        return LocalEdit(command.request.action_values(), command.target or f'timeline:{version.id}',
                         command.description, command.unchanged)
    if stage == 'subtitle_cover':
        return None
    gain = parse_gain_change(message)
    if not gain:
        return None
    match, narration, delta = gain
    # A voice segment or named instrument requires more evidence than the track role.
    if narration or match['target'] != '音乐':
        return None
    tracks = [t for t in (montage.get('audio_timeline') or {}).get('tracks', []) if t['role'] == 'music' and t['clips']]
    if not tracks:
        raise invalid_edit()
    if len(tracks) != 1:
        return None
    track = tracks[0]
    before = track['gain_db']
    after = round(before + delta, 9)
    if not -60 <= after <= 12 or before == after:
        raise invalid_edit()
    for key, value in [('before', before), ('after', after)]:
        if match[key] and not isclose(float(match[key].replace('−', '-')), value, abs_tol=1e-9):
            raise invalid_edit()
    action = dict(operation_type='EditAudioTimeline', audio_edit=dict(
        action='track', target_id=track['id'], values={'gain_db': after}))
    return LocalEdit(action, f"audio-track:{track['id']}", '只调整背景音乐的音量')


def apply_local_edit(*, stage, task, actor, exact, conversations, stopped, on_event, **identity):
    """The same edit journal, CAS, access and readback as a manual exact edit."""
    edit = stage.local_edit
    turn_id = stage.turn_id
    if stopped(turn_id):
        raise AssistantStopped('本次编辑已停止。')
    if edit.unchanged:
        if task.current_timeline_version_id != stage.task_version['timeline_version_id']:
            raise AssistantUnavailable('作品已经更新，请查看当前版本后再试。', cause=FAILURE_TOOL_FAILED)
        subject = '字幕' if edit.action['operation_type'] in {'ConfigureSubtitleTrack', 'UpdateSubtitleCue'} else '剪辑'
        return f'当前{subject}已符合要求，未做修改。', None
    request_id = local_request_id(turn_id)
    payload = CreationTaskExactEditRequest(**edit.action, request_id=request_id, assistant_turn_id=turn_id,
        expected_timeline_version_id=stage.task_version['timeline_version_id'],
        expected_timeline_sequence=stage.task_version['timeline_sequence'])
    try:
        conversations.record_input_understanding(stage.conversation_id, stage.workspace_id, stage.member_id,
            turn_id, None, kind='effective_modification', summary=edit.description, target_refs=[edit.target])
        member = {'member_id': stage.member_id, 'local_diagnostic': False}
        if edit.proposal_only:
            # Only draft proposals. The existing confirmation route owns media work.
            result = exact.submit_preview(None, actor, task, payload, identity=member,
                                          project_media=None, draft_only=True)
            if result.status_code != 200:
                raise AssistantUnavailable('请先查看当前作品中的修改提案。', cause=FAILURE_TOOL_FAILED)
            return '请核对提案，确认后再执行。', result.value
        result = exact.apply(task, actor, payload, identity=member)
    except (EditPreviewRejected, AudioEditRejected, ValueError) as exc:
        # Only the journal's explicit refusal proves that the accepted turn made no edit.
        if isinstance(exc, EditPreviewRejected) and is_media_edit_refusal(exc.detail):
            raise AssistantUnavailable(MEDIA_EDIT_REFUSED, cause=exc.detail['error']) from exc
        raise AssistantUnavailable('这次修改未能确认。请先查看作品的当前版本，再决定是否重试。',
                                   cause=FAILURE_TOOL_FAILED) from exc
    if result.status_code != 200:
        raise AssistantUnavailable('暂时无法确认修改结果，请先查看作品的当前版本。', cause=FAILURE_TOOL_FAILED)
    return '', {'kind':'edit_applied', 'phase':'apply', 'task_id':task.id, 'request_id':str(request_id),
        'query_url':f"/api/creation-tasks/{quote(task.id, safe='')}/assistant/edit-requests/{request_id}?phase=apply"}
