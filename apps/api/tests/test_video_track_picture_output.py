from dataclasses import replace
from types import SimpleNamespace

import pytest

from app.creation.assembly_manifest import iter_picture_windows
from app.media.video_track_picture import track_picture_spans
from app.montage import (CreationTaskMontagePlan, MontageClip, MontageRenderer,
                         _picture_window_input, serial_picture_command)


def make_plan(tmp_path):
    def clip(identifier, track, start, end, source_start):
        path = tmp_path / f'{identifier}.mp4'
        # These tests inspect commands and clocks. No decoder reads the placeholder.
        path.touch()
        return MontageClip(id=identifier, cue_id='cue', asset_id=identifier, segment_id=identifier,
            source_path=str(path), source_start_seconds=source_start, source_end_seconds=source_start+end-start,
            timeline_start_seconds=start, timeline_end_seconds=end, match_score=1, match_reasons=[], needs_confirmation=False,
            video_track_id=track)
    plan = CreationTaskMontagePlan(id='montage', workspace_id='w', task_id='task', script_id='s', script_title='',
        status='ready', cues=[], clips=[clip('long', 'v1', 0, 4, 2), clip('short', 'v2', 1, 3, 7)],
        duration_seconds=4, low_confidence_clip_count=0)
    return plan


def test_visible_upper_track_interrupts_lower_clock_and_both_renderers_keep_audio(tmp_path):
    plan = make_plan(tmp_path)
    lower, upper = plan.clips
    identities = {clip.source_path: {'asset': clip.asset_id} for clip in plan.clips}
    windows = list(iter_picture_windows(plan, source_identities=identities, max_frames_per_unit=300))
    assert [(window.clip.id, window.timeline_start_frame, window.timeline_end_frame,
             window.first_frame_in_clip, window.last_frame_in_clip) for window in windows] == [
        ('long', 0, 30, 0, 30), ('short', 30, 90, 0, 60), ('long', 90, 120, 90, 120)]
    command = MontageRenderer(tmp_path).build_command(plan, tmp_path/'narration.wav', tmp_path/'delivery.mp4', [], subtitle_intervals=[])
    assert [command[i+1] for i, arg in enumerate(command) if arg == '-i'] == [
        lower.source_path, upper.source_path, lower.source_path, str(tmp_path/'narration.wav')]
    assert 'trim=start_frame=90:end_frame=120' in command[command.index('-filter_complex')+1]
    assert command[command.index('-af')-1] == '3:a:0'
    assert command[-4:-2] == ['4.0000000000', '-movflags']
    serial = serial_picture_command(lower, tmp_path/'long.mp4', tmp_path/'slice.nut',
        size=(1080,1920), frames=30, first_frame=90, threads=1, max_bytes=1000000)
    assert 'trim=start_frame=90:end_frame=120' in serial[serial.index('-vf')+1]
    plan.video_tracks[1] = replace(plan.video_tracks[1], locked=True)
    assert windows == list(iter_picture_windows(plan, source_identities=identities, max_frames_per_unit=300))
    plan.video_tracks.reverse()
    assert [(s.clip.id, s.start, s.end) for s in track_picture_spans(plan)] == [('long', 0, 120)]


def test_visibility_creates_black_windows_with_no_media_source_or_audio_change(tmp_path):
    plan = make_plan(tmp_path)
    plan.video_tracks[0] = replace(plan.video_tracks[0], visible=False)
    identities = {plan.clips[1].source_path: {'asset': 'short'}}
    windows = list(iter_picture_windows(plan, source_identities=identities, max_frames_per_unit=100))
    assert [(w.clip and w.clip.id, w.timeline_start_frame, w.timeline_end_frame) for w in windows] == [
        (None, 0, 30), ('short', 30, 90), (None, 90, 120)]
    window = windows[0]
    context = SimpleNamespace(threads=1, check=lambda: None)
    command, size, filters = _picture_window_input(window, None, context)
    assert command[-4:] == ['-f', 'lavfi', '-i', 'color=c=black:s=1080x1920:r=30']
    assert filters == 'null,trim=start_frame=0:end_frame=30,setpts=PTS-STARTPTS'
    plan.video_tracks[1] = replace(plan.video_tracks[1], visible=False)
    audio = tmp_path/'narration.wav'
    command = MontageRenderer(tmp_path).build_command(plan, audio, tmp_path/'delivery.mp4', [], subtitle_intervals=[])
    assert [command[i+1] for i, arg in enumerate(command) if arg == '-i'] == ['color=c=black:s=1080x1920:r=30', str(audio)]
    assert command[command.index('-af')-1] == '1:a:0'
    assert command[-4:-2] == ['4.0000000000', '-movflags']
    with pytest.raises(ValueError, match='不接受媒体来源'):
        _picture_window_input(window, tmp_path/'short.mp4', context)
