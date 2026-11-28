"""A candidate's saved picture and audio projected onto one short preview window."""
from dataclasses import asdict, replace
from pathlib import Path

from app.audio_timeline import effective_audio_timeline
from app.creation.clip_preview import ClipPreviewConflict, ClipPreviewUnavailable
from app.creation.narration_duration import DELIVERY_FRAME_RATE
from app.linked_timeline import splice_audio
from app.montage import SUPPORTED_VIDEO_EXTENSIONS, creation_task_montage_plan_to_payload
from app.visual_effects import clip_playback_rate

def _audio_window(plan, first, last):
    if plan.audio_timeline is None and not plan.narration_audio_path:
        raise ClipPreviewConflict("该预览区间没有可播放的音轨，可生成静音预览。")
    rate = DELIVERY_FRAME_RATE
    start_ms, end_ms = round(first * 1000 / rate), round(last * 1000 / rate)
    graph = effective_audio_timeline(plan).model_copy(deep=True)
    # Locks apply to saved edits. The preview never changes the saved graph.
    graph.tracks = [track for track in graph.tracks if not track.muted]
    for track in graph.tracks:
        track.locked = False
        track.clips = [item for item in track.clips if not item.muted]
        for item in track.clips:
            item.locked = False
    window = splice_audio(graph, [(start_ms, end_ms, 0)])
    if not any(track.clips for track in window.tracks):
        raise ClipPreviewConflict("该预览区间没有可播放的音轨，可生成静音预览。")
    return window


def _seal_picture(case, task, actor, preview, facts, *, connection, subtitle_source=None):
    render_budget, audio_budget = case.candidate_picture_budgets()
    if render_budget is None or audio_budget is None:
        raise ClipPreviewUnavailable("本机有声预览预算尚未标定，未接收媒体作业")
    renderer = case.candidate_picture_renderer()
    subtitle_tracks = []
    if subtitle_source is not None:
        baseline, original = subtitle_source
        tracks = renderer.metadata.current_subtitle_tracks(actor.workspace_id, task,
            current_version=baseline, montage=original, connection=connection)
        if baseline.snapshot.get("render_input_subtitles_visible") is False:
            tracks = [replace(track, style={**track.style, "enabled": False}) for track in tracks]
        # Projected legacy tracks may have synthetic timestamps on each read.
        subtitle_tracks = [{key: value for key, value in asdict(track).items()
            if key not in {"created_at", "updated_at"}} for track in tracks]
    files, _ = renderer.qualified_picture_sources(task.workspace_id, task, preview, [preview], actor,
        connection=connection)
    resources = renderer.picture_resources(preview, {}, [preview], {"files": files}, render_budget)
    if "whole_candidate" in facts and (
        resources["duration_seconds"] > render_budget.max_duration_seconds
        or resources["width_px"] > render_budget.max_width_px
        or resources["height_px"] > render_budget.max_height_px
        or resources["width_px"] * resources["height_px"] * preview.duration_seconds > render_budget.max_pixel_seconds
        or resources["input_bytes"] > render_budget.max_input_bytes
        or resources["clip_count"] > render_budget.max_clip_count
    ):
        raise ClipPreviewConflict("整段候选超出本机已准备的预览范围，可逐个预览镜头。")
    mix = renderer.audio.mix_facts(task.workspace_id, task.id, preview.audio_timeline,
        preview.duration_seconds, actor=actor,
        normalize_voice_sources=preview.narration_linkage_created_audio_timeline, budget=audio_budget,
        connection=connection)
    facts.update(files=files, audio_sources=mix["sources"],
        picture_input={"plan": creation_task_montage_plan_to_payload(preview), "subtitle_tracks": subtitle_tracks})
    resources.update(audio_mix=mix["resources"], silent=False)
    return facts, resources


def seal_candidate_picture(case, task, actor, plan, clip, source, *, connection):
    rate = DELIVERY_FRAME_RATE
    first = round(clip.timeline_start_seconds * rate)
    shot_end = round(clip.timeline_end_seconds * rate)
    last = min(shot_end, first + 5 * rate)
    if first >= last:
        raise ValueError("镜头区间不足一个输出帧")
    window = _audio_window(plan, first, last)
    duration = (last - first) / rate
    source_end = min(clip.source_end_seconds, clip.source_start_seconds + duration * clip_playback_rate(clip))
    local_clip = replace(clip, timeline_start_seconds=0, timeline_end_seconds=duration,
        source_end_seconds=source_end, transition_in_seconds=0,
        fade_envelope_duration_frames=clip.fade_envelope_duration_frames or (shot_end - first))
    preview = replace(plan, status="ready", clips=[local_clip], cues=[], graphic_overlays=[],
        duration_seconds=duration, audio_timeline=window, narration_audio_path=None,
        output_path=None, subtitle_path=None, delivery_window=None, duration_requirement=None)
    return _seal_picture(case, task, actor, preview,
        {"clip": asdict(clip), "source_path": str(source), "window_frames": [first, last]},
        connection=connection)


def seal_whole_candidate_picture(case, task, actor, version, plan, baseline, original, *, connection):
    rate = DELIVERY_FRAME_RATE
    last = round(plan.duration_seconds * rate)
    if len(plan.clips) < 2 or not 0 < plan.duration_seconds <= 5:
        raise ClipPreviewConflict("整段预览适用于至少两个镜头、总时长不超过 5 秒的候选。")
    if plan.graphic_overlays or any(
        clip.person_render_id or clip.needs_confirmation or clip.transition_in_seconds
        for clip in plan.clips
    ):
        raise ClipPreviewConflict("整段预览暂支持已确认的素材镜头和直接切镜。含转场、人物镜头或图文图层时可逐个预览镜头。")

    end = 0
    if (len(original.clips) != len(plan.clips)
            or replace(plan, clips=original.clips, status=original.status, message=original.message,
                output_path=original.output_path, subtitle_path=original.subtitle_path) != original):
        raise ClipPreviewConflict("整段预览目前只支持已保存的镜头裁切。")
    for before, after in zip(original.clips, plan.clips, strict=True):
        if replace(after, fit_mode=before.fit_mode, crop_x=before.crop_x, crop_y=before.crop_y) != before:
            raise ClipPreviewConflict("整段预览目前只支持已保存的镜头裁切。")
        start, finish = (round(seconds * rate) for seconds in
            (after.timeline_start_seconds, after.timeline_end_seconds))
        if start != end or finish <= start:
            raise ClipPreviewConflict("镜头区间在 30 帧时钟上有空隙、重叠或不足一帧。")
        end = finish
    if end != last:
        raise ClipPreviewConflict("镜头区间未覆盖候选的完整时长。")

    refs = [clip.id for clip in plan.clips]
    source_facts = case.repository.clip_sources.facts(actor.workspace_id, task.id, clip_ids=refs,
        replacement=None, user_id=actor.user_id or actor.member_id, local_diagnostic=False,
        montage=version.snapshot["montage"], connection=connection)
    by_source = {(item["asset_id"], item["segment_id"]): item for item in source_facts}
    for clip in plan.clips:
        source = by_source[clip.asset_id, clip.segment_id]
        if (clip.source_path != source["reference"]
                or not source["start_seconds"] - 1e-6 <= clip.source_start_seconds
                < clip.source_end_seconds <= source["end_seconds"] + 1e-6):
            raise ClipPreviewConflict("镜头引用或区间已超出当前素材来源。")
    for fact in source_facts:
        asset = case.repository.get_asset(actor.workspace_id, fact["asset_id"], connection=connection)
        if Path(asset.path).suffix.lower() not in SUPPORTED_VIDEO_EXTENSIONS:
            raise ClipPreviewConflict("候选含不可读取或格式暂不支持的镜头素材。")
        fact.update(asset_updated_at=asset.updated_at.isoformat(),
            owner_user_id=asset.owner_user_id, visibility=asset.visibility)
    preview = replace(plan, status="ready", duration_seconds=last / rate,
        audio_timeline=_audio_window(plan, 0, last), narration_audio_path=None,
        output_path=None, subtitle_path=None, delivery_window=None, duration_requirement=None)
    return _seal_picture(case, task, actor, preview,
        {"whole_candidate": True, "window_frames": [0, last], "source_facts": source_facts},
        connection=connection, subtitle_source=(baseline, original))


def candidate_picture_publication(facts):
    media_input = facts["picture_input"]
    if facts.get("whole_candidate"):
        clips = media_input["plan"]["clips"]
        parameters = {"base_version_id": facts["base_version_id"], "side": "after",
            "whole_candidate": True, "clip_count": len(clips), "max_seconds": 5, "silent": False,
            "candidate_id": facts["candidate_id"], "formal_base_version_id": facts["formal_base_version_id"],
            "window_frames": facts["window_frames"]}
        references = list(dict.fromkeys([f"timeline:{facts['base_version_id']}",
            *(clip["source_path"] for clip in clips), *(item["reference"] for item in facts["audio_sources"]),
            *(track["artifact_ref"] for track in media_input["subtitle_tracks"] if track["artifact_ref"])]))
        return parameters, references, media_input
    clip, = media_input["plan"]["clips"]
    parameters = {"base_version_id": facts["base_version_id"], "side": "after", "clip_id": clip["id"],
        "max_seconds": 5, "silent": False, "candidate_id": facts["candidate_id"],
        "formal_base_version_id": facts["formal_base_version_id"], "window_frames": facts["window_frames"]}
    references = list(dict.fromkeys([f"timeline:{facts['base_version_id']}", clip["source_path"],
        *(item["reference"] for item in facts["audio_sources"])]))
    return parameters, references, media_input
