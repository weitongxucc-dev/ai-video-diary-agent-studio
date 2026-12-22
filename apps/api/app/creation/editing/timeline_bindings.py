"""Bind complete timeline commands to objects in the admitted version.

The caller verifies the version and current source authorization before invoking
the exact editor. A donor shot identifies an already used segment and its taken
window. Inserting after a shot also requires the registered segment end to agree
with that window because InsertClip always takes the segment through its end.
"""
from dataclasses import asdict
from math import isfinite, isclose

from app.creation.editing.command_compile import ORDINAL_NUMBER, edit_index
from app.creation.editing.picture import EditConflict
from app.linked_timeline import playhead_anchor_index, splice_intervals
from app.video_tracks import default_video_tracks
from app.visual_effects import VisualEffects


_NUMBER = r'[+-]?[0-9]+(?:\.[0-9]+)?'
_SHOT = rf'第\s*(?P<shot>{ORDINAL_NUMBER})\s*个?镜头'
_DONOR = rf'第\s*(?P<donor>{ORDINAL_NUMBER})\s*个?镜头(?:的)?已采用(?:的)?素材(?:片段)?'
_TRACK = rf'第\s*(?P<track>{ORDINAL_NUMBER})\s*(?:条|个)?视频轨'
_RANGE = rf'(?:第\s*)?(?P<start>{_NUMBER})\s*秒?\s*(?:到|至|–|-)\s*(?:第\s*)?(?P<end>{_NUMBER})\s*秒'
_TOGETHER = r'(?:及|和|连同)(?:该时段的|这段的|同段的)?(?:声音|音频)(?:和|与|、)字幕'


def _object(items, ordinal, label):
    index = edit_index(ordinal) if ordinal else None
    if index is None or not 0 <= index < len(items) or not items[index].get('id'):
        raise EditConflict(f'{label}序号超出范围。')
    return items[index]


def _target(fields, montage, *, allow_locked=False):
    clip = _object(montage.get('clips', []), fields.get('shot'), '镜头')
    if clip.get('locked') and not allow_locked:
        raise EditConflict('镜头已锁定。')
    return clip


def _number(value):
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise EditConflict('请检查数值。') from exc
    if not isfinite(result):
        raise EditConflict('请检查数值。')
    return result


def _milliseconds(value):
    seconds = _number(value)
    millis = seconds * 1000
    if seconds < 0 or not isfinite(millis):
        raise EditConflict('时间须为非负的有效秒数。')
    rounded = round(millis)
    if isinstance(value, str) and not isclose(millis, rounded, rel_tol=0, abs_tol=1e-7):
        raise EditConflict('请将时间精确到毫秒。')
    return rounded


def _donor(fields, montage):
    clip = _object(montage.get('clips', []), fields.get('donor'), '来源镜头')
    asset_id, segment_id = clip.get('asset_id'), clip.get('segment_id')
    reference = clip.get('source_path')
    if (not asset_id or not segment_id or clip.get('needs_confirmation') is not False or clip.get('person_render_id')
            or not isinstance(reference, str) or not reference.startswith('workspace://') or reference == 'workspace://'):
        raise EditConflict('请先选用可用的素材片段。')
    start = _milliseconds(clip.get('source_start_seconds'))
    end = _milliseconds(clip.get('source_end_seconds'))
    if start >= end:
        raise EditConflict('来源镜头没有有效的素材区间。')
    return asset_id, segment_id, start, end


def _tracks(montage):
    if montage.get('video_tracks') is None:
        return [asdict(track) for track in default_video_tracks()]
    return montage['video_tracks']


def timeline_satisfied(action, montage):
    # Repetition of a property assignment is safe. Structural edits (such as
    # duplication and relative speed changes) deliberately remain repeatable.
    if action['operation_type'] == 'EditVideoTrack':
        edit = action['video_track_edit']
        tracks = _tracks(montage)
        track = next((t for t in tracks if t['id'] == edit['track_id']), None)
        if not track:
            return False
        if edit['action'] == 'reorder':
            return tracks.index(track) == edit['position']
        key = 'locked' if edit['action'] == 'lock' else 'visible'
        return track[key] == edit[key]
    if action['operation_type'] == 'AdjustVisualEffects':
        clip = next((c for c in montage['clips'] if c['id'] == action['clip_ids'][0]), None)
        if not clip:
            return False
        values = VisualEffects.model_validate(clip.get('visual_effects', {})).model_dump()
        return all(values[k] == v for k, v in action['effects'].items())
    return False


def _picture_window(clip):
    return _milliseconds(clip.get('timeline_start_seconds')), _milliseconds(clip.get('timeline_end_seconds'))


def _protect_linked_scope(montage, start, end, *, selected_clip_id=None):
    """Moving later content is part of ripple; cutting or scaling extra layers is not."""
    def affected(left, right):
        if start == end:
            return left < start < right
        return left < end and start < right

    for overlay in montage.get('graphic_overlays', []):
        if affected(_milliseconds(overlay.get('start_seconds')), _milliseconds(overlay.get('end_seconds'))):
            raise EditConflict('这个范围内还有图文，请先核对要一起修改的内容。')

    spans = []
    for clip in montage.get('clips', []):
        if clip['id'] == selected_clip_id:
            continue
        left, right = _picture_window(clip)
        if affected(left, right):
            spans.append((left, right))
    if selected_clip_id is not None and spans:
        raise EditConflict('这个范围内还有其他镜头，请先核对要一起修改的内容。')
    if start == end:
        if len(spans) > 1:
            raise EditConflict('这个位置有重叠镜头，请先核对要一起修改的内容。')
        return
    previous_end = start
    for left, right in sorted(spans):
        if max(left, start) < previous_end:
            raise EditConflict('这个范围内有重叠镜头，请先核对要一起修改的内容。')
        previous_end = min(right, end)


def _video_track(fields, montage):
    tracks = _tracks(montage)
    track = _object(tracks, fields.get('track'), '视频轨')
    action = fields.get('track_action')
    if action in {'锁定', '解锁'}:
        edit = {'action': 'lock', 'locked': action == '锁定'}
    else:
        if track.get('locked'):
            raise EditConflict('视频轨已锁定。')
        if action in {'显示', '隐藏'}:
            edit = {'action': 'visibility', 'visible': action == '显示'}
        else:
            destination = _object(tracks, fields.get('position'), '视频轨目标位置')
            edit = {'action': 'reorder', 'position': tracks.index(destination)}
    return {'video_track_edit': {'track_id': track['id'], **edit}}


def _remove_ranges(fields, montage):
    start, end = (_milliseconds(fields.get(key)) for key in ('start', 'end'))
    try:
        splice_intervals(_milliseconds(montage.get('duration_seconds')), start, end, 'delete')
    except ValueError as exc:
        raise EditConflict(str(exc)) from exc
    _protect_linked_scope(montage, start, end)
    return {'range_edit': {'removed_ranges_ms': [[start, end]], 'reason': '按明确指定的成片区间同步删除画面、声音和字幕。'}}


def _exposure(fields, montage):
    clip = _target(fields, montage)
    try:
        patch = VisualEffects(exposure=_number(fields.get('exposure'))).model_dump(exclude_unset=True)
    except ValueError as exc:
        raise EditConflict('曝光须在 -2 至 2 EV 之间。') from exc
    return {'clip_ids': [clip['id']], 'effects': patch}


def _replace(fields, montage):
    target = _target(fields, montage)
    asset_id, segment_id, start, end = _donor(fields, montage)
    needed = _milliseconds(target.get('source_end_seconds')) - _milliseconds(target.get('source_start_seconds'))
    if not 0 < needed <= end - start:
        raise EditConflict('已采用的素材区间不足以填满目标镜头。')
    return {'clip_id': target['id'], 'asset_id': asset_id, 'segment_id': segment_id, 'source_start_seconds': start / 1000}


def _split(fields, montage):
    clip = _target(fields, montage)
    if clip.get('linked_audio_clip_ids'):
        raise EditConflict('请先确定关联声音的拆分方式。')
    at = _milliseconds(fields.get('at'))
    start, end = (_milliseconds(clip.get(key)) for key in ('timeline_start_seconds', 'timeline_end_seconds'))
    if min(at - start, end - at) < 40:
        raise EditConflict('分割点须在镜头内，两侧至少保留0.04秒。')
    return {'clip_id': clip['id'], 'split_time_seconds': at / 1000}


def _splice_shot(fields, montage):
    clip = _target(fields, montage)
    _protect_linked_scope(montage, *_picture_window(clip), selected_clip_id=clip['id'])
    return {'clip_id': clip['id']}


def _delete(fields, montage):
    if len(montage.get('clips', [])) <= 1:
        raise EditConflict('不能删除成片的全部内容。')
    return _splice_shot(fields, montage)


def _insert(fields, montage):
    anchor = _target(fields, montage, allow_locked=True)
    _, at = _picture_window(anchor)
    _protect_linked_scope(montage, at, at, selected_clip_id=anchor['id'])
    asset_id, segment_id, start, end = _donor(fields, montage)
    if end - start < 40:
        raise EditConflict('插入的镜头至少需要0.04秒素材。')
    return {'clip_id': anchor['id'], 'asset_id': asset_id, 'segment_id': segment_id, 'source_start_seconds': start / 1000}


def _playhead(fields, montage):
    asset_id, segment_id, start, end = _donor(fields, montage)
    duration = _milliseconds(montage.get('duration_seconds'))
    overwrite = 'end' in fields
    at = _milliseconds(fields.get('start' if overwrite else 'at'))
    if not 0 <= at <= duration or end - start < 40:
        raise EditConflict('请检查成片位置和素材区间。')
    result = {'asset_id': asset_id, 'segment_id': segment_id, 'source_start_seconds': start / 1000,
              'source_end_seconds': end / 1000, 'playhead_seconds': at / 1000}
    stop = at
    try:
        playhead_anchor_index([_picture_window(c) for c in montage['clips']], at, duration)
    except ValueError as exc:
        raise EditConflict(str(exc)) from exc
    if overwrite:
        stop = _milliseconds(fields.get('end'))
        if not at < stop <= duration:
            raise EditConflict('覆盖结束点须晚于播放头且位于成片内。')
        if stop - at != end - start and not fields.get('ripple'):
            raise EditConflict('素材时长与覆盖区间不同，请明确是否同步移动后续内容。')
        result['overwrite_end_seconds'] = stop / 1000
    _protect_linked_scope(montage, at, stop)
    return result


def _linked_speed(fields, montage):
    clip = _target(fields, montage)
    rate = _number(fields.get('rate'))
    if not .25 <= rate <= 4 or rate == 1:
        raise EditConflict('关联倍速须为0.25至4且不同于1。')
    start, end = _picture_window(clip)
    if round((end - start) / rate) < 40:
        raise EditConflict('变速后镜头至少保留0.04秒。')
    _protect_linked_scope(montage, start, end, selected_clip_id=clip['id'])
    return {'clip_id': clip['id'], 'playback_rate': rate}


_TIMELINE_BINDINGS = {
    'EditVideoTrack': (_video_track, (
        rf'(?P<track_action>显示|隐藏|锁定|解锁)\s*{_TRACK}',
        rf'{_TRACK}\s*(?P<track_action>显示|隐藏|锁定|解锁)',
        rf'{_TRACK}\s*(?:移到|移动到)第\s*(?P<position>{ORDINAL_NUMBER})\s*(?:位|层)',
    )),
    'RemoveTimelineRanges': (_remove_ranges, (rf'联动删除成片\s*(?:从\s*)?{_RANGE}(?:的区间)?',)),
    'AdjustVisualEffects': (_exposure, (
        rf'{_SHOT}的?(?:画面)?曝光(?:设为|改为|调到)\s*(?P<exposure>{_NUMBER})\s*(?i:EV|档)',
    )),
    'ReplaceClip': (_replace, (rf'用\s*{_DONOR}\s*替换\s*{_SHOT}', rf'{_SHOT}\s*(?:换成|替换为)\s*{_DONOR}')),
    'SplitClip': (_split, (rf'{_SHOT}\s*在成片(?:第\s*)?(?P<at>{_NUMBER})\s*秒\s*(?:切开|分割)',)),
    'DeleteClip': (_delete, (rf'(?P<confirmed>确认)?(?:联动)?删除\s*{_SHOT}{_TOGETHER}',)),
    'DuplicateClip': (_splice_shot, (rf'(?:联动)?复制\s*{_SHOT}{_TOGETHER}',)),
    'InsertClip': (_insert, (rf'在\s*{_SHOT}后\s*插入\s*{_DONOR}',)),
    'InsertClipAtPlayhead': (_playhead, (rf'在成片(?:第\s*)?(?P<at>{_NUMBER})\s*秒\s*插入\s*{_DONOR}',)),
    'OverwriteClipAtPlayhead': (_playhead, (
        rf'用\s*{_DONOR}\s*覆盖成片\s*(?:从\s*)?{_RANGE}(?P<ripple>并同步移动后续内容)?',
    )),
    'ChangeLinkedSpeed': (_linked_speed, (
        rf'{_SHOT}{_TOGETHER}\s*(?:按当前速度)?再变速\s*(?P<rate>{_NUMBER})\s*倍',
    )),
}
TIMELINE_FORMS: dict[str, tuple[str, ...]] = {operation: forms for operation, (_, forms) in _TIMELINE_BINDINGS.items()}


def bind_timeline(operation: str, fields: dict, montage: dict) -> dict:
    binding = _TIMELINE_BINDINGS.get(operation)
    if binding is None:
        raise EditConflict('无法识别这项时间线修改。')
    if montage.get('status') == 'rendering':
        raise EditConflict('作品正在制作。')
    binder, _ = binding
    return binder(fields, montage)
