"""Versioned picture lanes and the audio clips explicitly linked to a picture edit."""
from dataclasses import dataclass, replace
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.audio_timeline import effective_audio_timeline
from app.media.video_track_picture import picture_frame, track_picture_spans
from app.visual_effects import clip_playback_rate


@dataclass(frozen=True)
class VideoTrack:
    id: str
    name: str
    visible: bool = True
    locked: bool = False


def default_video_tracks():
    return [VideoTrack("v1", "视频 1"), VideoTrack("v2", "视频 2")]


class TrackAction(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    track_id: str = Field(min_length=1, max_length=120)


class TrackStructure(TrackAction):
    action: Literal["add", "remove"]


class PictureLayout(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    x: float = Field(ge=0, lt=1)
    y: float = Field(ge=0, lt=1)
    width: float = Field(gt=0, le=1)
    height: float = Field(gt=0, le=1)
    opacity: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def within_canvas(self):
        if self.x + self.width > 1 or self.y + self.height > 1:
            raise ValueError("请将画面放在画布内")
        return self


class TrackLayout(TrackAction):
    action: Literal["layout"]
    clip_id: str = Field(min_length=1, max_length=120)
    compositing: Literal["replace", "overlay"]
    layout: PictureLayout | None


class TrackTrim(TrackAction):
    action: Literal["trim"]
    clip_id: str = Field(min_length=1, max_length=120)
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)


class TrackVisibility(TrackAction):
    action: Literal["visibility"]
    visible: bool


class TrackLock(TrackAction):
    action: Literal["lock"]
    locked: bool


class TrackOrder(TrackAction):
    action: Literal["reorder"]
    position: int = Field(ge=0)


class TrackMove(TrackAction):
    action: Literal["move"]
    clip_id: str = Field(min_length=1, max_length=120)
    destination_track_id: str = Field(min_length=1, max_length=120)
    timeline_start_ms: int = Field(ge=0)


class TrackLink(TrackAction):
    action: Literal["link", "unlink"]
    clip_id: str = Field(min_length=1, max_length=120)
    audio_clip_id: str = Field(min_length=1, max_length=120)


VideoTrackEdit = Annotated[TrackStructure | TrackLayout | TrackTrim | TrackVisibility | TrackLock | TrackOrder | TrackMove | TrackLink, Field(discriminator="action")]


def video_interval(clip):
    return round(clip.timeline_start_seconds * 1000), round(clip.timeline_end_seconds * 1000)


def _audio_items(graph):
    return {clip.id: (track, clip) for track in graph.tracks for clip in track.clips}


class VideoTrackConflict(ValueError):
    """The requested lane edit cannot be applied to this montage."""


def edit_video_track(plan, edit):
    changed = _edit_video_track(plan, edit)
    try:
        track_picture_spans(changed)
    except ValueError as exc:
        raise VideoTrackConflict(str(exc)) from exc
    return changed


def _edit_video_track(plan, edit):
    tracks = list(plan.video_tracks)
    track = next((item for item in tracks if item.id == edit.track_id), None)
    if edit.action == "add":
        if len(tracks) >= 6:
            raise VideoTrackConflict("最多可以使用六条视频轨")
        if track is not None or edit.track_id not in {f"v{i}" for i in range(2, 7)}:
            raise VideoTrackConflict("视频轨编号不可用，请重新选择")
        tracks.append(VideoTrack(edit.track_id, f"视频 {edit.track_id[1:]}"))
        return replace(plan, video_tracks=tracks)
    if track is None:
        raise VideoTrackConflict("此视频轨不在当前时间线版本中")
    index = tracks.index(track)
    if track.locked and edit.action != "lock":
        raise VideoTrackConflict("视频轨已锁定，请先解锁")
    if edit.action == "remove":
        if track.id == "v1" or len(tracks) == 1:
            raise VideoTrackConflict("请保留主视频轨")
        if any(c.video_track_id == track.id for c in plan.clips):
            raise VideoTrackConflict("请先移走这条视频轨上的镜头")
        tracks.pop(index)
        return replace(plan, video_tracks=tracks)
    if isinstance(edit, (TrackVisibility, TrackLock)):
        new_track = replace(track, visible=edit.visible) if isinstance(edit, TrackVisibility) else replace(track, locked=edit.locked)
        if new_track == track:
            raise VideoTrackConflict("视频轨设置没有变化")
        tracks[index] = new_track
        return replace(plan, video_tracks=tracks)
    if isinstance(edit, TrackOrder):
        if edit.position >= len(tracks) or index == edit.position:
            raise VideoTrackConflict("请指定另一有效视频轨位置")
        if any(t.locked for t in tracks[min(index, edit.position):max(index, edit.position) + 1]):
            raise VideoTrackConflict("不能移动已锁定的视频轨")
        tracks.insert(edit.position, tracks.pop(index))
        return replace(plan, video_tracks=tracks)
    clip = next((item for item in plan.clips if item.id == edit.clip_id and item.video_track_id == track.id), None)
    if clip is None or clip.locked:
        raise VideoTrackConflict("镜头不在指定视频轨上，或已锁定")
    if isinstance(edit, (TrackLayout, TrackTrim)):
        if isinstance(edit, TrackLayout):
            changed = replace(clip, compositing=edit.compositing, layout=edit.layout.model_dump() if edit.layout else None)
            if changed == clip:
                raise VideoTrackConflict("镜头布局没有变化")
        else:
            changed = _trim_picture(clip, edit)
        return replace(plan, clips=[changed if item.id == clip.id else item for item in plan.clips])
    graph = effective_audio_timeline(plan)
    audio = _audio_items(graph)
    linked = clip.linked_audio_clip_ids
    start, end = video_interval(clip)
    if isinstance(edit, TrackLink):
        pair = audio.get(edit.audio_clip_id)
        if pair is None or pair[0].locked or pair[1].locked:
            raise VideoTrackConflict("关联声音不存在或已锁定")
        sound = pair[1]
        if edit.action == "link":
            if any(sound.id in item.linked_audio_clip_ids for item in plan.clips):
                raise VideoTrackConflict("此声音已有关联镜头")
            if sound.timeline_start_ms >= end or sound.timeline_start_ms + sound.duration_ms <= start:
                raise VideoTrackConflict("只能关联时间区间相交的音画片段")
            linked = [*linked, sound.id]
        else:
            if sound.id not in linked:
                raise VideoTrackConflict("此声音未关联到选中镜头")
            linked = [item for item in linked if item != sound.id]
        changed = replace(clip, linked_audio_clip_ids=linked)
    else:
        destination = next((item for item in tracks if item.id == edit.destination_track_id), None)
        if destination is None or destination.locked:
            raise VideoTrackConflict("目标视频轨缺失或已锁定")
        delta = edit.timeline_start_ms - start
        if not delta and track.id == destination.id:
            raise VideoTrackConflict("镜头位置没有变化")
        moved_end = end + delta
        duration = round(plan.duration_seconds * 1000)
        if moved_end > duration:
            raise VideoTrackConflict("镜头移动后超出作品范围")
        for item in plan.clips:
            if item.id != clip.id and item.video_track_id == destination.id:
                left, right = video_interval(item)
                if edit.timeline_start_ms < right and left < moved_end:
                    raise VideoTrackConflict("目标区间与同轨镜头重叠")
        if delta and linked:
            for identity in linked:
                if identity not in audio:
                    raise VideoTrackConflict("关联声音不在当前版本中")
                lane, sound = audio[identity]
                if lane.locked or sound.locked or not 0 <= sound.timeline_start_ms + delta <= duration - sound.duration_ms:
                    raise VideoTrackConflict("关联声音已锁定或移动后超出作品范围")
            moved_tracks = [lane.model_copy(update={"clips": [
                sound.model_copy(update={"timeline_start_ms": sound.timeline_start_ms + delta}) if sound.id in linked else sound
                for sound in lane.clips]}) for lane in graph.tracks]
            plan = replace(plan, audio_timeline=graph.model_copy(update={"tracks": moved_tracks}))
        changed = replace(clip, video_track_id=destination.id, timeline_start_seconds=edit.timeline_start_ms / 1000,
                          timeline_end_seconds=moved_end / 1000)
    return replace(plan, clips=[changed if item.id == clip.id else item for item in plan.clips])


def _trim_picture(clip, edit):
    start, end = video_interval(clip)
    if clip.linked_audio_clip_ids:
        raise VideoTrackConflict("请先解除音画关联，再单独裁剪画面")
    if not start <= edit.start_ms < edit.end_ms <= end or edit.end_ms - edit.start_ms < 40:
        raise VideoTrackConflict("请在当前镜头内裁剪，至少保留 0.04 秒")
    if (edit.start_ms, edit.end_ms) == (start, end):
        raise VideoTrackConflict("镜头范围没有变化")
    left, right = edit.start_ms / 1000, edit.end_ms / 1000
    rate = clip_playback_rate(clip)
    envelope = clip.fade_envelope_duration_frames
    if envelope is None and (clip.visual_effects.get("fade_in_seconds") or clip.visual_effects.get("fade_out_seconds")):
        envelope = picture_frame(clip.timeline_end_seconds) - picture_frame(clip.timeline_start_seconds)
    offset = picture_frame(left) - picture_frame(clip.timeline_start_seconds)
    return replace(clip, timeline_start_seconds=left, timeline_end_seconds=right,
                   source_start_seconds=clip.source_start_seconds + (edit.start_ms - start) / 1000 * rate,
                   source_end_seconds=clip.source_end_seconds - (end - edit.end_ms) / 1000 * rate,
                   fade_envelope_duration_frames=envelope,
                   fade_envelope_offset_frames=clip.fade_envelope_offset_frames + offset * clip.fade_envelope_rate)


def validate_track_change(before, after):
    """All edit families share the same locks and explicit picture/audio links at commit."""
    if not (any(t.locked for t in before.video_tracks) or any(
        c.video_track_id != "v1" or c.linked_audio_clip_ids for c in [*before.clips, *after.clips]
    )):
        return
    current = {c.id: c for c in after.clips}
    for track in before.video_tracks:
        if track.locked and [c for c in before.clips if c.video_track_id == track.id] != [
                c for c in after.clips if c.video_track_id == track.id]:
            raise VideoTrackConflict("编辑会改变已锁定视频轨上的镜头")
    duration = round(after.duration_seconds * 1000)
    for track in after.video_tracks:
        previous_end = 0
        for clip in sorted((c for c in after.clips if c.video_track_id == track.id), key=lambda c: c.timeline_start_seconds):
            left, right = video_interval(clip)
            if left < previous_end or not 0 <= left < right <= duration:
                raise VideoTrackConflict("编辑会造成同轨镜头重叠或越界")
            previous_end = right
    if not any(c.linked_audio_clip_ids for c in [*before.clips, *after.clips]):
        return
    old_audio = _audio_items(effective_audio_timeline(before))
    new_audio = _audio_items(effective_audio_timeline(after))
    owners = {}
    for clip in after.clips:
        for sound_id in clip.linked_audio_clip_ids:
            if sound_id not in new_audio or sound_id in owners:
                raise VideoTrackConflict("关联声音已失效或重复归属")
            owners[sound_id] = clip.id
    for old in before.clips:
        for sound_id in old.linked_audio_clip_ids:
            if old.id not in current:
                if sound_id in new_audio:
                    raise VideoTrackConflict("请先解除待删除镜头的音画关联")
                continue
            if owners.get(sound_id) != old.id:
                continue
            if sound_id not in old_audio:
                raise VideoTrackConflict("原版本缺少关联声音")
            delta = video_interval(current[old.id])[0] - video_interval(old)[0]
            if new_audio[sound_id][1].timeline_start_ms - old_audio[sound_id][1].timeline_start_ms != delta:
                raise VideoTrackConflict("请一起移动关联音画，或先解除关联")
