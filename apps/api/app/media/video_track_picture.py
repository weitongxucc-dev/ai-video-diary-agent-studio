"""Resolve visible video layers on the composition's 30 fps picture clock."""
from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.transitions import dissolve_frames, extend_dissolve_sources
from app.visual_effects import picture_frame

if TYPE_CHECKING:
    from app.montage import MontageClip


FULL_FRAME = dict(x=0, y=0, width=1, height=1, opacity=1)


def _validate_layout(clip):
    if clip.compositing not in ('replace', 'overlay'):
        raise ValueError('画面叠放方式无效，请重新选择。')
    layout = clip.layout
    if layout is None:
        return
    if (not isinstance(layout, dict) or layout.keys() != FULL_FRAME.keys()
            or any(type(value) not in (int, float) or not 0 <= value <= 1 for value in layout.values())
            or not layout['width'] or not layout['height']
            or layout['x'] + layout['width'] > 1 or layout['y'] + layout['height'] > 1):
        raise ValueError('画面范围或透明度无效，请将画面放在画布内并检查透明度。')


def needs_composition(clip):
    return clip.compositing != 'replace' or clip.layout not in (None, FULL_FRAME)


def reject_layered_window():
    raise ValueError('当前设备无法分段制作叠层画面。请缩短作品或移除叠层后再试。')


@dataclass(frozen=True)
class PictureSpan:
    clip: 'MontageClip | None'
    start: int
    end: int
    # A missing opaque base means a black canvas, including for a lone inset.
    overlays: tuple['MontageClip', ...] = ()

    @property
    def offset(self):
        return self.start - picture_frame(self.clip.timeline_start_seconds) if self.clip is not None else 0


def track_picture_spans(plan):
    """Return None when the ordinary consecutive-cut renderer already describes the picture."""
    tracks = getattr(plan, 'video_tracks', ())
    if not tracks:
        if any(needs_composition(clip) for clip in plan.clips):
            raise ValueError('叠层画面缺少视频轨道，请检查剪辑后再试。')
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
        _validate_layout(clip)
        track_id = clip.video_track_id
        if track_id not in order:
            raise ValueError('画面片段的轨道已失效')
        first, last = picture_frame(clip.timeline_start_seconds), picture_frame(clip.timeline_end_seconds)
        if not 0 <= first < last <= duration:
            raise ValueError('画面片段必须占用作品内的完整输出帧')
        ends.setdefault(track_id, []).append((first, last))
        layer = order[track_id]
        if not tracks[layer].visible or first != linear_end or needs_composition(clip):
            linear = False
        linear_end = last
        if tracks[layer].visible:
            changes.setdefault(first, []).append((layer, clip))
            changes.setdefault(last, []).append((layer, None))
    for ranges in ends.values():
        ranges.sort()
        if any(right[0] < left[1] for left, right in zip(ranges, ranges[1:])):
            raise ValueError('同一视频轨上的画面片段不能重叠')
    dissolves = []
    if any(clip.transition_in_seconds for clip in plan.clips):
        for index, frames in enumerate(dissolve_frames(plan.clips)):
            if frames:
                outgoing, incoming = plan.clips[index - 1:index + 1]
                if outgoing.video_track_id != incoming.video_track_id:
                    raise ValueError('叠化需要同一视频轨上的两个相邻镜头，请先移除叠化再跨轨移动')
                if tracks[order[incoming.video_track_id]].visible:
                    dissolves.append((outgoing, incoming, frames))
    if linear and linear_end == duration:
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
        base = None
        above = []
        for layer in sorted(active, reverse=True):
            clip = active[layer]
            if needs_composition(clip):
                above.append(clip)
            else:
                base = clip
            if clip.compositing == 'replace':
                break
        overlays = tuple(reversed(above))
        if spans and spans[-1].clip is base and spans[-1].overlays == overlays:
            first = spans.pop().start
        spans.append(PictureSpan(base, first, last, overlays))
    if dissolves:
        by_start = {span.start: index for index, span in enumerate(spans)}
        for outgoing, incoming, frames in dissolves:
            cut = picture_frame(incoming.timeline_start_seconds)
            index = by_start.get(cut)
            if index and (spans[index - 1].overlays or spans[index].overlays):
                raise ValueError('叠层画面与叠化转场重叠，请移开叠层或移除转场后再试。')
            if (index is None or index == 0 or spans[index - 1].clip is not outgoing
                    or spans[index].clip is not incoming or spans[index].end < cut + frames):
                raise ValueError(f'上层画面遮挡了 {cut / 30:.3f}–{(cut + frames) / 30:.3f} 秒叠化或其前一帧，请移开上层镜头或先移除叠化')
    return spans


def visible_transition_frames(spans):
    return [round(span.clip.transition_in_seconds * 30) if span.clip is not None and span.offset == 0 else 0
            for span in spans]


def extend_visible_dissolve_sources(plan, spans):
    if spans is None:
        return extend_dissolve_sources(plan.clips)
    span_transitions = visible_transition_frames(spans)
    by_clip = {span.clip.id: frames for span, frames in zip(spans, span_transitions) if frames}
    clip_transitions = [by_clip.get(clip.id, 0) for clip in plan.clips]
    extended, _ = extend_dissolve_sources(plan.clips, transitions=clip_transitions)
    return extended, span_transitions


def picture_composition_plan(plan) -> list[dict]:
    return [dict(start_frame=span.start, end_frame=span.end,
                 clip_ids=([span.clip.id] if span.clip else []) + [clip.id for clip in span.overlays])
            for span in render_picture_spans(plan)]


def video_overlay_count(spans):
    return sum(len(span.overlays) for span in spans)


def picture_input_count(spans):
    # Every interval has one base input (a source or generated black) plus each inset.
    return len(spans) + video_overlay_count(spans)


def render_picture_count(plan):
    spans = track_picture_spans(plan)
    return picture_input_count(spans) if spans is not None else len(plan.clips)


def render_overlay_count(plan):
    spans = track_picture_spans(plan)
    return len(plan.graphic_overlays) + (video_overlay_count(spans) if spans else 0)


def render_picture_spans(plan):
    """Visible picture units before the device splits them into smaller windows."""
    spans = track_picture_spans(plan)
    if spans is not None:
        return spans
    return [PictureSpan(clip, picture_frame(clip.timeline_start_seconds),
                        picture_frame(clip.timeline_end_seconds)) for clip in plan.clips]


def black_picture_input(size):
    width, height = size
    return ['-f', 'lavfi', '-i', f'color=c=black:s={width}x{height}:r=30']


def trim_picture_frames(filters, start, end):
    return f'{filters},trim=start_frame={start}:end_frame={end},setpts=PTS-STARTPTS'
