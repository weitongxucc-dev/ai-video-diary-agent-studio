from copy import deepcopy
import re

import pytest

from app.creation.editing.picture import EditConflict
from app.creation.editing.timeline_bindings import TIMELINE_FORMS, bind_timeline
from app.schemas import CreationTaskExactEditRequest


@pytest.fixture
def montage():
    first = dict(id='first', asset_id='asset-a', segment_id='segment-a', source_path='workspace://a.mp4',
                 needs_confirmation=False, timeline_start_seconds=0, timeline_end_seconds=3,
                 source_start_seconds=2, source_end_seconds=5)
    second = dict(id='second', asset_id='asset-b', segment_id='segment-b', source_path='workspace://b.mp4',
                  needs_confirmation=False, timeline_start_seconds=3, timeline_end_seconds=7,
                  source_start_seconds=20, source_end_seconds=24)
    third = dict(id='third', timeline_start_seconds=7, timeline_end_seconds=10, locked=False)
    return {'clips': [first, second, third], 'duration_seconds': 10, 'status': 'ready',
            'video_tracks': [{'id': 'foreground'}, {'id': 'background'}]}


def matches(command):
    return [(operation, match.groupdict()) for operation, forms in TIMELINE_FORMS.items() for form in forms
            if (match := re.fullmatch(rf'(?:请(?:帮我)?|帮我)?\s*(?:把|将)?\s*(?:{form})\s*[。！!]?', command))]


@pytest.mark.parametrize(('command', 'operation', 'expected'), [
    ('请隐藏第2条视频轨。', 'EditVideoTrack', {'video_track_edit': {'action': 'visibility', 'visible': False, 'track_id': 'background'}}),
    ('第2条视频轨移到第1位', 'EditVideoTrack', {'video_track_edit': {'action': 'reorder', 'position': 0, 'track_id': 'background'}}),
    ('联动删除成片从2.5秒到4秒的区间', 'RemoveTimelineRanges',
     {'range_edit': {'removed_ranges_ms': [[2500, 4000]], 'reason': '按明确指定的成片区间同步删除画面、声音和字幕。'}}),
    ('把第二个镜头的曝光设为-0.5 EV', 'AdjustVisualEffects', {'clip_ids': ['second'], 'effects': {'exposure': -.5}}),
    ('用第2个镜头已采用的素材替换第1个镜头', 'ReplaceClip',
     {'clip_id': 'first', 'asset_id': 'asset-b', 'segment_id': 'segment-b', 'source_start_seconds': 20}),
    ('第2个镜头在成片第4.2秒切开', 'SplitClip', {'clip_id': 'second', 'split_time_seconds': 4.2}),
    ('删除第2个镜头及该时段的声音和字幕', 'DeleteClip', {'clip_id': 'second'}),
    ('复制第2个镜头及该时段的声音和字幕', 'DuplicateClip', {'clip_id': 'second'}),
    ('在第1个镜头后插入第2个镜头已采用的素材片段', 'InsertClip',
     {'clip_id': 'first', 'asset_id': 'asset-b', 'segment_id': 'segment-b', 'source_start_seconds': 20}),
    ('在成片第4秒插入第2个镜头已采用的素材', 'InsertClipAtPlayhead',
     {'asset_id': 'asset-b', 'segment_id': 'segment-b', 'source_start_seconds': 20, 'source_end_seconds': 24, 'playhead_seconds': 4}),
    ('用第2个镜头已采用的素材覆盖成片第4秒到第8秒', 'OverwriteClipAtPlayhead',
     {'asset_id': 'asset-b', 'segment_id': 'segment-b', 'source_start_seconds': 20, 'source_end_seconds': 24,
      'playhead_seconds': 4, 'overwrite_end_seconds': 8}),
    ('第2个镜头连同声音和字幕按当前速度再变速2倍', 'ChangeLinkedSpeed', {'clip_id': 'second', 'playback_rate': 2}),
])
def test_exact_timeline_command_binds_the_current_objects(montage, command, operation, expected):
    (kind, fields), = matches(command)
    assert kind == operation
    before = deepcopy(montage)
    bound = bind_timeline(kind, fields, montage)
    assert bound == expected
    assert montage == before
    assert CreationTaskExactEditRequest(operation_type=kind, **bound).action_values().keys() == (bound.keys() | {'operation_type'})


@pytest.mark.parametrize('command', [
    '删除第2个镜头', '删除第2个镜头及该时段的声音和字幕，然后出片',
    '先预览第2个镜头的曝光设为0.5档', '第2个镜头的曝光设为0.5档并锁定',
    '用库存素材替换第1个镜头', '在播放头插入第2个镜头已采用的素材',
    '联动删除最安静的区间', '第2个镜头改为2倍速',
])
def test_incomplete_or_compound_request_does_not_match(command):
    assert not matches(command)


@pytest.mark.parametrize('command', [
    '删除第9个镜头及该时段的声音和字幕', '第2个镜头在成片第3.02秒切开',
    '第2个镜头在成片第4.0004秒切开', '联动删除成片从0秒到10秒',
    '联动删除成片从4秒到3秒', '第2个镜头的曝光设为5档',
    '第2个镜头连同声音和字幕按当前速度再变速1倍',
    '用第1个镜头已采用的素材替换第2个镜头',
    '在成片第11秒插入第2个镜头已采用的素材',
    '用第2个镜头已采用的素材覆盖成片第4秒到第6秒',
])
def test_fixed_request_with_unusable_values_raises_edit_conflict(montage, command):
    (operation, fields), = matches(command)
    with pytest.raises(EditConflict):
        bind_timeline(operation, fields, montage)


@pytest.mark.parametrize('missing_fact', [
    {'segment_id': None}, {'asset_id': None}, {'source_path': '/private/unregistered.mp4'},
    {'needs_confirmation': True}, {'person_render_id': 'derived-person-output'}, {'source_end_seconds': None},
])
def test_donor_must_be_an_adopted_registered_material_segment(montage, missing_fact):
    montage['clips'][1].update(missing_fact)
    (operation, fields), = matches('用第2个镜头已采用的素材替换第1个镜头')
    with pytest.raises(EditConflict):
        bind_timeline(operation, fields, montage)


def test_explicit_ripple_overwrite_preserves_both_intervals(montage):
    (operation, fields), = matches('用第2个镜头已采用的素材覆盖成片第4秒到第6秒并同步移动后续内容')
    action = bind_timeline(operation, fields, montage)
    assert (action['playhead_seconds'], action['overwrite_end_seconds']) == (4, 6)
    assert (action['source_start_seconds'], action['source_end_seconds']) == (20, 24)


def test_legacy_video_tracks_use_the_exact_edit_defaults(montage):
    montage.pop('video_tracks')
    (operation, fields), = matches('锁定第2条视频轨')
    assert bind_timeline(operation, fields, montage) == {'video_track_edit': {'track_id': 'v2', 'action': 'lock', 'locked': True}}


@pytest.mark.parametrize(('command', 'overlap'), [
    ('确认删除第2个镜头及该时段的声音和字幕', (4, 5)),
    ('复制第2个镜头及该时段的声音和字幕', (4, 5)),
    ('第2个镜头连同声音和字幕按当前速度再变速2倍', (4, 5)),
    ('联动删除成片从3秒到5秒的区间', (4, 5)),
    ('在第1个镜头后插入第2个镜头已采用的素材片段', (2, 4)),
    ('在成片第4秒插入第2个镜头已采用的素材', (3, 5)),
    ('用第2个镜头已采用的素材覆盖成片第4秒到第8秒', (5, 6)),
    ('用第2个镜头已采用的素材覆盖成片第4秒到第6秒并同步移动后续内容', (5, 6)),
])
@pytest.mark.parametrize('layer', ['picture', 'graphic'])
def test_linked_command_refuses_unmentioned_layers_in_the_affected_window(montage, command, overlap, layer):
    start, end = overlap
    if layer == 'picture':
        montage['clips'].append({'id': 'overlapping', 'video_track_id': 'v2',
                                 'timeline_start_seconds': start, 'timeline_end_seconds': end})
    else:
        montage['graphic_overlays'] = [{'id': 'title', 'start_seconds': start, 'end_seconds': end}]
    (operation, fields), = matches(command)
    with pytest.raises(EditConflict):
        bind_timeline(operation, fields, montage)


def test_linked_command_allows_layers_that_only_touch_the_window(montage):
    montage['clips'].append({'id': 'following', 'video_track_id': 'v2',
                             'timeline_start_seconds': 7, 'timeline_end_seconds': 9})
    montage['graphic_overlays'] = [{'id': 'before', 'start_seconds': 1, 'end_seconds': 3},
                                   {'id': 'after', 'start_seconds': 7, 'end_seconds': 9}]
    (operation, fields), = matches('确认删除第2个镜头及该时段的声音和字幕')
    assert bind_timeline(operation, fields, montage) == {'clip_id': 'second'}


def test_linked_scope_conflict_stays_in_pre_submit_local_admission(montage):
    from types import SimpleNamespace
    from app.assistant.local_edit import resolve_local_edit
    from app.assistant.turn_admission_use_case import TurnRejected

    montage['clips'].append({'id': 'overlapping', 'video_track_id': 'v2',
                             'timeline_start_seconds': 4, 'timeline_end_seconds': 5})
    version = SimpleNamespace(id='v1', sequence=1, task_id='task', workspace_id='workspace', snapshot={'montage': montage})
    context = {'stage': 'montage', 'task_id': 'task', 'expected_timeline_version_id': 'v1', 'expected_timeline_sequence': 1,
               'target_snapshot': {'timeline_version_id': 'v1', 'timeline_sequence': 1}}
    with pytest.raises(TurnRejected) as caught:
        resolve_local_edit('确认删除第2个镜头及该时段的声音和字幕', context, version,
                           read_tracks=lambda: pytest.fail('scope rejection does not load subtitles'))
    assert caught.value.status_code == 422
    assert caught.value.detail['submission_effect'] == 'not_submitted'


def test_unbound_playhead_and_audio_links_are_rejected_before_submission(montage):
    montage['clips'][0]['timeline_end_seconds'] = 2
    montage['clips'][1]['linked_audio_clip_ids'] = ['original']
    for command in ('在成片第2.5秒插入第2个镜头已采用的素材', '第2个镜头在成片第4秒切开'):
        (operation, fields), = matches(command)
        with pytest.raises(EditConflict):
            bind_timeline(operation, fields, montage)
