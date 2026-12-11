import array
import math
import subprocess
from types import SimpleNamespace
import wave

import pytest

from app.audio_timeline import AudioEditRequest, AudioTimeline, TimelineAudioClip, TimelineAudioTrack, apply_audio_edit, apply_montage_audio_edit, compile_audio_command, render_audio_mix



@pytest.fixture(autouse=True)
def permitted_audio_rendering(granted_media, monkeypatch):
    original = render_audio_mix
    def render(timeline, duration, resolver, output, **kwargs):
        if kwargs.get("grant") is not None:
            return original(timeline, duration, resolver, output, **kwargs)
        paths = [resolver(clip.source_ref) for track in timeline.tracks for clip in track.clips]
        with granted_media(paths) as context:
            return original(timeline, duration, resolver, output, scheduler=context.scheduler,
                grant=context.grant, deadline_monotonic=context.deadline_monotonic,
                max_output_bytes=context.max_output_bytes, threads=context.threads, **kwargs)
    monkeypatch.setitem(globals(), "render_audio_mix", render)


def registered_audio(repository, service, workspace, task_id, logical_ref, input_refs=()):
    """Synthetic stored lineage for source-isolation tests, without a media executor."""
    from app.creation.contracts import ArtifactRecord, JobRun
    source = repository.database_path.parent / (logical_ref.rsplit('/', 1)[-1])
    tone(source, 440)
    published = service.artifact_store.publish_file(logical_ref, source)
    job_id = "synthetic-lineage:" + logical_ref
    repository.job_records.create_job_run(JobRun(id=job_id, workspace_id=workspace, task_id=task_id, kind="synthetic_lineage",
        idempotency_key=job_id, input_digest=published.sha256))
    record = ArtifactRecord(id=logical_ref, workspace_id=workspace, task_id=task_id,
        kind="audio_source", logical_ref=logical_ref, sha256=published.sha256,
        size_bytes=published.size_bytes, producer_job_id=job_id, input_refs=list(input_refs))
    repository.execution_records.create_artifact_record(record)
    return record


def tone(path, frequency):
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"sine=frequency={frequency}:duration=4",
                    "-c:a", "pcm_s16le", str(path)], check=True)


def samples(path, start, end):
    with wave.open(str(path)) as audio:
        assert audio.getframerate() == 48000
        audio.setpos(round(start * 48000))
        return list(array.array("h", audio.readframes(round((end-start)*48000))))[::audio.getnchannels()]


def amplitude(values, hz):
    real = sum(value * math.cos(2*math.pi*hz*index/48000) for index, value in enumerate(values))
    imag = sum(value * math.sin(2*math.pi*hz*index/48000) for index, value in enumerate(values))
    return math.hypot(real, imag) * 2 / len(values)


def test_actual_mix_preserves_both_tracks_and_solo_does_not_change_export(tmp_path):
    voice, music = tmp_path / "voice.wav", tmp_path / "music.wav"
    tone(voice, 440)
    tone(music, 660)
    timeline = AudioTimeline(tracks=[
        TimelineAudioTrack(id="voice", name="配音", role="narration", clips=[TimelineAudioClip(
            id="v", name="人声", source_ref="artifacts/voice", source_start_ms=0, source_end_ms=4000, timeline_start_ms=0)]),
        TimelineAudioTrack(id="music", name="音乐", role="music", clips=[TimelineAudioClip(
            id="m", name="音乐", source_ref="artifacts/music", source_start_ms=0, source_end_ms=2000,
            timeline_start_ms=1000, gain_db=-6, fade_out_ms=500)]),
    ])
    def resolver(ref):
        return {"artifacts/voice": voice, "artifacts/music": music}[ref]
    snapshot = timeline.model_dump()
    full = render_audio_mix(timeline, 4, resolver, tmp_path / "full.wav")
    both = samples(full, 1.2, 1.7)
    assert 2700 < amplitude(both, 440) < 3100  # Mono to stereo uses -3 dB per channel.
    assert .49 < amplitude(both, 660) / amplitude(both, 440) < .51
    assert amplitude(samples(full, .1, .6), 660) < 10
    assert amplitude(samples(full, 3.1, 3.6), 660) < 10
    solo = render_audio_mix(timeline, 4, resolver, tmp_path / "solo.wav", solo_track_ids={"music"})
    assert amplitude(samples(solo, 1.2, 1.7), 440) < 10
    assert timeline.model_dump() == snapshot
    export = render_audio_mix(timeline, 4, resolver, tmp_path / "export.wav")
    assert samples(export, 1.2, 1.7) == both


def test_absolute_rerate_matches_the_mixed_sample_clock(tmp_path):
    source = tmp_path / "tone.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
        "sine=f=660:d=0.5[a];sine=f=440:d=1[b];sine=f=660:d=2.5[c];[a][b][c]concat=n=3:v=0:a=1",
        str(source)], check=True)
    clip = TimelineAudioClip(id="clip", name="片段", source_ref="artifacts/tone", source_start_ms=500,
        source_end_ms=1500, timeline_start_ms=250, playback_rate=1.25, fade_in_ms=40,
        gain_points=[{"offset_ms": 400, "gain_db": -3}])
    later = clip.model_copy(update={"id": "later", "timeline_start_ms": 1500})
    voice = TimelineAudioTrack(id="voice", name="旁白", role="narration")
    timeline = AudioTimeline(tracks=[TimelineAudioTrack(id="music", name="音乐", role="music",
        clips=[clip, later]), voice])
    edit = AudioEditRequest(action="update", target_id=clip.id, values={"playback_rate": 2})
    after = apply_audio_edit(timeline, edit, 3000)
    changed = after.tracks[0].clips[0]
    assert (changed.source_start_ms, changed.source_end_ms, changed.timeline_start_ms) == (500, 1500, 250)
    assert (changed.playback_rate, changed.duration_ms, changed.fade_in_ms) == (2, 500, 25)
    assert changed.gain_points[0].offset_ms == 250
    assert after.tracks[0].clips[1] == later and after.tracks[1] == voice
    full = render_audio_mix(after, 3, lambda _: source, tmp_path / "after.wav")
    listen = render_audio_mix(after, 3, lambda _: source, tmp_path / "listen.wav",
        start_seconds=.25, end_seconds=1)
    assert amplitude(samples(full, .45, .65), 440) > 1500
    assert amplitude(samples(full, .45, .65), 660) < 10
    assert max(map(abs, samples(full, .75, .80))) == 0
    assert samples(full, .25, 1) == samples(listen, 0, .75)
    assert amplitude(samples(full, 1.60, 1.90), 440) > 1500

    plan = SimpleNamespace(duration_seconds=3, clips=[SimpleNamespace(linked_audio_clip_ids=[clip.id])])
    with pytest.raises(ValueError, match="解除音画关联"):
        apply_montage_audio_edit(plan, timeline, edit)


def test_audio_mix_probe_and_export_share_granted_process_runner(tmp_path, granted_media, monkeypatch):
    import app.audio_timeline as audio
    source = tmp_path / "voice.wav"
    tone(source, 440)
    timeline = AudioTimeline(tracks=[TimelineAudioTrack(id="voice", name="配音", role="narration", clips=[TimelineAudioClip(
        id="clip", name="人声", source_ref="artifacts/voice", source_start_ms=0, source_end_ms=1000, timeline_start_ms=0)])])
    commands = []
    original = audio._run_granted_audio_command
    def run(scheduler, grant, command, **kwargs):
        commands.append((grant.request_id, command[0]))
        return original(scheduler, grant, command, **kwargs)
    monkeypatch.setattr(audio, "_run_granted_audio_command", run)
    with granted_media([source]) as context:
        output = render_audio_mix(timeline, 1, lambda _ref: source, tmp_path / "mix.wav", scheduler=context.scheduler,
            grant=context.grant, deadline_monotonic=context.deadline_monotonic,
            max_output_bytes=context.max_output_bytes, threads=context.threads)
    assert output.is_file()
    assert {request for request, _ in commands} == {context.grant.request_id}
    assert [command for _, command in commands] == ["ffprobe", "ffmpeg"]


def test_all_muted_tracks_produce_explicit_silence_with_requested_duration(tmp_path):
    output = render_audio_mix(AudioTimeline(), 2, lambda ref: pytest.fail("no input expected"), tmp_path / "silence.wav")
    assert max(map(abs, samples(output, 0, 2))) == 0
    with wave.open(str(output)) as audio:
        assert audio.getnframes() == 96000


def test_audio_ranges_and_unknown_fields_are_rejected():
    with pytest.raises(ValueError, match="淡入"):
        TimelineAudioClip(id="a", name="a", source_ref="artifacts/source", source_start_ms=0, source_end_ms=1000,
                          timeline_start_ms=0, fade_in_ms=600, fade_out_ms=600)
    with pytest.raises(ValueError):
        AudioTimeline(tracks=[], solo=True)


def test_split_keeps_original_source_and_fade_envelope(tmp_path):
    source = tmp_path / "source.wav"
    tone(source, 440)
    timeline = AudioTimeline(tracks=[TimelineAudioTrack(id="track",name="音乐",role="music",clips=[TimelineAudioClip(
        id="clip",name="音乐",source_ref="artifacts/source",source_start_ms=0,source_end_ms=4000,timeline_start_ms=0,fade_out_ms=2000)])])
    edit = AudioEditRequest(action="split",target_id="clip",values={"at_ms":3000})
    split = apply_audio_edit(timeline, edit, 4000)
    assert [(clip.source_start_ms,clip.source_end_ms) for clip in split.tracks[0].clips] == [(0,3000),(3000,4000)]
    before = render_audio_mix(timeline,4,lambda ref:source,tmp_path/"before.wav")
    after = render_audio_mix(split,4,lambda ref:source,tmp_path/"after.wav")
    for start in (2.2,2.7,3.2,3.5):
        assert amplitude(samples(after,start,start+.2),440) == pytest.approx(amplitude(samples(before,start,start+.2),440),rel=.06)
    assert timeline.tracks[0].clips[0].source_end_ms == 4000


def test_ducking_recovers_after_voice_and_rejects_source_overrun(tmp_path):
    voice,music=tmp_path/"voice.wav",tmp_path/"music.wav"
    tone(voice,440)
    tone(music,660)
    timeline=AudioTimeline(tracks=[
        TimelineAudioTrack(id="voice",name="配音",role="narration",clips=[TimelineAudioClip(id="v",name="v",source_ref="artifacts/voice",source_start_ms=0,source_end_ms=1000,timeline_start_ms=1000)]),
        TimelineAudioTrack(id="music",name="音乐",role="music",duck_under_voice=True,clips=[TimelineAudioClip(id="m",name="m",source_ref="artifacts/music",source_start_ms=0,source_end_ms=4000,timeline_start_ms=0)]),
    ])
    def resolver(ref):
        return voice if ref.endswith("voice") else music
    output=render_audio_mix(timeline,4,resolver,tmp_path/"duck.wav")
    before=amplitude(samples(output,.2,.5),660)
    during=amplitude(samples(output,1.3,1.6),660)
    recovered=amplitude(samples(output,3.4,3.7),660)
    assert during < before*.8
    assert recovered > during*1.4
    timeline.tracks[0].clips[0].source_end_ms=5000
    with pytest.raises(ValueError,match="实际文件时长"):
        render_audio_mix(timeline,7,resolver,tmp_path/"invalid.wav")


def test_natural_audio_gain_and_locked_track_share_exact_edit_rules():
    timeline=AudioTimeline(tracks=[TimelineAudioTrack(id="music",name="音乐",role="music")])
    edit=compile_audio_command("音乐小一点","music",timeline,"version",None)
    assert apply_audio_edit(timeline,edit,4000).tracks[0].gain_db == -3
    timeline.tracks[0].locked=True
    with pytest.raises(ValueError,match="已锁定"):
        apply_audio_edit(timeline,edit,4000)
    unlocked=apply_audio_edit(timeline,compile_audio_command("解锁音乐","music",timeline,"version",None),4000)
    assert unlocked.tracks[0].locked is False


def test_audio_artifact_cannot_cross_workspace_or_task_boundaries(tmp_path):
    import json
    from dataclasses import asdict
    from app.artifact_store import ArtifactStore
    from app.creation.contracts import CreationTask
    from app.production import ProductionRepository
    from app.task_audio import TaskAudio
    repo=ProductionRepository(tmp_path/"db.sqlite",tmp_path/"library")
    for workspace,task_id in (("a","task-a"),("a","task-other"),("b","task-b")):
        task=CreationTask(id=task_id,workspace_id=workspace,plan_id=f"plan-{task_id}",name="音频边界测试",scenario="test")
        with repo._connect() as conn:
            conn.execute("INSERT INTO creation_tasks (id, workspace_id, plan_id, payload, updated_at) VALUES (?,?,?,?,?)",(task.id,workspace,task.plan_id,json.dumps(asdict(task),default=str),str(task.updated_at)))
    service=TaskAudio(repo,ArtifactStore(tmp_path/"output"),tmp_path/"temp")
    artifact=registered_audio(repo, service, "a", "task-a", "artifacts/owned.wav")
    assert service.source("a","task-a",artifact.logical_ref).is_file()
    with pytest.raises(ValueError,match="不属于当前任务"):
        service.source("a","task-other",artifact.logical_ref)
    with pytest.raises(ValueError,match="不属于当前任务"):
        service.source("b","task-b",artifact.logical_ref)
    with pytest.raises(KeyError):
        service.source("b","task-a",artifact.logical_ref)
    with pytest.raises(ValueError):
        service.source("a","task-a","workspace://../outside.wav")


def test_denoise_reduces_background_noise_without_erasing_the_tone(tmp_path):
    source=tmp_path/"noisy.wav"
    subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","sine=frequency=440:duration=4",
        "-f","lavfi","-i","anoisesrc=color=white:seed=42:amplitude=0.04:duration=4",
        "-filter_complex","[0:a][1:a]amix=inputs=2:normalize=0","-c:a","pcm_s16le",str(source)],check=True)
    timeline=AudioTimeline(tracks=[TimelineAudioTrack(id="voice",name="人声",role="narration",clips=[TimelineAudioClip(
        id="v",name="声音",source_ref="artifacts/noisy",source_start_ms=0,source_end_ms=4000,timeline_start_ms=0)])])
    before=render_audio_mix(timeline,4,lambda ref:source,tmp_path/"before.wav")
    timeline.tracks[0].clips[0].denoise_db=12
    after=render_audio_mix(timeline,4,lambda ref:source,tmp_path/"after.wav")
    a,b=samples(before,2,3),samples(after,2,3)
    def residual(values):
        return math.sqrt(max(0,sum(value*value for value in values)/len(values)-amplitude(values,440)**2/2))
    assert .85 < amplitude(b,440)/amplitude(a,440) < 1.15
    assert residual(b) < residual(a)*.8



def test_denoise_below_ffmpeg_minimum_renders_at_lowest_active_strength(tmp_path):
    from app.audio_timeline import narration_audio_timeline

    source = tmp_path / "tone.wav"
    tone(source, 440)
    before = narration_audio_timeline("narration://voice", 4)
    target_id = before.tracks[0].clips[0].id
    actual, minimum = [
        apply_audio_edit(before, AudioEditRequest(
            action="update", target_id=target_id, values={"denoise_db": strength}), 4000)
        for strength in (0.005, 0.01)
    ]
    actual_path = render_audio_mix(actual, 4, lambda _ref: source, tmp_path / "subminimum.wav")
    minimum_path = render_audio_mix(minimum, 4, lambda _ref: source, tmp_path / "minimum.wav")

    assert actual.tracks[0].clips[0].denoise_db == 0.005
    with wave.open(str(actual_path)) as actual_pcm, wave.open(str(minimum_path)) as minimum_pcm:
        assert actual_pcm.getnframes() == minimum_pcm.getnframes() == 192000
        assert actual_pcm.readframes(192000) == minimum_pcm.readframes(192000)


def test_split_automation_is_exposed_in_local_time_and_edits_keep_other_half():
    from app.audio_timeline import visible_gain_points
    from app.schemas import AudioTimelineResponse
    timeline=AudioTimeline(tracks=[TimelineAudioTrack(id="music",name="音乐",role="music",clips=[TimelineAudioClip(
        id="m",name="音乐",source_ref="artifacts/music",source_start_ms=0,source_end_ms=4000,timeline_start_ms=0,
        fade_out_ms=1000,gain_points=[{"offset_ms":0,"gain_db":0},{"offset_ms":4000,"gain_db":-12}])])])
    split=apply_audio_edit(timeline,AudioEditRequest(action="split",target_id="m",values={"at_ms":2000}),4000)
    right=split.tracks[0].clips[1]
    assert [(p.offset_ms,p.gain_db) for p in visible_gain_points(right)] == [(0,-6),(2000,-12)]
    response=AudioTimelineResponse.model_validate(split.model_dump()).model_dump()
    assert AudioTimelineResponse.model_validate(response).model_dump() == response
    assert response["tracks"][0]["clips"][1]["editor_gain_points"] == [{"offset_ms":0,"gain_db":-6},{"offset_ms":2000,"gain_db":-12}]
    edited=apply_audio_edit(split,AudioEditRequest(action="update",target_id=right.id,values={"gain_points":[{"offset_ms":0,"gain_db":-3},{"offset_ms":2000,"gain_db":-9}]}),4000)
    assert edited.tracks[0].clips[0] == split.tracks[0].clips[0]
    assert edited.tracks[0].clips[1].gain_points[0].offset_ms == 2000
    assert edited.tracks[0].clips[1].fade_out_ms == 1000


def test_fade_out_preview_covers_the_changed_tail():
    from app.audio_timeline import narration_audio_timeline,audio_edit_preview_range
    before=narration_audio_timeline("narration://voice",46)
    edit=AudioEditRequest(action="update",target_id="audio-narration-main",values={"fade_out_ms":2000})
    after=apply_audio_edit(before,edit,46000)
    start,end=audio_edit_preview_range(before,after,edit,46)
    assert start <= 44 and end == 46
    assert end-start <= 10


def test_regenerated_voice_keeps_effects_but_rejects_structural_edits():
    from app.audio_timeline import narration_audio_timeline,rebind_narration_audio
    original=narration_audio_timeline("narration://old",4)
    original.tracks[0].clips[0].gain_db=-3
    updated=rebind_narration_audio(original,"narration://old","narration://new",4000,4500)
    assert updated.tracks[0].clips[0].source_end_ms == 4500
    assert updated.tracks[0].clips[0].gain_db == -3
    assert original.tracks[0].clips[0].source_ref == "narration://old"
    split=apply_audio_edit(original,AudioEditRequest(action="split",target_id="audio-narration-main",values={"at_ms":2000}),4000)
    with pytest.raises(ValueError,match="已分割或移动"):
        rebind_narration_audio(split,"narration://old","narration://new",4000,4500)


def test_loudness_processing_changes_signal_and_keeps_sample_duration(tmp_path):
    from app.audio_timeline import narration_audio_timeline
    source=tmp_path/"quiet.wav"
    tone(source,440)
    graph=narration_audio_timeline("narration://voice",4)
    before=render_audio_mix(graph,4,lambda ref:source,tmp_path/"before.wav")
    graph.tracks[0].clips[0].loudness_target_lufs=-16
    after=render_audio_mix(graph,4,lambda ref:source,tmp_path/"after.wav")
    assert amplitude(samples(after,1,2),440) > amplitude(samples(before,1,2),440)*1.3
    with wave.open(str(after)) as audio:
        assert audio.getnframes() == 192000


def test_duplicate_preserves_source_and_effects_and_rejects_overrun():
    from app.audio_timeline import narration_audio_timeline
    timeline=narration_audio_timeline("narration://voice",4)
    clip=timeline.tracks[0].clips[0]
    clip.source_end_ms=2000
    clip.fade_out_ms=500
    edit=compile_audio_command("复制这个音频","audio-narration-main",timeline,"version",None)
    result=apply_audio_edit(timeline,edit,4000)
    duplicate=result.tracks[0].clips[1]
    assert duplicate.id != clip.id
    assert duplicate.timeline_start_ms == 2000
    assert duplicate.source_ref == clip.source_ref and duplicate.source_start_ms == 0
    assert duplicate.fade_out_ms == 500
    assert len(timeline.tracks[0].clips) == 1
    with pytest.raises(ValueError,match="超出成片"):
        apply_audio_edit(timeline,edit,3000)


def test_loudness_preserves_silence_and_can_encode_aac(tmp_path):
    from app.audio_timeline import narration_audio_timeline
    source=tmp_path/"silent.wav"
    render_audio_mix(AudioTimeline(),1,lambda ref:None,source)
    timeline=narration_audio_timeline("narration://silence",1)
    timeline.tracks[0].clips[0].loudness_target_lufs=-16
    mixed=render_audio_mix(timeline,1,lambda ref:source,tmp_path/"normalized.wav")
    assert max(map(abs,samples(mixed,0,1))) == 0
    subprocess.run(["ffmpeg","-v","error","-i",str(mixed),"-c:a","aac",str(tmp_path/"audio.m4a")],check=True)


def test_compound_audio_parameters_share_one_patch_and_cover_both_fades():
    from app.audio_timeline import narration_audio_timeline,audio_edit_preview_range
    timeline=narration_audio_timeline('artifacts/voice.wav',20)
    edit=compile_audio_command('当前配音音量降低3分贝，然后淡入1秒，淡出2秒，画面不变','audio-narration-main',timeline,'version',None)
    assert edit.values=={'gain_db':-3,'fade_in_ms':1000,'fade_out_ms':2000}
    after=apply_audio_edit(timeline,edit,20000)
    assert after.tracks[0].clips[0].gain_db==-3
    assert audio_edit_preview_range(timeline,after,edit,20)==(0,20)
    assert timeline.tracks[0].clips[0].gain_db==0
    ordered=compile_audio_command('音量设为-6分贝，提高3分贝','audio-narration-main',timeline,'version',None)
    assert ordered.values=={'gain_db':-3}
    assert compile_audio_command('淡入1秒和淡出2秒','audio-narration-main',timeline,'version',None).values=={'fade_in_ms':1000,'fade_out_ms':2000}
    for command in ('音量小一点，删除字幕','静音但保留原声','解锁音乐','音量降低3分贝，然后加混响'):
        with pytest.raises(ValueError):
            compile_audio_command(command,'audio-narration-main',timeline,'version',None)

@pytest.mark.parametrize('use_state', ['reference_only', 'excluded'])
def test_extracted_audio_obeys_updated_source_material_restriction(tmp_path, use_state, monkeypatch):
    import json
    from dataclasses import asdict
    from app.artifact_store import ArtifactStore
    from app.models import utc_now
    from app.creation.contracts import CreationTask
    from app.production import MaterialAsset, ProductionRepository
    from app.task_audio import TaskAudio
    repo = ProductionRepository(tmp_path/'db.sqlite', tmp_path/'library')
    task = CreationTask(id='task', workspace_id='workspace', plan_id='plan', name='原声', scenario='test')
    with repo._connect() as conn:
        conn.execute('INSERT INTO creation_tasks (id, workspace_id, plan_id, payload, updated_at) VALUES (?,?,?,?,?)',
            (task.id, task.workspace_id, task.plan_id, json.dumps(asdict(task), default=str), str(task.updated_at)))
    source = repo.video_library_path/'source.wav'
    source.parent.mkdir(parents=True)
    tone(source, 440)
    asset = MaterialAsset(id='asset', workspace_id=task.workspace_id, file_name=source.name,
        path=str(source.resolve()), size_bytes=source.stat().st_size, modified_at=utc_now(), analysis_status='ready')
    repo._save_asset(asset)
    reference = repo.workspace_media_reference_for_asset(task.workspace_id, asset.id)
    with repo._connect() as conn:
        repo._claim_workspace_media_reference(conn, workspace_id=task.workspace_id, reference=reference)
    service = TaskAudio(repo, ArtifactStore(tmp_path/'output'), tmp_path/'temp')
    extracted = registered_audio(repo, service, task.workspace_id, task.id, 'artifacts/extracted.wav', [reference])
    processed = registered_audio(repo, service, task.workspace_id, task.id, 'artifacts/processed.wav', [extracted.logical_ref])
    assert service.source(task.workspace_id, task.id, processed.logical_ref).is_file()
    repo.update_asset_use_state(task.workspace_id, asset.id, use_state)
    for ref in (reference, extracted.logical_ref, processed.logical_ref):
        with pytest.raises(ValueError, match='使用限制'):
            service.source(task.workspace_id, task.id, ref)
    from app.montage import CreationTaskMontagePlan
    from app import main as main_module
    monkeypatch.setattr(main_module, 'production_repo', repo)
    monkeypatch.setattr(main_module, 'artifact_store', service.artifact_store)
    timeline = AudioTimeline(tracks=[TimelineAudioTrack(id='original', name='原声', role='original', clips=[TimelineAudioClip(
        id='extracted', name='镜头原声', source_ref=processed.logical_ref,
        source_start_ms=0, source_end_ms=4000, timeline_start_ms=0)])])
    plan = CreationTaskMontagePlan(id='montage', workspace_id=task.workspace_id, task_id=task.id,
        script_id=None, script_title=task.name, status='ready', cues=[], clips=[], duration_seconds=4,
        low_confidence_clip_count=0, audio_timeline=timeline)
    renderer = main_module._picture_preview_renderer()
    with pytest.raises(ValueError, match='使用限制'):
        renderer.validate_material_use(task.workspace_id, plan)
    repo.update_asset_use_state(task.workspace_id, asset.id, 'available')
    renderer.validate_material_use(task.workspace_id, plan)
    assert service.source(task.workspace_id, task.id, processed.logical_ref).is_file()
