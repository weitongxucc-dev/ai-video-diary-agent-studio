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


def test_unrelated_upper_clip_preserves_visible_dissolve_and_rejects_occlusion(tmp_path, granted_montage_renderer, monkeypatch):
    import subprocess
    from app.montage import NarrationCue
    from app.video_tracks import TrackMove, TrackVisibility, VideoTrackConflict, edit_video_track

    monkeypatch.setattr("app.montage.canvas_size", lambda _: (64, 64))
    clips = []
    for index, color in enumerate(("red", "lime", "blue")):
        path = tmp_path / f"{color}.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color={color}:s=64x64:r=30:d=2",
                        "-c:v", "libx264", str(path)], check=True)
        clips.append(MontageClip(color, "cue", color, color, str(path), 0, 1, index, index + 1, 1, [], False,
                                 transition_in_seconds=.4 if index == 1 else 0))
    plan = CreationTaskMontagePlan("plan", "w", "t", "s", "", "ready", [NarrationCue("cue", "s", "", 3)],
        clips, 3, 0, narration_audio_path="narration://artifact/test")
    upper = TrackMove(action="move", track_id="v1", destination_track_id="v2", clip_id="blue", timeline_start_ms=1750)
    visible = edit_video_track(plan, upper)
    hidden = edit_video_track(visible, TrackVisibility(action="visibility", track_id="v2", visible=False))
    overlapping = upper.model_copy(update={"track_id": "v2", "timeline_start_ms": 1200})
    with pytest.raises(VideoTrackConflict, match="1.000–1.400"):
        edit_video_track(visible, overlapping)
    underneath = edit_video_track(hidden, overlapping)
    with pytest.raises(VideoTrackConflict, match="1.000–1.400"):
        edit_video_track(underneath, TrackVisibility(action="visibility", track_id="v2", visible=True))

    voice = tmp_path / "voice.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=3", str(voice)], check=True)
    tracks = []
    for name, candidate in (("visible", visible), ("hidden", hidden)):
        target = tmp_path / name
        MontageRenderer(tmp_path).render(candidate, voice, job_staging_path=target, subtitle_tracks=[])
        output = target / "preview.mp4"
        raw = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(output), "-vf", "scale=1:1",
                                       "-pix_fmt", "rgb24", "-f", "rawvideo", "-an", "pipe:1"])
        pixels = list(zip(raw[::3], raw[1::3], raw[2::3]))
        assert len(pixels) == 90
        assert pixels[29][0] > 240 and pixels[42][1] > 240
        assert all(90 < channel < 170 for channel in pixels[36][:2]) and pixels[36][2] < 12
        assert pixels[55][2 if name == "visible" else 1] > 240
        if name == "hidden":
            assert max(pixels[75]) < 12
        else:
            assert pixels[75][2] > 240
        tracks.append(subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(output), "-vn", "-f", "s16le", "pipe:1"]))
    assert tracks[0] and tracks[0] == tracks[1]
