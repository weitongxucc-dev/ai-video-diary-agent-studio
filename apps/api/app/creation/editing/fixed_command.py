"""Closed commands with one possible edit. Planning never submits a preview or a job."""
from copy import deepcopy
from dataclasses import dataclass
import re

from app.creation.editing.clips import ClipPreviewConflict, reorder_picture
from app.creation.editing.command_compile import canvas_request, display_request, indexed_reorder_command
from app.creation.editing.picture import EditConflict
from app.creation.editing.subtitles import subtitle_display_selection
from app.montage import creation_task_montage_plan_from_payload, creation_task_montage_plan_to_payload
from app.schemas import CreationTaskExactEditRequest


@dataclass(frozen=True)
class FixedCommand:
    request: CreationTaskExactEditRequest
    description: str
    expected: dict
    unchanged: bool
    target: str | None = None
    visibility: dict[str, bool] | None = None


# The full message must name one shot. A question, proposal or second action
# must not be mistaken for consent to apply the first action.
_SHOT = re.compile(
    r'(?:请|帮我)?(?:(?P<verb>锁定|解锁)|(?:把|将)?)'
    r'(?:第\s*(?P<ordinal>[0-9]+)\s*个?镜头|镜头\s*(?P<number>[0-9]+))'
    r'(?P<suffix>锁定|解锁|(?:改为|改成|设为)(?:完整显示|填充画面))?[。！!]?'
)


def compile_fixed_command(stage, message, montage, read_tracks):
    """Reuse the editor's typed requests. Refuse invalid values before consuming the draft."""
    action = display_request(stage, message)
    if action:
        tracks = read_tracks()
        if not tracks:
            raise EditConflict('当前没有字幕轨。')
        selected = subtitle_display_selection(tracks, action.subtitle_display)
        unchanged = all(t.style.get('enabled', True) == selected[t.id] for t in tracks)
        return FixedCommand(action, message.rstrip('！。'), montage, unchanged, visibility=selected)
    if stage not in ('montage', 'review'):
        return None
    clips = montage['clips']
    action = canvas_request(stage, message)
    if action:
        unchanged = (montage['aspect_ratio'] == action.aspect_ratio
                     and (not action.fit_mode or all(c['fit_mode'] == action.fit_mode for c in clips)))
        if not unchanged and any(c['locked'] for c in clips):
            raise EditConflict('画幅调整会影响锁定的镜头。')
        expected = {**montage, 'aspect_ratio': action.aspect_ratio}
        if action.fit_mode:
            expected['clips'] = [dict(c, fit_mode=action.fit_mode) for c in clips]
        return FixedCommand(action, f'画幅调整为 {action.aspect_ratio}', expected, unchanged)

    shot = _SHOT.fullmatch(message)
    if shot and bool(shot['verb']) != bool(shot['suffix']):
        index = int((shot['ordinal'] or shot['number']).lstrip('0')[:10] or '0') - 1
        if not 0 <= index < len(clips):
            raise EditConflict('镜头序号超出范围。')
        clip = clips[index]
        expected = deepcopy(montage)
        updated = expected['clips'][index]
        verb = shot['verb'] or shot['suffix']
        if verb in ('锁定', '解锁'):
            locked = verb == '锁定'
            action = CreationTaskExactEditRequest(operation_type='SetClipLock', clip_id=clip['id'], locked=locked)
            updated['locked'] = locked
        else:
            mode = 'fit' if verb.endswith('完整显示') else 'fill'
            action = CreationTaskExactEditRequest(operation_type='ChangeCrop', clip_id=clip['id'],
                fit_mode=mode, crop_x=clip['crop_x'], crop_y=clip['crop_y'])
            updated['fit_mode'] = mode
            if updated != clip and clip['locked']:
                raise EditConflict('镜头已锁定。')
        label = f'{verb}第 {index+1} 个镜头' if verb in ('锁定', '解锁') else f'第 {index+1} 个镜头{verb}'
        return FixedCommand(action, label, expected, updated == clip, f"clip:{clip['id']}")

    # A swap can include linked tracks. It must never be lowered to a single move.
    move = indexed_reorder_command(message, direct=True) if '镜头' in message else None
    if not move:
        return None
    kind, index, target = move
    if not (0 <= index < len(clips) and 0 <= target < len(clips)):
        raise EditConflict('镜头序号超出范围。')
    if kind != 'move' or target >= 100 or any(c.get('person_render_id') for c in clips):
        return None
    order = [c['id'] for c in clips]
    identity = order.pop(index)
    order.insert(target, identity)
    expected = montage
    if index != target:
        try:
            moved = reorder_picture(creation_task_montage_plan_from_payload(montage), order)
            expected = creation_task_montage_plan_to_payload(moved)
        except ClipPreviewConflict as exc:
            raise EditConflict('无法移动锁定的镜头。') from exc
    action = CreationTaskExactEditRequest(operation_type='ReorderClip', clip_id=identity, position=target)
    return FixedCommand(action, f'第 {index+1} 个镜头移到第 {target+1} 位', expected, index == target, f'clip:{identity}')
