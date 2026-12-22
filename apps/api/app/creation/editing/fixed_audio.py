"""Compile one explicit whole-track edit through the audio editor."""
import re

from app.audio_timeline import apply_audio_edit, compile_audio_command, effective_audio_timeline
from app.creation.editing.command_compile import FixedCommand
from app.creation.editing.picture import EditConflict
from app.montage import creation_task_montage_plan_from_payload
from app.schemas import CreationTaskExactEditRequest

_ROLES = {'背景音乐': 'music', '音乐': 'music', '配音': 'narration', '旁白': 'narration',
          '原声': 'original', '音效': 'effect'}
_TRACK = rf"(?P<role>{'|'.join(_ROLES)})(?:音?轨)?"
_POLITE = r'(?:请(?:帮我)?|帮我)?\s*'
_END = r'\s*[。！!]?'
_TOGGLE = r'(?P<verb>取消静音|解除静音|恢复声音|静音|锁定|解锁)'
_ABSOLUTE_GAIN = re.compile(
    rf'{_POLITE}(?:把|将)?\s*{_TRACK}(?:的)?\s*音量\s*'
    rf'(?:设为|设置为|设到|改为|改成|调为|调到|调至|调整为|(?P<down>降(?:低)?到)|(?P<up>提高到|增大到))\s*'
    rf'(?P<gain>[+−-]?[0-9]+(?:\.[0-9]+)?)\s*(?:dB|分贝){_END}', re.IGNORECASE,
)
_TOGGLE_AFTER_TRACK = re.compile(rf'{_POLITE}(?:把|将)?\s*{_TRACK}\s*{_TOGGLE}{_END}')
_TOGGLE_BEFORE_TRACK = re.compile(rf'{_POLITE}{_TOGGLE}\s*{_TRACK}{_END}')
_CLEAR_MUTE = re.compile(rf'{_POLITE}(?:取消|解除)\s*{_TRACK}\s*静音{_END}')


def compile_fixed_audio(message: str, montage: dict) -> FixedCommand | None:
    text = message.strip()
    gain = _ABSOLUTE_GAIN.fullmatch(text)
    clear_mute = _CLEAR_MUTE.fullmatch(text)
    match = gain or clear_mute or _TOGGLE_AFTER_TRACK.fullmatch(text) or _TOGGLE_BEFORE_TRACK.fullmatch(text)
    if not match:
        return None
    if gain:
        command = f"音量设为{match['gain'].replace('−', '-')}dB"
    else:
        command = '取消静音' if clear_mute or match['verb'] == '解除静音' else match['verb']

    plan = creation_task_montage_plan_from_payload(montage)
    timeline = effective_audio_timeline(plan)
    tracks = [track for track in timeline.tracks if track.role == _ROLES[match['role']]]
    if not tracks:
        raise EditConflict('当前没有这个音轨。')
    if len(tracks) != 1:
        return None
    track = tracks[0]
    try:
        edit = compile_audio_command(command, track.id, timeline, base_version_id=None, playhead_ms=None)
        if gain and ((gain['down'] and edit.values['gain_db'] > track.gain_db)
                     or (gain['up'] and edit.values['gain_db'] < track.gain_db)):
            raise ValueError('目标音量与指定的调整方向冲突。')
        unchanged = all(getattr(track, field) == value for field, value in edit.values.items())
        expected = montage
        if not unchanged:
            updated = apply_audio_edit(timeline, edit, round(plan.duration_seconds * 1000))
            expected = {**montage, 'audio_timeline': updated.model_dump()}
        request = CreationTaskExactEditRequest(operation_type='EditAudioTimeline',
            audio_edit={'action': edit.action, 'target_id': track.id, 'values': edit.values})
    except ValueError as exc:
        raise EditConflict(str(exc)) from exc

    return FixedCommand(request, text.rstrip('。！!'), expected, unchanged, f'audio:{track.id}')
