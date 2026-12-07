import pytest

from app.creation.editing.picture import EditConflict
from test_clip_lock_restore_instruction import database, instruction, save, state  # noqa: F401


def test_closing_title_restore_binds_original_and_preserves_other_edits(state):
    layer = {'kind': 'text', 'id': 'title', 'text': '为每位客户生成合同',
             'start_seconds': 3., 'end_seconds': 4., 'x': .5, 'y': .85,
             'font_size': 64, 'font_family': 'PingFang SC', 'width': .8, 'color': '#FFFFFF'}
    original = save(state, 'EditGraphicOverlay', overlay_action='add', graphic_overlay=layer)
    later = save(state, 'ChangeCrop', clip_id='second-clip', fit_mode='fill', crop_x=.2, crop_y=.8)
    message = '撤销刚才添加的片尾文字，保留第一镜头的缩放和第二段的音量。'
    command, options = instruction(state, message, original.operation)
    # The human did not provide an internal operation ID.
    options['target_operation_id'] = None
    undone = state.restore.execute(command, **options)
    assert not undone.montage.graphic_overlays
    assert undone.montage.clips == later.montage.clips
    assert undone.montage.audio_timeline == later.montage.audio_timeline
    assert undone.restore_request['target_operation_id'] == original.operation.id
    assert state.restore.execute(command, **options).operation.id == undone.operation.id
    command, options = instruction(state, '恢复刚才撤销的片尾文字。', original.operation, redo=True)
    restored = state.restore.execute(command, **options)
    assert restored.montage.graphic_overlays == original.montage.graphic_overlays
    for unsafe in ('不要撤销片尾文字', '撤销片尾文字，并删除第二镜头', '撤销片尾文字，保留画面并降低音量'):
        command, options = instruction(state, unsafe, original.operation)
        before = database(state)
        with pytest.raises((ValueError, EditConflict)):
            state.restore.execute(command, **options)
        assert database(state) == before
    command, options = instruction(state, message, later.operation)
    with pytest.raises(EditConflict):
        state.restore.execute(command, **options)
