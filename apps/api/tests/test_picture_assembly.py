import hashlib
from dataclasses import replace
from types import SimpleNamespace

import pytest

from app.creation.assembly_manifest import iter_picture_windows
from app.montage import MontageClip, render_granted_picture_window


def clip(identifier, start, end):
    return MontageClip(id=identifier, cue_id=identifier, asset_id='source', segment_id='source-segment',
        source_path='workspace://source', source_start_seconds=0, source_end_seconds=end-start,
        timeline_start_seconds=start, timeline_end_seconds=end, match_score=1,
        match_reasons=['已批准'], needs_confirmation=False)


def test_windows_cover_absolute_frames_without_resetting_original_fade_recipe():
    first, second = clip('first', 0, 1.1), clip('second', 1.1, 7/3)
    first.visual_effects = {'fade_in_seconds': .2, 'fade_out_seconds': .2}
    plan = SimpleNamespace(clips=[first, second], duration_seconds=7/3, aspect_ratio='16:9')
    windows = list(iter_picture_windows(plan, source_identities={'workspace://source': {'sha256': 'a'*64}}, max_frames_per_unit=7))
    assert windows[0].timeline_start_frame == 0 and windows[-1].timeline_end_frame == 70
    assert all(left.timeline_end_frame == right.timeline_start_frame for left, right in zip(windows, windows[1:]))
    assert all(0 < window.frame_count <= 7 for window in windows)
    original = [window for window in windows if window.clip.id == 'first']
    assert len({window.filter_recipe for window in original}) == 1
    assert [window.first_frame_in_clip for window in original] == [0, 7, 14, 21, 28]
    for window in windows:
        window.validate()
    with pytest.raises(ValueError, match='封存摘要'):
        replace(windows[1], first_frame_in_clip=0).validate()
    second.transition_in_seconds = .1
    with pytest.raises(ValueError, match='非硬切'):
        list(iter_picture_windows(plan, source_identities={'workspace://source': {}}, max_frames_per_unit=7))


def test_fast_cut_keeps_sealed_scale_first_windows_and_exact_output(tmp_path, granted_media):
    import subprocess
    from dataclasses import asdict
    from app.creation.assembly_manifest import PICTURE_ASSEMBLY_VERSION, _digest
    from app.montage import _picture_window_input, render_granted_picture_fragment
    from app.visual_effects import clip_video_filters

    source = tmp_path / 'fast.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=160x90:rate=30:duration=1',
        '-an', '-c:v', 'libx264', '-threads:v', '1', '-pix_fmt', 'yuv420p', str(source)], check=True)
    cut = replace(clip('fast', 0, .5), source_end_seconds=1)
    plan = SimpleNamespace(clips=[cut], duration_seconds=.5, aspect_ratio='9:16')
    inputs = {cut.source_path: {'sha256': hashlib.sha256(source.read_bytes()).hexdigest()}}
    _, window = iter_picture_windows(plan, source_identities=inputs, max_frames_per_unit=8)
    assert window.first_frame_in_clip == 8 and window.filter_recipe.startswith('setpts=')

    def seal(recipe):
        data = asdict(window)
        del data['id']
        data['filter_recipe'] = recipe
        return replace(window, id=_digest({'version': PICTURE_ASSEMBLY_VERSION, **data}), filter_recipe=recipe)

    prior = seal(clip_video_filters(cut))
    assert prior.id != window.id and prior.filter_recipe.startswith('scale=')
    with pytest.raises(ValueError, match='滤镜契约'):
        _picture_window_input(seal(prior.filter_recipe + ',hflip'), source, threads=1)
    outputs = []
    for item in (prior, window):
        path = tmp_path / f'{item.id}.mp4'
        with granted_media([source], kind='creation_render') as context:
            _, stream = render_granted_picture_fragment(item, source, path, context)
        outputs.append((stream, hashlib.sha256(path.read_bytes()).hexdigest()))
    assert outputs[0] == outputs[1]


def test_normal_speed_picture_probe_keeps_output_and_samples_once_before_registering(tmp_path, granted_media, monkeypatch):
    import json
    import subprocess
    import app.montage as media

    source = tmp_path / 'normal.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=64x36:rate=30:duration=0.2',
        '-an', '-c:v', 'libx264', '-threads:v', '1', '-pix_fmt', 'yuv420p', str(source)], check=True)
    cut = clip('normal', 0, .2)
    plan = SimpleNamespace(clips=[cut], duration_seconds=.2, aspect_ratio='16:9')
    window, = iter_picture_windows(plan, source_identities={cut.source_path: {
        'sha256': hashlib.sha256(source.read_bytes()).hexdigest()}}, max_frames_per_unit=6)
    assert window.filter_recipe.startswith('scale=')
    real_probe = media.probe_granted_picture_fragment
    results = []
    sample_counts = []

    for previous_check in (True, False):
        output = tmp_path / f'leaf-{previous_check}.mp4'
        with granted_media([source], kind='creation_render') as context:
            scheduler = context.scheduler
            sample, register = scheduler.resources.continue_unit, scheduler.register_child

            def count_probe(path, probe_context, **kwargs):
                samples_before_child = 0
                registered = False

                def count_sample(grant):
                    nonlocal samples_before_child
                    if not registered:
                        samples_before_child += 1
                    return sample(grant)

                def note_child(grant, child):
                    nonlocal registered
                    registered = True
                    return register(grant, child)

                with monkeypatch.context() as patch:
                    patch.setattr(scheduler.resources, 'continue_unit', count_sample)
                    patch.setattr(scheduler, 'register_child', note_child)
                    if previous_check:
                        probe_context.check()  # Restore the previous wrapper's full check for the comparison.
                    stream = real_probe(path, probe_context, **kwargs)
                assert registered
                sample_counts.append(samples_before_child)
                return stream

            with monkeypatch.context() as patch:
                patch.setattr(media, 'probe_granted_picture_fragment', count_probe)
                _, stream = media.render_granted_picture_fragment(window, source, output, context)
        results.append((stream, hashlib.sha256(output.read_bytes()).hexdigest()))

    assert sample_counts == [2, 1]
    assert results[0] == results[1]
    stream = results[1][0]
    assert (stream['time_base'], stream['start_pts'], stream['duration_ts'], stream['nb_read_packets']) == (
        '1/90000', 0, 18_000, '6')

    wrong_count = {**stream, 'nb_read_packets': '5'}
    monkeypatch.setattr(media, '_run_granted_media_command', lambda *_args, **_kwargs:
        SimpleNamespace(stdout=json.dumps({'streams': [wrong_count]}).encode()))
    with granted_media([output], kind='creation_render') as context:
        with pytest.raises(ValueError, match='完整30fps包时钟'):
            real_probe(output, context, expected_size=(stream['width'], stream['height']), expected_frames=6)


def test_picture_probe_rechecks_authorization_and_honors_earlier_deadline_without_launch(tmp_path, granted_media, monkeypatch):
    import subprocess
    import threading
    import time
    import app.montage as media
    from app.granted_subprocess import GrantedCommandCancelled, GrantedCommandTimeout

    def unexpected_launch(*_args, **_kwargs):
        pytest.fail('a denied probe must not start a child')

    with granted_media(kind='creation_render') as context:
        output = tmp_path / 'never-opened.mp4'
        monkeypatch.setattr(subprocess, 'Popen', unexpected_launch)
        with monkeypatch.context() as patch:
            patch.setattr(context.scheduler.owners, 'check_current', lambda *_: 'unauthorized')
            with pytest.raises(PermissionError, match='共享授权已失效'):
                media.probe_granted_picture_fragment(output, context, expected_size=(1920, 1080), expected_frames=6)

        cancelled = threading.Event()
        cancelled.set()
        with pytest.raises(GrantedCommandCancelled):
            media.probe_granted_picture_fragment(output, replace(context, cancel_event=cancelled),
                expected_size=(1920, 1080), expected_frames=6)

        bounded = replace(context, started_monotonic=time.monotonic(), picture_timeout_seconds=5)
        assert bounded.command_deadline_monotonic < bounded.deadline_monotonic
        # Advance only the command adapter clock to the picture deadline after the wrapper precheck.
        monkeypatch.setattr(media, 'time', SimpleNamespace(monotonic=lambda: bounded.command_deadline_monotonic))
        with pytest.raises(GrantedCommandTimeout, match='渲染阶段已超出总时限'):
            media.probe_granted_picture_fragment(output, bounded, expected_size=(1920, 1080), expected_frames=6)


def test_native_windows_match_whole_cut_frames_across_fps_conversion_and_fades(tmp_path, granted_media):
    import subprocess
    source = tmp_path / '24fps.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=size=64x64:rate=24:duration=1',
        '-an', '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', str(source)], check=True)
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    cut = clip('original', 0, 1)
    cut.visual_effects = {'fade_in_seconds': .2, 'fade_out_seconds': .2, 'exposure': .04}
    plan = SimpleNamespace(clips=[cut], duration_seconds=1, aspect_ratio='16:9')
    identities = {'workspace://source': {'sha256': before, 'size_bytes': source.stat().st_size}}
    whole = next(iter_picture_windows(plan, source_identities=identities, max_frames_per_unit=30))
    windows = list(iter_picture_windows(plan, source_identities=identities, max_frames_per_unit=7))
    def render_and_hash(window):
        output = tmp_path / f'{window.id}.nut'
        with granted_media([source], kind='creation_render') as context:
            render_granted_picture_window(window, source, output, context)
            result = context.run(['ffmpeg', '-v', 'error', '-threads', '1', '-i', str(output),
                '-map', '0:v:0', '-f', 'framemd5', '-'])
            assert result.returncode == 0
            hashes = [line.rsplit(',', 1)[1].strip() for line in result.stdout.decode('ascii').splitlines()
                if line and not line.startswith('#')]
        assert len(hashes) == window.frame_count
        return hashes
    expected = render_and_hash(whole)
    actual = [value for window in windows for value in render_and_hash(window)]
    assert len(actual) == 30 and actual == expected
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before


def test_native_fmp4_tree_preserves_every_encoded_frame_and_exact_packet_clock(tmp_path, granted_media, monkeypatch):
    import json
    import subprocess
    from app.canvas import canvas_size
    from app.montage import render_granted_picture_fragment, concatenate_granted_picture_fragments
    source = tmp_path / 'source.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=size=64x64:rate=24:duration=1',
        '-an', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(source)], check=True)
    cut = clip('original', 0, 1)
    cut.visual_effects = {'fade_in_seconds': .2, 'fade_out_seconds': .2}
    plan = SimpleNamespace(clips=[cut], duration_seconds=1, aspect_ratio='16:9')
    windows = iter_picture_windows(plan, source_identities={'workspace://source': {
        'sha256': hashlib.sha256(source.read_bytes()).hexdigest()}}, max_frames_per_unit=7)
    def frame_hashes(path, context):
        result = context.run(['ffmpeg', '-v', 'error', '-threads', '1', '-i', str(path),
            '-map', '0:v:0', '-f', 'framemd5', '-'])
        assert result.returncode == 0
        return [line.rsplit(',', 1)[1].strip() for line in result.stdout.decode('ascii').splitlines()
            if line and not line.startswith('#')]
    import app.montage as media
    render_dir = tmp_path / 'render'
    render_dir.mkdir()
    alternate = tmp_path / 'alternate'
    alternate.mkdir()
    pinned = tmp_path / 'pinned'
    original = media._run_granted_media_command

    def swap_during_probe(scheduler, grant, command, **kwargs):
        if command[0] != 'ffprobe':
            return original(scheduler, grant, command, **kwargs)
        # A pathname-only probe would read the invalid replacement. Restore
        # the original directory before any subsequent identity checks.
        (alternate / path.name).write_bytes(b'unrelated')
        render_dir.rename(pinned)
        alternate.rename(render_dir)
        try:
            return original(scheduler, grant, command, **kwargs)
        finally:
            render_dir.rename(alternate)
            pinned.rename(render_dir)

    level, expected = [], []
    for window in windows:
        path = render_dir / f'{window.id}.mp4'
        with granted_media([source], kind='creation_render') as context:
            with monkeypatch.context() as patch:
                if not level:
                    patch.setattr(media, '_run_granted_media_command', swap_during_probe)
                render_granted_picture_fragment(window, source, path, context)
            expected.extend(frame_hashes(path, context))
        level.append((path, window.frame_count))
    generation = 0
    while len(level) > 1:
        following = []
        for offset in range(0, len(level), 2):
            parents = level[offset:offset+2]
            if len(parents) == 1:
                following.extend(parents)
                continue
            path = tmp_path / f'level-{generation}-{offset}.mp4'
            with granted_media([item[0] for item in parents], kind='creation_render') as context:
                concatenate_granted_picture_fragments(parents, path, context, expected_size=canvas_size('16:9'))
            following.append((path, sum(item[1] for item in parents)))
        level = following
        generation += 1
    final, count = level[0]
    with granted_media([final], kind='creation_render') as context:
        assert frame_hashes(final, context) == expected and len(expected) == count == 30
        result = context.run(['ffprobe', '-v', 'error', '-show_entries', 'packet=pts,dts,duration', '-of', 'json', str(final)])
        packets = json.loads(result.stdout)['packets']
        assert [(row['pts'], row['dts'], row['duration']) for row in packets] == [
            (frame*3000, frame*3000, 3000) for frame in range(30)]
        with pytest.raises(ValueError, match='全部真实父片段'):
            concatenate_granted_picture_fragments([(final, 30), (final, 30)], tmp_path/'spoof.mp4',
                context, expected_size=canvas_size('16:9'))
