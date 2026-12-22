"""Compile single, fully specified shot controls against the current montage."""
from dataclasses import asdict
from math import isfinite
import re

from app.creation.editing.clips import ClipPreviewConflict, clip_source_window, reorder_picture
from app.creation.editing.command_compile import ORDINAL_NUMBER, FixedCommand, edit_index, indexed_reorder_command
from app.creation.editing.picture import EditConflict, apply_transition
from app.montage import creation_task_montage_plan_from_payload, creation_task_montage_plan_to_payload
from app.schemas import CreationTaskExactEditRequest
from app.visual_effects import clip_playback_rate


_POLITE = r'(?:请(?:帮我)?|帮我)?\s*'
_SHOT = rf'(?:第\s*(?P<ordinal>{ORDINAL_NUMBER})\s*个?镜头|镜头\s*(?P<number>{ORDINAL_NUMBER}))'
_TARGET = rf'{_POLITE}(?:把|将)?\s*{_SHOT}\s*'
_END = r'\s*[。！!]?'
_NUMBER = r'[+-]?[0-9]+(?:\.[0-9]+)?'


def _lock(match, index, montage):
    verb = match['verb']
    return _settings(montage, index, 'SetClipLock', f'{verb}第 {index+1} 个镜头', locked=verb == '锁定')


def _crop(match, index, montage):
    clip = montage['clips'][index]
    mode = 'fit' if match['mode'] == '完整显示' else 'fill'
    x, y = clip['crop_x'], clip['crop_y']
    description = f'第 {index+1} 个镜头{match["mode"]}'
    if 'x' in match.groupdict():
        x, y = float(match['x']) / 100, float(match['y']) / 100
        if not (0 <= x <= 1 and 0 <= y <= 1):
            raise EditConflict('裁切位置超出范围。')
        description += f'，裁切位置为水平 {match["x"]}%、垂直 {match["y"]}%'
    return _settings(montage, index, 'ChangeCrop', description,
                     requires_unlocked=True, fit_mode=mode, crop_x=x, crop_y=y)


def _source_timing(match, index, montage):
    clip = creation_task_montage_plan_from_payload(montage).clips[index]
    value = float(match['value'])
    if not isfinite(value):
        raise EditConflict('请检查数值。')
    if match['control'] == '画面速度':
        if not .25 <= value <= 4:
            raise EditConflict('画面速度须在0.25至4倍之间。')
        operation, values = 'ChangeClipSpeed', {'playback_rate': value}
        start, rate = clip.source_start_seconds, value
        label = f'画面速度设为 {value:g} 倍'
    else:
        if value < 0:
            raise EditConflict('原片起点不能小于零。')
        operation, values = 'TrimClip', {'source_start_seconds': value}
        start, rate = value, clip_playback_rate(clip)
        label = f'原片起点设为 {value:g} 秒'
    begin, end = clip_source_window(clip, start, rate)
    if round(end, 3) <= round(begin, 3):
        raise EditConflict('原片范围过短。')
    return _settings(montage, index, operation, f'第 {index+1} 个镜头的{label}，成片时长不变',
                     patch={'source_start_seconds': round(begin, 3), 'source_end_seconds': round(end, 3)},
                     requires_unlocked=True, **values)


def _confirm(_match, index, montage):
    return _settings(montage, index, 'ConfirmClip', f'第 {index+1} 个镜头已确认',
                     patch={'needs_confirmation': False})


def _hard_cut(_match, index, montage):
    if index == 0:
        raise EditConflict('第一个镜头没有前置转场。')
    clip = montage['clips'][index]
    action = CreationTaskExactEditRequest(operation_type='SetClipTransition', clip_id=clip['id'], transition_seconds=0)
    unchanged = not clip['transition_in_seconds']
    expected = montage
    if not unchanged:
        plan = creation_task_montage_plan_from_payload(montage)
        targets = {item.id: asdict(item) for item in plan.clips[index-1:index+1]}
        try:
            changed = apply_transition(plan, {'expected_clips': targets, 'clip_id': clip['id'], 'transition_seconds': 0})
        except ValueError as exc:
            raise EditConflict(str(exc)) from exc
        expected = creation_task_montage_plan_to_payload(changed)
    return FixedCommand(action, f'第 {index+1} 个镜头入场改为硬切', expected, unchanged, f"clip:{clip['id']}")


def _settings(montage, index, operation, description, *, patch=None, requires_unlocked=False, **values):
    clips = montage['clips']
    clip = clips[index]
    updated = {**clip, **(values if patch is None else patch)}
    unchanged = updated == clip
    if not unchanged and clip['locked'] and requires_unlocked:
        raise EditConflict('镜头已锁定。')
    action = CreationTaskExactEditRequest(operation_type=operation, clip_id=clip['id'], **values)
    expected = {**montage, 'clips': [*clips[:index], updated, *clips[index+1:]]}
    return FixedCommand(action, description, expected, unchanged, f"clip:{clip['id']}")


_FORMS = (
    (re.compile(rf'{_TARGET}的?(?P<control>画面速度)(?:改为|改成|设为|改到|调到)\s*(?P<value>{_NUMBER})\s*倍{_END}'), _source_timing),
    (re.compile(rf'{_TARGET}的?(?P<control>原片起点)(?:改为|改成|设为|改到|调到)\s*(?P<value>{_NUMBER})\s*秒{_END}'), _source_timing),
    (re.compile(rf'{_POLITE}(?P<verb>锁定|解锁)\s*{_SHOT}{_END}'), _lock),
    (re.compile(rf'{_TARGET}(?P<verb>锁定|解锁){_END}'), _lock),
    (re.compile(rf'{_TARGET}(?:改为|改成|设为)(?P<mode>完整显示|填充画面){_END}'), _crop),
    (re.compile(rf'{_TARGET}(?:改为|改成|设为)(?P<mode>填充画面)[，,]\s*'
                rf'(?:裁切位置)?水平\s*(?P<x>{_NUMBER})\s*[%％][，,、]\s*垂直\s*(?P<y>{_NUMBER})\s*[%％]{_END}'), _crop),
    (re.compile(rf'{_TARGET}(?:标记为|标为)已确认{_END}'), _confirm),
    (re.compile(rf'{_TARGET}(?:入场转场|入场)(?:改为|改成|设为)硬切{_END}'), _hard_cut),
)


def compile_fixed_shot(message, montage):
    clips = montage['clips']
    for pattern, compile_match in _FORMS:
        match = pattern.fullmatch(message)
        if match:
            index = edit_index(match['ordinal'] or match['number'])
            if index is None or not 0 <= index < len(clips):
                raise EditConflict('镜头序号超出范围。')
            return compile_match(match, index, montage)

    move = indexed_reorder_command(message, direct=True) if '镜头' in message else None
    if not move:
        return None
    kind, index, target = move
    if not (0 <= index < len(clips) and 0 <= target < len(clips)):
        raise EditConflict('镜头序号超出范围。')
    # A swap or a linked arrangement must retain the full timeline edit path.
    if kind != 'move' or any(c.get('person_render_id') or c.get('linked_audio_clip_ids')
                             or c.get('video_track_id', 'v1') != 'v1' for c in clips):
        return None
    if target >= 100:
        raise EditConflict('镜头目标位置超出范围。')
    identity = clips[index]['id']
    expected = montage
    if index != target:
        order = [clip['id'] for clip in clips]
        order.insert(target, order.pop(index))
        try:
            moved = reorder_picture(creation_task_montage_plan_from_payload(montage), order)
            expected = creation_task_montage_plan_to_payload(moved)
        except ClipPreviewConflict as exc:
            raise EditConflict(str(exc)) from exc
    action = CreationTaskExactEditRequest(operation_type='ReorderClip', clip_id=identity, position=target)
    return FixedCommand(action, f'第 {index+1} 个镜头移到第 {target+1} 位', expected, index == target, f'clip:{identity}')
