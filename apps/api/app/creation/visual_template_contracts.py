"""Editable, self-contained visual source, independent of HTTP and Chromium."""
from __future__ import annotations

import hashlib
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_serializer, model_validator


class TemplateBinding(BaseModel):
    model_config = ConfigDict(extra='forbid')
    key: str = Field(min_length=1, max_length=80)
    label: str = Field(min_length=1, max_length=120)
    kind: Literal['text', 'variable']
    target: str = Field(min_length=1, max_length=200)
    default: str = Field(max_length=4000)
    control: Literal['text', 'multiline', 'number', 'color', 'font'] = 'text'


class TemplateProvenance(BaseModel):
    model_config = ConfigDict(extra='forbid')
    repository: str = Field(min_length=1, max_length=500)
    revision: str = Field(min_length=1, max_length=120)
    path: str = Field(min_length=1, max_length=500)
    license: str = Field(min_length=1, max_length=120)
    source_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')


class VisualTemplate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    engine: Literal['openfilm-html-v1'] = 'openfilm-html-v1'
    category: Literal['title', 'chapter', 'callout', 'data', 'product', 'ending', 'social', 'reaction', 'chat', 'news', 'location', 'festival']
    width: int = Field(ge=64, le=4096)
    height: int = Field(ge=64, le=4096)
    duration_seconds: float = Field(gt=0, le=300, allow_inf_nan=False)
    source: str = Field(min_length=1, max_length=262144)
    bindings: list[TemplateBinding] = Field(default_factory=list, max_length=100)
    values: dict[str, str] = Field(default_factory=dict)
    provenance: list[TemplateProvenance] = Field(min_length=1, max_length=20)
    dependencies: list[str] = Field(default_factory=list, max_length=30,
        description='自包含源码使用空数组 []；不可填空字符串。外部依赖不会自动安装或联网加载。')

    @model_validator(mode='after')
    def valid_bindings(self):
        keys = [item.key for item in self.bindings]
        if len(set(keys)) != len(keys) or set(self.values) - set(keys):
            raise ValueError('模板参数重复或不在参数定义中')
        if any(len(value) > 4000 for value in self.values.values()):
            raise ValueError('模板参数文本超过4000字，请分行或调整设计')
        return self

    @property
    def source_digest(self):
        return hashlib.sha256(self.source.encode()).hexdigest()


_TIME_EPSILON = 1e-9


class OverlayKeyframe(BaseModel):
    model_config = ConfigDict(extra='forbid')
    seconds: float = Field(ge=0, allow_inf_nan=False)
    x: float = Field(default=.5, ge=0, le=1, allow_inf_nan=False)
    y: float = Field(default=.5, ge=0, le=1, allow_inf_nan=False)
    scale: float = Field(default=1, gt=0, le=4, allow_inf_nan=False)
    opacity: float = Field(default=1, ge=0, le=1, allow_inf_nan=False)


class TemplateTimePoint(BaseModel):
    """A displayed layer-local second and its corresponding template-source second."""

    model_config = ConfigDict(extra='forbid')
    seconds: float = Field(ge=0, allow_inf_nan=False)
    source_seconds: float = Field(ge=0, allow_inf_nan=False)


class VisualTemplateOverlay(BaseModel):
    model_config = ConfigDict(extra='forbid')
    kind: Literal['template'] = 'template'
    id: str = Field(default_factory=lambda: f'overlay_{uuid4().hex[:12]}', min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=120)
    template_id: str = Field(min_length=1, max_length=120)
    template_version: int = Field(ge=1)
    definition: VisualTemplate
    start_seconds: float = Field(ge=0, allow_inf_nan=False)
    end_seconds: float = Field(gt=0, allow_inf_nan=False)
    x: float = Field(default=.5, ge=0, le=1, allow_inf_nan=False)
    y: float = Field(default=.5, ge=0, le=1, allow_inf_nan=False)
    width: float = Field(default=.8, ge=.05, le=1, allow_inf_nan=False)
    opacity: float = Field(default=1, ge=0, le=1, allow_inf_nan=False)
    keyframes: list[OverlayKeyframe] = Field(default_factory=list, max_length=120)
    z_index: int = Field(default=0, ge=-1000, le=1000)
    animation_offset_seconds: float = Field(default=0, ge=0, allow_inf_nan=False)
    animation_time_map: list[TemplateTimePoint] = Field(default_factory=list, max_length=512)

    @model_serializer(mode='wrap')
    def serialize_clock(self, handler):
        result = handler(self)
        if not self.animation_time_map:
            result.pop('animation_time_map', None)
        return result

    @model_validator(mode='after')
    def interval(self):
        duration = self.end_seconds - self.start_seconds
        if duration < .04:
            raise ValueError('模板显示时间至少0.04秒')
        times = [item.seconds for item in self.keyframes]
        if times != sorted(set(times)) or any(t - duration > _TIME_EPSILON for t in times):
            raise ValueError('关键帧时间必须递增且属于模板显示区间')
        clock = self.animation_time_map
        if clock and (len(clock) < 2 or clock[0].seconds != 0 or clock[0].source_seconds != 0
                or any(left.seconds >= right.seconds or left.source_seconds >= right.source_seconds
                       for left, right in zip(clock, clock[1:]))):
            raise ValueError('模板动画时钟须从零开始，画面与来源时间必须同时递增')
        return self


_MOTION_FIELDS = ('x', 'y', 'scale', 'opacity')


def _motion_at(keys, seconds):
    if seconds <= keys[0]['seconds']:
        return {key: keys[0][key] for key in _MOTION_FIELDS}
    for left, right in zip(keys, keys[1:]):
        if seconds <= right['seconds']:
            fraction = (seconds - left['seconds']) / (right['seconds'] - left['seconds'])
            return {key: left[key] + fraction * (right[key] - left[key]) for key in _MOTION_FIELDS}
    return {key: keys[-1][key] for key in _MOTION_FIELDS}


def _source_seconds(clock, seconds):
    if not clock:
        return seconds
    for left, right in zip(clock, clock[1:]):
        if seconds <= right['seconds']:
            break
    # Extending a layer continues the terminal rate rather than freezing its program.
    rate = (right['source_seconds'] - left['source_seconds']) / (right['seconds'] - left['seconds'])
    return left['source_seconds'] + (seconds - left['seconds']) * rate


def retime_template_motion(value, move, seams):
    """Map layout keys and the original template program onto the same piecewise timeline."""
    start, end = value['start_seconds'], value['end_seconds']
    new_start, new_end = move(start), move(end)
    result = {**value, 'start_seconds': new_start, 'end_seconds': new_end}
    duration = end - start
    local_seams = [point - start for point in seams]
    clock = value.get('animation_time_map', [])

    def transform(seconds):
        if seconds == duration:
            return new_end - new_start
        return move(start + seconds) - new_start

    def has_time(points, seconds):
        # A retained/generated seam can differ by floating-point roundoff after a previous edit.
        return any(abs(other - seconds) <= _TIME_EPSILON for other in points)

    times = {0., duration, *(point['seconds'] for point in clock
                             if _TIME_EPSILON < point['seconds'] < duration - _TIME_EPSILON)}
    for local in local_seams:
        if 0 < local < duration and not has_time(times, local):
            times.add(local)
    result['animation_time_map'] = [
        {'seconds': transform(at), 'source_seconds': _source_seconds(clock, at)}
        for at in sorted(times)
    ]
    keys = value.get('keyframes', [])
    if keys:
        points = {key['seconds']: key for key in keys}
        for local in local_seams:
            if keys[0]['seconds'] < local < keys[-1]['seconds'] and not has_time(points, local):
                points[local] = _motion_at(keys, local)
        result['keyframes'] = [
            {**points[local], 'seconds': transform(local)} for local in sorted(points)
        ]
    return result


def slice_template_motion(value, offset, duration):
    """Keep the original source clock and linear motion when timeline ranges cut."""
    result = dict(value)
    clock = value.get('animation_time_map', [])
    source_offset = _source_seconds(clock, offset)
    result['animation_offset_seconds'] = value.get('animation_offset_seconds', 0) + source_offset
    if clock:
        times = [offset, *(point['seconds'] for point in clock if offset + _TIME_EPSILON < point['seconds'] < offset + duration - _TIME_EPSILON),
                 offset + duration]
        result['animation_time_map'] = [
            {'seconds': t - offset, 'source_seconds': _source_seconds(clock, t) - source_offset}
            for t in times
        ]
    keys = value.get('keyframes', [])
    if not keys:
        return result
    frames = [{'seconds': 0., **_motion_at(keys, offset)}]
    frames += [{**key, 'seconds': key['seconds'] - offset} for key in keys if offset < key['seconds'] < offset + duration]
    frames.append({'seconds': duration, **_motion_at(keys, offset + duration)})
    def same(left, right):
        return all(left[key] == right[key] for key in _MOTION_FIELDS)
    if same(frames[0], frames[1]):
        frames.pop(0)
    if len(frames) > 1 and same(frames[-1], frames[-2]):
        frames.pop()
    result['keyframes'] = frames
    return result
