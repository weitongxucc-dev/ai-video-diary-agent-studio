"""Resolve complete literal edits against the admitted timeline, before opening Pi."""
from dataclasses import asdict, dataclass
from math import isclose
from urllib.parse import quote
from uuid import NAMESPACE_URL, uuid5

from app.assistant.failures import AssistantUnavailable, FAILURE_TOOL_FAILED
from app.assistant.local_edit_completion import parse_gain_change
from app.assistant.subtitle_completion import SUBTITLE_REPLACEMENT, matches_saved_scope, subtitle_index
from app.assistant.turn_control import AssistantStopped
from app.creation.editing.audio_edit_use_case import AudioEditRejected
from app.creation.editing.metadata_use_case import EditPreviewRejected
from app.schemas import CreationTaskExactEditRequest


@dataclass(frozen=True)
class LocalEdit:
    action: dict
    target: str
    description: str


def resolve_local_edit(message, context, version, *, read_tracks):
    """Return a single typed operation or leave the entire instruction to the agent."""
    snapshot = context.get('target_snapshot') or {}
    if (not version or context.get('stage') not in ('montage', 'review', 'subtitle_cover')
            or context.get('expected_timeline_version_id') != version.id
            or context.get('expected_timeline_sequence') != version.sequence
            or context.get('task_id') != version.task_id or snapshot.get('timeline_version_id') != version.id
            or snapshot.get('timeline_sequence') != version.sequence
            or any(context.get(key) for key in ('source_kind', 'source_input_id', 'source_input_turn_id',
                'selected_reference', 'selected_object_refs', 'profile_reference', 'knowledge_reference',
                'protect_manual_timeline_draft')) or snapshot.get('selected_references')):
        return None
    montage = version.snapshot.get('montage')
    if not montage:
        return None
    replacement = SUBTITLE_REPLACEMENT.fullmatch(message)
    if replacement and replacement['target'] not in ('刚才那句', '这句'):
        ids = version.snapshot.get('subtitle_track_ids') or []
        if len(ids) != 1:
            return None
        tracks = [track for track in read_tracks() if track.timeline_version_id == version.id]
        if len(tracks) != 1:
            return None
        track = tracks[0]
        text = replacement['literal'][1:-1]
        index = subtitle_index(replacement, len(track.cues))
        if (track.id != ids[0] or track.task_id != version.task_id or track.workspace_id != version.workspace_id
                or track.status != 'valid' or index is None or not text.strip() or text != text.strip()
                or len(text) > 96 or not matches_saved_scope(replacement, asdict(track), montage)):
            return None
        cue = track.cues[index]
        if cue.text == text or cue.line_breaks or cue.emphasis:
            return None
        return LocalEdit(dict(operation_type='UpdateSubtitleCue', track_id=track.id, cue_id=cue.id, text=text),
                         f'cue:{cue.id}', '只替换当前字幕文字，保留时段和样式')
    if context['stage'] == 'subtitle_cover':
        return None
    gain = parse_gain_change(message)
    if not gain:
        return None
    match, narration, delta = gain
    # A voice segment or named instrument requires more evidence than the track role.
    if narration or match['target'] != '音乐':
        return None
    tracks = [t for t in (montage.get('audio_timeline') or {}).get('tracks', []) if t['role'] == 'music' and t['clips']]
    if len(tracks) != 1:
        return None
    track = tracks[0]
    before = track['gain_db']
    after = round(before + delta, 9)
    if not -60 <= after <= 12 or before == after:
        return None
    for key, value in [('before', before), ('after', after)]:
        if match[key] and not isclose(float(match[key].replace('−', '-')), value, abs_tol=1e-9):
            return None
    action = dict(operation_type='EditAudioTimeline', audio_edit=dict(
        action='track', target_id=track['id'], values={'gain_db': after}))
    return LocalEdit(action, f"audio-track:{track['id']}", '只调整背景音乐的音量')


def apply_local_edit(*, stage, task, actor, exact, conversations, stopped, on_event, **identity):
    """The same edit journal, CAS, access and readback as a manual exact edit."""
    edit = stage.local_edit
    turn_id = stage.turn_id
    request_id = uuid5(NAMESPACE_URL, f'yaohe:local-edit:{turn_id}')
    payload = CreationTaskExactEditRequest(**edit.action, request_id=request_id, assistant_turn_id=turn_id,
        expected_timeline_version_id=stage.task_version['timeline_version_id'],
        expected_timeline_sequence=stage.task_version['timeline_sequence'])
    if stopped(turn_id):
        raise AssistantStopped('本次编辑已停止。')
    try:
        conversations.record_input_understanding(stage.conversation_id, stage.workspace_id, stage.member_id,
            turn_id, None, kind='effective_modification', summary=edit.description, target_refs=[edit.target])
        result = exact.apply(task, actor, payload, identity={'member_id':stage.member_id, 'local_diagnostic':False})
    except (EditPreviewRejected, AudioEditRejected, ValueError) as exc:
        raise AssistantUnavailable('这次修改未能确认。请先查看作品的当前版本，再决定是否重试。',
                                   cause=FAILURE_TOOL_FAILED) from exc
    if result.status_code != 200:
        raise AssistantUnavailable('暂时无法确认修改结果，请先查看作品的当前版本。', cause=FAILURE_TOOL_FAILED)
    return '', {'kind':'edit_applied', 'phase':'apply', 'task_id':task.id, 'request_id':str(request_id),
        'query_url':f"/api/creation-tasks/{quote(task.id, safe='')}/assistant/edit-requests/{request_id}?phase=apply"}
