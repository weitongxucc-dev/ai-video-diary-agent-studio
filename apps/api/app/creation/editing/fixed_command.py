"""Closed commands with one possible edit. Planning never submits a preview or a job."""
from app.creation.editing.command_compile import FixedCommand, canvas_request, display_request
from app.creation.editing.fixed_audio import compile_fixed_audio
from app.creation.editing.fixed_shot import compile_fixed_shot
from app.creation.editing.picture import EditConflict
from app.creation.editing.subtitles import subtitle_display_selection


def compile_fixed_command(stage, message, montage, read_tracks):
    """Reuse the editor's typed requests. Refuse invalid values before consuming the draft."""
    plan = _compile_display(stage, message, montage, read_tracks)
    if plan is None and stage in ('montage', 'review'):
        plan = (_compile_canvas(stage, message, montage) or compile_fixed_audio(message, montage)
                or compile_fixed_shot(message, montage))
    return plan


def _compile_display(stage, message, montage, read_tracks):
    action = display_request(stage, message)
    if not action:
        return None
    tracks = read_tracks()
    if not tracks:
        raise EditConflict('当前没有字幕轨。')
    selected = subtitle_display_selection(tracks, action.subtitle_display)
    unchanged = all(track.style.get('enabled', True) == selected[track.id] for track in tracks)
    return FixedCommand(action, message.rstrip('！。'), montage, unchanged, visibility=selected)


def _compile_canvas(stage, message, montage):
    action = canvas_request(stage, message)
    if not action:
        return None
    clips = montage['clips']
    unchanged = (montage['aspect_ratio'] == action.aspect_ratio
                 and (not action.fit_mode or all(clip['fit_mode'] == action.fit_mode for clip in clips)))
    if not unchanged and any(clip['locked'] for clip in clips):
        raise EditConflict('画幅调整会影响锁定的镜头。')
    expected = {**montage, 'aspect_ratio': action.aspect_ratio}
    if action.fit_mode:
        expected['clips'] = [dict(clip, fit_mode=action.fit_mode) for clip in clips]
    return FixedCommand(action, f'画幅调整为 {action.aspect_ratio}', expected, unchanged)
