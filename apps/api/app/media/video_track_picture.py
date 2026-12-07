"""Resolve opaque video tracks on the composition's 30 fps picture clock."""
from dataclasses import dataclass
from fractions import Fraction
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.montage import MontageClip


def picture_frame(seconds):
    return round(Fraction(str(seconds)) * 30)


@dataclass(frozen=True)
class PictureSpan:
    clip: 'MontageClip | None'
    start: int
    end: int

    @property
    def offset(self):
        return self.start - picture_frame(self.clip.timeline_start_seconds) if self.clip is not None else 0


def track_picture_spans(plan):
    """Return None when the ordinary consecutive-cut renderer already describes the picture."""
    tracks = getattr(plan, 'video_tracks', ())
    if not tracks:
        return None
    duration = picture_frame(plan.duration_seconds)
    order = {track.id: index for index, track in enumerate(tracks)}
    if len(order) != len(tracks):
        raise ValueError('画面轨道身份重复')
    changes = {0: [], duration: []}
    ends = {}
    linear_end = 0
    linear = True
    for clip in plan.clips:
        track_id = clip.video_track_id
        if track_id not in order:
            raise ValueError('画面片段的轨道已失效')
        first, last = picture_frame(clip.timeline_start_seconds), picture_frame(clip.timeline_end_seconds)
        if not 0 <= first < last <= duration:
            raise ValueError('画面片段必须占用作品内的完整输出帧')
        ends.setdefault(track_id, []).append((first, last))
        layer = order[track_id]
        if not tracks[layer].visible or first != linear_end:
            linear = False
        linear_end = last
        if tracks[layer].visible:
            changes.setdefault(first, []).append((layer, clip))
            changes.setdefault(last, []).append((layer, None))
    for ranges in ends.values():
        ranges.sort()
        if any(right[0] < left[1] for left, right in zip(ranges, ranges[1:])):
            raise ValueError('同一视频轨上的画面片段不能重叠')
    if linear and linear_end == duration and (len(ends) == 1 or not any(clip.transition_in_seconds for clip in plan.clips)):
        return None
    spans = []
    active = {}
    points = sorted(changes)
    for first, last in zip(points, points[1:]):
        for layer, clip in sorted(changes[first], key=lambda change: change[1] is not None):
            if clip is None:
                active.pop(layer, None)
            else:
                active[layer] = clip
        top = active[max(active)] if active else None
        if top is not None and top.transition_in_seconds:
            raise ValueError('重叠轨道的叠化需要相邻同轨素材，请先使用硬切')
        if spans and spans[-1].clip is top:
            spans[-1] = PictureSpan(top, spans[-1].start, last)
        else:
            spans.append(PictureSpan(top, first, last))
    return spans


def render_picture_count(plan):
    spans = track_picture_spans(plan)
    return len(spans) if spans is not None else len(plan.clips)


def black_picture_input(size):
    width, height = size
    return ['-f', 'lavfi', '-i', f'color=c=black:s={width}x{height}:r=30']


def trim_picture_frames(filters, start, end):
    return f'{filters},trim=start_frame={start}:end_frame={end},setpts=PTS-STARTPTS'
