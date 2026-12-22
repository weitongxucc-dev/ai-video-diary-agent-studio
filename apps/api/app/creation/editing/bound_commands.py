"""Bind one whole instruction to the same typed action as the precision editor."""
from dataclasses import dataclass
import re
from uuid import NAMESPACE_URL, uuid5

from app.creation.editing.command_compile import ORDINAL_NUMBER, edit_index
from app.creation.editing.fixed_edit_policy import EXACT_EDIT_POLICY, fixed_edit_rule
from app.creation.editing.picture import EditConflict
from app.creation.editing.subtitle_changes import SubtitleContentChange, calculate_subtitle_content
from app.creation.editing.timeline_bindings import TIMELINE_FORMS, bind_timeline, timeline_satisfied
from app.schemas import CreationTaskExactEditRequest

_SECONDS = r'[0-9]+(?:\.[0-9]{1,3})?'
_INTERVAL = rf'(?P<start>{_SECONDS})秒?\s*(?:到|至|[-–])\s*(?P<end>{_SECONDS})秒'
_LANGUAGE = r'(?P<language>中文|英文)?'
_CUE = rf'第(?P<index>{ORDINAL_NUMBER})条{_LANGUAGE}字幕'
# Paired delimiters prevent a trailing instruction from becoming part of the literal.
_LITERAL = r'(?:“[^“”\r\n]+”|「[^「」\r\n]+」|"[^"\r\n]+")'
_TEXT = rf'(?P<text>{_LITERAL})'
BOUND_FORMS = {
    **TIMELINE_FORMS,
    'EditGraphicOverlay': (rf'(?:在)?{_INTERVAL}[，,]?添加(?:文字)?标题{_TEXT}',),
    'AddFirstSubtitleCue': (rf'(?:在)?{_INTERVAL}[，,]?添加(?:首条|第一条){_LANGUAGE}字幕{_TEXT}',),
    'ReplaceSubtitleText': (
        rf'(?:将|把)?(?:全部|整轨|所有){_LANGUAGE}字幕中(?:的)?(?P<find>{_LITERAL})(?:都)?(?:换成|替换为|改为){_TEXT}',),
    'SplitSubtitleCue': (rf'{_CUE}在第(?P<offset>{ORDINAL_NUMBER})个字后[，,]?按(?P<time>{_SECONDS})秒拆分',),
    'MergeSubtitleCue': (rf'{_CUE}(?:与|和)下一条合并', rf'合并{_CUE}(?:与|和)下一条'),
    'DeleteSubtitleCue': (rf'(?P<confirmed>确认)?删除{_CUE}',),
    'GenerateCoverFromFrame': (
        rf'(?:从|用)成片第?(?P<time>{_SECONDS})秒(?:的)?画面生成封面[，,]标题(?:为)?{_TEXT}(?:[，,]标题(?:放在|在)(?P<position>中部|底部))?',),
}
_PREFIX = r'(?:请|帮我|麻烦你)?\s*(?:把|将)?\s*'
# These complete utterances name a control but omit its object, scope or value.
# Use only full matches after all compilers declined. An extra clause or a
# creative brief stays intact for the normal task path.
_OBJECT = rf'(?:第\s*{ORDINAL_NUMBER}\s*(?:个|条|句)?\s*)?(?:镜头|视频轨|(?:中文|英文)?字幕)'
_INCOMPLETE = re.compile(
    _PREFIX + rf'(?:'
    rf'(?:确认)?(?:联动)?(?:复制|删除|拆分|分割|切开|合并|插入|替换|覆盖|锁定|解锁|显示|隐藏){_OBJECT}'
    rf'|{_OBJECT}(?:后插入|替换为|加速|减速|的?(?:画面速度|原片起点|曝光)(?:设为|改为)?|在第{ORDINAL_NUMBER}个字后拆分)'
    rf'|(?:在成片)?第?{_SECONDS}秒(?:插入|覆盖|生成封面)'
    rf'|从成片第?{_SECONDS}秒的?画面生成封面'
    rf'|在{_INTERVAL}添加(?:首条|第一条)?(?:中文|英文)?(?:字幕|文字标题|标题)'
    rf'|(?:全部|整轨|所有)(?:中文|英文)?字幕中的?{_LITERAL}(?:都)?(?:换成|替换为|改为)'
    rf')[。！!]?'
)


def needs_edit_details(message):
    return bool(_INCOMPLETE.fullmatch(message.strip()))


_PATTERNS = tuple(
    (op, re.compile(_PREFIX + r'(?:' + form + r')[。！!]?'))
    for op, forms in BOUND_FORMS.items() for form in forms
)


@dataclass(frozen=True)
class BoundCommand:
    action: dict
    description: str
    target: str
    confirm: bool = False
    unchanged: bool = False
    subtitles: SubtitleContentChange | None = None


def _ordinal(value):
    index = edit_index(value)
    if index is None or index < 0:
        raise EditConflict('请检查序号。')
    return index


def _caption(operation, fields, tracks, montage):
    language = {'中文': 'zh-CN', '英文': 'en-US'}.get(fields.get('language'))
    if operation == 'AddFirstSubtitleCue':
        if not language or tracks or montage.get('cues'):
            raise EditConflict('请检查首条字幕的语言和当前字幕轨。')
        return {'language': language}, None
    eligible = [track for track in tracks if not language or track.language == language]
    if len(eligible) != 1 or eligible[0].status != 'valid':
        raise EditConflict('请明确要修改的字幕轨。')
    track = eligible[0]
    values = {'track_id': track.id}
    if 'find' in fields:
        values.update(find_text=fields['find'][1:-1], replacement_text=fields['text'][1:-1])
    else:
        index = _ordinal(fields['index'])
        cues = sorted(track.cues, key=lambda cue: cue.start_seconds)
        if index >= len(cues):
            raise EditConflict('请核对字幕序号和删除范围。')
        values['cue_id'] = cues[index].id
        if 'offset' in fields:
            values.update(split_offset=_ordinal(fields['offset']) + 1, split_time_seconds=float(fields['time']))
    change = calculate_subtitle_content(tracks, operation, values, montage['duration_seconds'])
    if len(change.changed_tracks) != 1 or 1 + len(change.retained_tracks) != len(tracks):
        raise EditConflict('这项修改会影响其他语言的字幕，请先核对。')
    return values, change


def _bind(operation, fields, version, read_tracks):
    montage = version.snapshot['montage']
    if operation in TIMELINE_FORMS:
        return bind_timeline(operation, fields, montage), None
    text = fields.get('text', '')[1:-1]
    if 'text' in fields and (not text or text != text.strip()):
        raise EditConflict('请检查文字。')
    if operation == 'GenerateCoverFromFrame':
        time = float(fields['time'])
        if not montage.get('output_path') or montage['status'] != 'rendered' or time >= montage['duration_seconds']:
            raise EditConflict('请选择可用成片中的画面。')
        return dict(frame_time_seconds=time, title=text,
                    title_position='center' if fields['position'] == '中部' else 'bottom'), None
    span = {}
    if 'start' in fields:
        start, end = float(fields['start']), float(fields['end'])
        if not 0 <= start < end <= montage['duration_seconds']:
            raise EditConflict('请核对起止时间。')
        span = dict(start_seconds=start, end_seconds=end, text=text)
    if operation == 'EditGraphicOverlay':
        # The same source version and instruction must bind the same graphic on cold read.
        key = uuid5(NAMESPACE_URL, f'yaohe:title:{version.id}:{start}:{end}:{text}')
        return dict(overlay_action='add', graphic_overlay=dict(kind='text', id=f'overlay_{key.hex}', **span)), None
    values, change = _caption(operation, fields, read_tracks(), montage)
    return {**span, **values}, change


def bind_command(message, version, read_tracks, *, read_asset=None, recorded_revision=None):
    text = message.strip()
    matched = [(op, m.groupdict()) for op, pattern in _PATTERNS if (m := pattern.fullmatch(text))]
    if not matched:
        return None
    if len(matched) != 1:
        raise EditConflict('请明确唯一修改。')
    operation, fields = matched[0]
    values, subtitles = _bind(operation, fields, version, read_tracks)
    # Only live admission reads the material. Replay is pinned to the sealed revision.
    if 'donor' in fields and read_asset is not None:
        asset = read_asset(values['asset_id'])
        segment = next((s for s in asset.segments if s.id == values['segment_id']), None)
        donor = version.snapshot['montage']['clips'][_ordinal(fields['donor'])]
        if (not segment or segment.start_seconds > donor['source_start_seconds'] + .0005
                or segment.end_seconds < donor['source_end_seconds'] - .0005
                or operation == 'InsertClip' and round(segment.end_seconds * 1000) != round(donor['source_end_seconds'] * 1000)):
            raise EditConflict('请重新选择素材区间。')
        recorded_revision = asset.updated_at
    if operation == 'ReplaceClip':
        if not recorded_revision:
            raise EditConflict('请核对素材版本。')
        values['expected_replacement_asset_updated_at'] = recorded_revision
    request = CreationTaskExactEditRequest(operation_type=operation, **values)
    action = request.action_values()
    if operation == 'ReplaceClip':
        action.update(request.model_dump(mode='json', include={'expected_replacement_asset_updated_at'}))
    rule = fixed_edit_rule(action, admission=True)
    if not rule or rule.journal != 'bound' or not EXACT_EDIT_POLICY[operation].required <= action.keys():
        raise EditConflict('请核对修改内容。')
    confirm = 'confirmed' in fields and not fields['confirmed']
    target = next((f'{prefix}:{action[key]}' for key, prefix in (
        ('cue_id', 'cue'), ('track_id', 'subtitle-track'), ('clip_id', 'clip')
    ) if key in action), f'timeline:{version.id}')
    unchanged = timeline_satisfied(action, version.snapshot['montage'])
    return BoundCommand(action, '按要求修改当前剪辑', target, confirm, unchanged, subtitles)
