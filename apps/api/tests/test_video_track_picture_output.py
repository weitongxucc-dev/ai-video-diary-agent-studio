from dataclasses import replace
import sys
from types import SimpleNamespace

import pytest

from app.creation.assembly_manifest import iter_picture_windows
from app.host_resource_probes import HostResourceDecision, HostResourceProbe
from app.media.video_track_picture import track_picture_spans
from app.montage import (CreationTaskMontagePlan, MontageClip, MontageRenderer,
                         _picture_window_input, serial_picture_command)


class _PortableRenderProbe(HostResourceProbe):
    def admit(self, request):
        if self.budget.cpu_render.exceeds_picture_limits(request.resources, request.resources["timeout_seconds"]):
            return HostResourceDecision(False, dict(request.resources), {}, "declared_resources_exceed_budget")
        return HostResourceDecision(True, dict(request.resources), {}, None)

    def continue_unit(self, grant):
        return True

    def released(self, grant):
        return True

    def scene_runtime_limits(self, grant, *, purpose=None):
        # Keep the grant's process and memory limits without Darwin scheduling.
        limits = super().scene_runtime_limits(grant, purpose=purpose)
        return replace(limits, cpu_policy=None) if limits is not None else None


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
    command, size, filters = _picture_window_input(window, None, threads=1)
    assert command[-4:] == ['-f', 'lavfi', '-i', 'color=c=black:s=1080x1920:r=30']
    assert filters == 'null,trim=start_frame=0:end_frame=30,setpts=PTS-STARTPTS'
    plan.video_tracks[1] = replace(plan.video_tracks[1], visible=False)
    audio = tmp_path/'narration.wav'
    command = MontageRenderer(tmp_path).build_command(plan, audio, tmp_path/'delivery.mp4', [], subtitle_intervals=[])
    assert [command[i+1] for i, arg in enumerate(command) if arg == '-i'] == ['color=c=black:s=1080x1920:r=30', str(audio)]
    assert command[command.index('-af')-1] == '1:a:0'
    assert command[-4:-2] == ['4.0000000000', '-movflags']
    with pytest.raises(ValueError, match='不接受媒体来源'):
        _picture_window_input(window, tmp_path/'short.mp4', threads=1)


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


def test_overlay_plan_preserves_order_gaps_and_replacement_barriers(tmp_path):
    from app.media.video_track_picture import picture_composition_plan, render_picture_count
    from app.montage import creation_task_montage_plan_from_payload, creation_task_montage_plan_to_payload
    from app.video_tracks import VideoTrack

    plan = make_plan(tmp_path)
    original = creation_task_montage_plan_to_payload(plan)
    assert all('layout' not in item and 'compositing' not in item for item in original['clips'])
    plan = creation_task_montage_plan_from_payload(original)
    lower, upper = plan.clips
    upper.compositing = 'overlay'
    upper.layout = dict(x=.5, y=0, width=.5, height=.5, opacity=.5)
    plan.video_tracks.append(VideoTrack('v3', '视频 3'))
    plan.clips.insert(0, replace(upper, id='cap', video_track_id='v3', timeline_start_seconds=1.5,
                                 timeline_end_seconds=2.5))
    plan.duration_seconds = 4.5
    plan = creation_task_montage_plan_from_payload(creation_task_montage_plan_to_payload(plan))
    assert plan.clips[-1].layout == upper.layout
    assert picture_composition_plan(plan) == [
        dict(start_frame=0, end_frame=30, clip_ids=['long']),
        dict(start_frame=30, end_frame=45, clip_ids=['long', 'short']),
        dict(start_frame=45, end_frame=75, clip_ids=['long', 'short', 'cap']),
        dict(start_frame=75, end_frame=90, clip_ids=['long', 'short']),
        dict(start_frame=90, end_frame=120, clip_ids=['long']),
        dict(start_frame=120, end_frame=135, clip_ids=[])]
    assert render_picture_count(plan) == 10
    plan.clips[-1].compositing = 'replace'
    plan.clips[-1].layout = None
    assert picture_composition_plan(plan)[2]['clip_ids'] == ['short', 'cap']
    plan.video_tracks[1] = replace(plan.video_tracks[1], visible=False)
    assert picture_composition_plan(plan)[1]['clip_ids'] == ['long', 'cap']
    plan.video_tracks.reverse()
    assert picture_composition_plan(plan) == [dict(start_frame=0, end_frame=120, clip_ids=['long']),
                                               dict(start_frame=120, end_frame=135, clip_ids=[])]


def test_fragment_seals_overlay_and_renderer_requires_grant(tmp_path):
    plan = make_plan(tmp_path)
    plan.clips[1].compositing = 'overlay'
    with pytest.raises(PermissionError):
        MontageRenderer(tmp_path).render(plan, None, job_staging_path=tmp_path)
    identities = {clip.source_path: clip.id for clip in plan.clips}
    def windows():
        return list(iter_picture_windows(plan, source_identities=identities, max_frames_per_unit=90))
    before, middle, after = windows()
    assert [clip.id for clip in middle.clips] == ['long', 'short']
    assert middle.frame_count == 60
    identities[plan.clips[1].source_path] = 'revised'
    assert windows()[1].id != middle.id and windows()[0] == before
    identities[plan.clips[1].source_path] = 'short'
    plan.clips[1].layout = dict(x=.25, y=0, width=.75, height=1, opacity=.4)
    assert windows()[1].id != middle.id and windows()[-1] == after
    plan.video_tracks[0] = replace(plan.video_tracks[0], visible=False)
    assert windows()[1].clips[0] is None
    plan.video_tracks[0] = replace(plan.video_tracks[0], visible=True)
    plan.video_tracks[1] = replace(plan.video_tracks[1], visible=False)
    assert next(iter_picture_windows(plan, source_identities=identities, max_frames_per_unit=1)).clip.id == 'long'


@pytest.mark.parametrize('change', [dict(width=0), dict(x=.6), dict(opacity=1.5), dict(y=-.1),
                                    dict(height=float('nan')), dict(opacity=True), dict(extra=1)])
def test_invalid_composition_cannot_reach_renderer(tmp_path, change):
    plan = make_plan(tmp_path)
    plan.clips[1].compositing = 'overlay'
    plan.clips[1].layout = dict(x=.5, y=0, width=.5, height=.5, opacity=.5) | change
    with pytest.raises(ValueError):
        track_picture_spans(plan)


@pytest.mark.parametrize('seconds,limit,rate,first', [(1.99, 30, 1, False), (1, 29, 1, False),
                                                       (1, 59, .25, False), (1, 59, .25, True)])
def test_layered_edges_stay_in_budget_and_decode_24fps_frames(tmp_path, seconds, limit, rate, first):
    import subprocess
    from app.montage import _span_inputs
    plan = make_plan(tmp_path)
    plan.duration_seconds = seconds / rate
    plan.aspect_ratio = '1:1'
    plan.clips = [replace(clip, source_start_seconds=0, source_end_seconds=seconds,
                          timeline_start_seconds=0, timeline_end_seconds=plan.duration_seconds,
                          compositing='overlay' if i else 'replace') for i, clip in enumerate(plan.clips)]
    if first:
        lower, upper = plan.clips
        plan.clips = [replace(lower, timeline_end_seconds=2 / 30, source_end_seconds=2 / 30),
                      replace(upper, source_start_seconds=.01, source_end_seconds=seconds + .01)]
    identities = {clip.source_path: clip.id for clip in plan.clips}
    windows = list(iter_picture_windows(plan, source_identities=identities, max_frames_per_unit=limit))
    window = windows[0] if first else windows[-1]
    inputs = window.composition['inputs']
    if first:
        assert window.frame_count == 2 and float(inputs[1]['start']) == .01
        assert float(inputs[0]['duration']) <= 2 / 30 + 1e-9
    assert all(0 < float(item['duration']) <= limit / 30 for item in inputs)
    for clip, color in zip(plan.clips, ['red', 'lime']):
        subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i',f'color=c={color}:s=64x64:r=24:d={seconds + (.01 if first else 0)}',
                        '-an','-c:v','libx264',clip.source_path],check=True)
    command = ['ffmpeg','-v','error']
    _span_inputs(command, inputs, (1080,1080), lambda ref: ref, threads=1)
    frames = subprocess.check_output(command + ['-filter_complex',';'.join(window.composition['graph'])+
        ';[composed]scale=2:2[small]','-map','[small]','-an','-pix_fmt','rgb24','-f','rawvideo','pipe:1'])
    assert len(frames) == window.frame_count * 12
    assert frames[-2] > 235 and frames[-3] < 20


def test_picture_filter_retains_all_frames_at_decimal_midpoint(tmp_path):
    import subprocess
    from app.media.video_track_picture import picture_frame
    from app.visual_effects import clip_video_filters

    clip = replace(make_plan(tmp_path).clips[1], timeline_start_seconds=4.15, timeline_end_seconds=4.68,
                   source_start_seconds=0, source_end_seconds=.53, compositing='overlay')
    expected = picture_frame(clip.timeline_end_seconds) - picture_frame(clip.timeline_start_seconds)
    frames = subprocess.check_output(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=s=16x16:r=30:d=0.53',
        '-vf', clip_video_filters(clip, width=16, height=16), '-an', '-pix_fmt', 'gray', '-f', 'rawvideo', 'pipe:1'])
    assert len(frames) == expected * 16 * 16


def test_lone_inset_uses_black_canvas_and_cannot_copy(tmp_path):
    import subprocess
    from app.media.video_track_picture import picture_composition_plan
    from app.montage import probe_original_video_copy

    plan = make_plan(tmp_path)
    plan.clips = [replace(plan.clips[0], source_start_seconds=0, source_end_seconds=4)]
    clip = plan.clips[0]
    subprocess.run(['ffmpeg', '-y', '-v', 'error', '-f', 'lavfi', '-i', 'color=red:s=64x64:r=30:d=4',
                    '-an', '-c:v', 'libx264', clip.source_path], check=True)
    assert probe_original_video_copy(plan, (64, 64), clip.source_path)
    clip.compositing = 'overlay'
    clip.layout = dict(x=0, y=0, width=.5, height=.5, opacity=1)
    assert picture_composition_plan(plan) == [dict(start_frame=0, end_frame=120, clip_ids=['long'])]
    assert not probe_original_video_copy(plan, (64, 64), clip.source_path)
    command = MontageRenderer(tmp_path).build_command(plan, None, tmp_path/'out.mp4', [], [], direct=True)
    assert 'color=c=black:s=1080x1920:r=30' in command and plan.clips[0].source_path in command


@pytest.mark.parametrize('direct', [True, False])
@pytest.mark.parametrize('rounded_tail', [False, True])
def test_granted_layered_export_keeps_upper_clock_across_cut(tmp_path, direct, rounded_tail):
    import subprocess
    import time
    from app.host_resource_probes import HostBudget, HostProcessProbe, HostResourceProbe
    from app.media.video_track_picture import render_overlay_count, render_picture_count
    from app.media_encoder import DIRECT_EXPORT
    from test_host_resource_probes import _render_budget
    from test_task_media_grants import case
    from tests.host_memory_boundary import IsolatedMemoryMonitor

    plan = make_plan(tmp_path)
    plan.aspect_ratio = '1:1'
    plan.duration_seconds = 1
    lower, upper = plan.clips
    lower = replace(lower, source_start_seconds=0, source_end_seconds=.5, timeline_end_seconds=.5)
    right = replace(lower, id='right', source_path=str(tmp_path / 'right.mp4'),
                    timeline_start_seconds=.5, timeline_end_seconds=1)
    upper = replace(upper, source_start_seconds=0, source_end_seconds=1, timeline_start_seconds=0,
                    timeline_end_seconds=1, compositing='overlay',
                    layout=dict(x=.5, y=0, width=.5, height=.5, opacity=.5))
    if rounded_tail:
        lower = replace(lower, source_end_seconds=.633, timeline_end_seconds=.633)
        right = replace(right, source_end_seconds=.367, timeline_start_seconds=.633)
        upper = replace(upper, source_end_seconds=.5, timeline_start_seconds=.15, timeline_end_seconds=.65)
    plan.clips = [lower, right, upper]
    for clip, color in zip(plan.clips, ['red', 'blue', "lime,drawbox=color=white:t=fill:enable='gte(n,15)'"]):
        subprocess.run(['ffmpeg', '-y', '-v', 'error', '-f', 'lavfi', '-i',
                        'color=s=64x64:r=30:d=1:c=' + color, '-an', '-c:v', 'libx264', clip.source_path], check=True)
    repo, actor, _, _, build, media = case(tmp_path)
    resources = dict(kind='creation_render', execution_mode='cpu_ffmpeg', duration_seconds=1,
                     width_px=1080, height_px=1080, max_output_bytes=1_000_000, threads=1,
                     timeout_seconds=30, video_only=True, input_bytes=sum(p.stat().st_size for p in tmp_path.glob('*.mp4')),
                     clip_count=render_picture_count(plan), overlay_count=render_overlay_count(plan))
    if direct:
        resources['picture_export'] = DIRECT_EXPORT
    input_count = 6 if rounded_tail else 4
    assert (resources['clip_count'], resources['overlay_count']) == (input_count, 2)
    cap = replace(_render_budget(), max_width_px=1080, max_height_px=1080, max_pixel_seconds=1080**2,
                  max_input_bytes=100_000, max_clip_count=input_count, max_overlay_count=2, max_timeout_seconds=30,
                  max_process_threads=64, additional_memory_bytes=512*1024**2)
    assert replace(cap, max_overlay_count=1).exceeds_picture_limits(resources, 30)
    assert replace(cap, max_clip_count=3).exceeds_picture_limits(resources, 30)
    media.facts = lambda *_: ({'base_version_id': None, 'revision': 1}, resources)
    runtime = build(media)
    scheduler = runtime.scheduler
    scheduler.processes = HostProcessProbe()
    scheduler.resources = (HostResourceProbe if sys.platform == 'darwin' else _PortableRenderProbe)(
        repo.database_path, disk_paths=(tmp_path,),
        budget=HostBudget(100, 1, 2**63, 0, 2**63, 100_000, sample_seconds=.01, cpu_render=cap),
        memory_monitor=IsolatedMemoryMonitor())
    try:
        job = media.submit(runtime, actor, 'task', 'synthetic_media', {}, 'audio_listen')
        grant = scheduler.pick_and_grant()
        assert grant and grant.owner_id == job.id
        def checkpoint(conn, current):
            conn.execute("UPDATE job_runs SET status='succeeded' WHERE id=?", (job.id,))
            return f'video:{job.id}'
        try:
            renderer = MontageRenderer(tmp_path)
            options = dict(job_staging_path=tmp_path/'stage', subtitle_tracks=[], scheduler=scheduler, grant=grant,
                           max_output_bytes=resources['max_output_bytes'], threads=1, deadline_monotonic=time.monotonic()+30)
            if direct:
                expanded = replace(plan, clips=[lower, right, upper], graphic_overlays=[{}])
                with pytest.raises(PermissionError, match='叠层'):
                    renderer.render(expanded, None, **options)
            renderer.render(plan, None, **options)
        except BaseException:
            scheduler.fail_unit(grant, reason='picture_failed', failure_write=lambda conn, current:
                conn.execute("UPDATE job_runs SET status='failed' WHERE id=?", (job.id,)))
            raise
        scheduler.complete_unit(grant, checkpoint_database_path=repo.database_path, checkpoint_write=checkpoint)
        scheduler.assert_released(grant)
    finally:
        runtime.stop(1)

    raw = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(tmp_path/'stage'/'preview.mp4'),
                                   '-vf', 'scale=8:8', '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-an', 'pipe:1'])
    def pixel(frame, x):
        index = (frame*64 + 8 + x)*3
        return tuple(raw[index:index+3])
    assert len(raw) == 30*64*3
    if rounded_tail:
        assert pixel(18, 1)[0] > 235 and pixel(19, 1)[2] > 235
        # Frame 19 holds lime from the last allowed source frame, never white at .5s.
        assert pixel(19, 6)[0] < 20 and all(95 < value < 160 for value in pixel(19, 6)[1:])
        assert pixel(20, 6)[2] > 235 and pixel(20, 6)[1] < 20
        return
    assert pixel(14, 1)[0] > 235 and pixel(15, 1)[2] > 235
    assert all(95 < value < 160 for value in pixel(14, 6)[:2]) and pixel(14, 6)[2] < 20
    assert all(95 < value < 160 for value in pixel(15, 6)[:2]) and pixel(15, 6)[2] > 235


def test_overlay_rejects_dissolve_at_cut_and_single_source_window_replay(tmp_path):
    import json
    from dataclasses import asdict
    from app.creation.assembly_manifest import PICTURE_ASSEMBLY_VERSION, _digest
    plan = make_plan(tmp_path)
    lower, upper = plan.clips
    upper.compositing = 'overlay'
    plan.clips = [replace(lower, timeline_end_seconds=2), replace(lower, id='next', timeline_start_seconds=2,
                  transition_in_seconds=.3), upper]
    with pytest.raises(ValueError, match='叠化'):
        track_picture_spans(plan)
    plan.video_tracks[1] = replace(plan.video_tracks[1], visible=False)
    assert [span.clip.id for span in track_picture_spans(plan)] == ['long', 'next']
    plan.clips[1].transition_in_seconds = 0
    window = next(iter_picture_windows(plan, source_identities={lower.source_path: 'source'}, max_frames_per_unit=5))
    clip = json.loads(window.clip_json)
    assert 'layout' not in clip and 'compositing' not in clip
    data = asdict(window)
    del data['id']
    data['clip_json'] = json.dumps(dict(clip, compositing='overlay'))
    replay = replace(window, id=_digest({'version': PICTURE_ASSEMBLY_VERSION, **data}), **data)
    with pytest.raises(ValueError, match='叠层'):
        _picture_window_input(replay, tmp_path/'long.mp4', threads=1)


def test_portable_render_probe_admits_linux_layered_export_and_rejects_limits(tmp_path, monkeypatch):
    from app.host_resource_probes import HostBudget
    from test_host_resource_probes import _render_budget
    from tests.host_memory_boundary import IsolatedMemoryMonitor

    monkeypatch.setattr(sys, "platform", 'linux')
    probe_class = HostResourceProbe if sys.platform == 'darwin' else _PortableRenderProbe
    assert probe_class is _PortableRenderProbe
    input_count = 6
    cap = replace(_render_budget(), max_width_px=1080, max_height_px=1080, max_pixel_seconds=1080**2,
                  max_input_bytes=100_000, max_clip_count=input_count, max_overlay_count=2, max_timeout_seconds=30,
                  max_process_threads=64, additional_memory_bytes=512*1024**2)
    resources = dict(kind='creation_render', execution_mode='cpu_ffmpeg', duration_seconds=1,
                     width_px=1080, height_px=1080, max_output_bytes=1_000_000, threads=1,
                     timeout_seconds=30, video_only=True, input_bytes=65_536,
                     clip_count=input_count, overlay_count=2)
    probe = probe_class(tmp_path / 'studio.sqlite', disk_paths=(tmp_path,),
        budget=HostBudget(100, 1, 2**63, 0, 2**63, 100_000, sample_seconds=.01, cpu_render=cap),
        memory_monitor=IsolatedMemoryMonitor())
    decision = probe.admit(SimpleNamespace(resources=resources))
    assert decision == HostResourceDecision(True, resources, {}, None)
    assert decision.declared is not resources
    for change in (dict(overlay_count=3), dict(clip_count=input_count + 1), dict(width_px=1920),
                   dict(timeout_seconds=31), dict(max_output_bytes=1_000_001)):
        rejected = probe.admit(SimpleNamespace(resources={**resources, **change}))
        assert rejected.verdict is False and rejected.reason == 'declared_resources_exceed_budget'
    assert probe.continue_unit(SimpleNamespace()) is True
    assert probe.released(SimpleNamespace()) is True
    monkeypatch.setattr(probe, '_grant_resources', lambda _grant: resources)
    limits = probe.scene_runtime_limits(SimpleNamespace())
    assert limits.max_process_rss_bytes == cap.additional_memory_bytes == 512*1024**2
    assert limits.max_process_threads == cap.max_process_threads == 64
    assert limits.min_host_available_memory_bytes == 1
    assert limits.sample_seconds == .01
    assert limits.collect_cpu is True
    assert limits.cpu_policy is None
