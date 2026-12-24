"""Content-bound audio reduction units; only the final unit applies the master limiter."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json

from app.audio_timeline import AUDIO_MIX_CONTRACT_VERSION, AudioTimeline


AUDIO_ASSEMBLY_VERSION = f'linear-audio-assembly/v2:{AUDIO_MIX_CONTRACT_VERSION}'
AUDIO_ASSEMBLY_SAMPLE_CLOCK_VERSION = f'linear-audio-assembly/v3:{AUDIO_MIX_CONTRACT_VERSION}'


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def _digest(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


@dataclass(frozen=True)
class AudioAssemblyUnit:
    id: str
    graph_json: str
    input_refs: tuple[str, ...]
    dependencies: tuple[str, ...]
    master: bool
    normalize_voice_sources: bool

    def output_ref(self, task_id):
        return f'artifacts/{task_id}/assembly/audio/{self.id}.wav'

    @property
    def graph(self):
        return AudioTimeline.model_validate_json(self.graph_json)


@dataclass(frozen=True)
class AudioAssemblyManifest:
    digest: str
    duration_ms: int
    source_hashes: tuple[tuple[str, str], ...]
    units: tuple[AudioAssemblyUnit, ...]
    workspace_id: str
    task_id: str
    producer_job_id: str
    recipe_digest: str
    version: str = AUDIO_ASSEMBLY_VERSION
    output_sample_count: int | None = None

    @property
    def sample_count(self):
        return self.duration_ms * 48 if self.version == AUDIO_ASSEMBLY_VERSION else self.output_sample_count

    @property
    def output_clock_identity(self):
        if self.version == AUDIO_ASSEMBLY_VERSION:
            if self.output_sample_count is not None:
                raise ValueError('旧音频清单不能重新解释输出采样时钟')
            return {}
        if (self.version != AUDIO_ASSEMBLY_SAMPLE_CLOCK_VERSION
                or type(self.output_sample_count) is not int or self.output_sample_count <= 0):
            raise ValueError('音频组装缺少明确的正整数输出样本数')
        return {'output_sample_count': self.output_sample_count}

    @property
    def instance_scope(self):
        return {'workspace_id': self.workspace_id, 'task_id': self.task_id,
            'producer_job_id': self.producer_job_id, 'recipe_digest': self.recipe_digest}

    def validate_scope(self, workspace_id, task_id, producer_job_id):
        if (self.workspace_id, self.task_id, self.producer_job_id) != (workspace_id, task_id, producer_job_id):
            raise PermissionError('组装实例不属于当前工作区、任务与原生产作业')

    @property
    def final(self):
        return self.units[-1]

    def payload(self):
        from dataclasses import asdict
        payload = asdict(self)
        if self.version == AUDIO_ASSEMBLY_VERSION:
            payload.pop('output_sample_count')
        return payload

    def validate_unit(self, unit):
        hashes = dict(self.source_hashes)
        identity = {**self.instance_scope, **self.output_clock_identity, 'version': self.version, 'duration_ms': self.duration_ms,
            'graph': unit.graph_json, 'sources': {ref: hashes[ref] for ref in unit.input_refs if ref in hashes},
            'dependencies': unit.dependencies, 'master': unit.master,
            'normalize_voice_sources': unit.normalize_voice_sources}
        if _digest(identity) != unit.id:
            raise ValueError('音频组装单元内容与封存摘要不一致')

    @classmethod
    def from_payload(cls, data):
        if data['version'] not in {AUDIO_ASSEMBLY_VERSION, AUDIO_ASSEMBLY_SAMPLE_CLOCK_VERSION}:
            raise ValueError('音频组装清单版本不受支持')
        if data['version'] == AUDIO_ASSEMBLY_VERSION and 'output_sample_count' in data:
            raise ValueError('旧音频清单不能追加输出采样时钟')
        units = tuple(AudioAssemblyUnit(**{**item, 'input_refs': tuple(item['input_refs']),
            'dependencies': tuple(item['dependencies'])}) for item in data['units'])
        result = cls(data['digest'], data['duration_ms'], tuple(tuple(pair) for pair in data['source_hashes']), units,
            data['workspace_id'], data['task_id'], data['producer_job_id'], data['recipe_digest'],
            data['version'], data.get('output_sample_count'))
        for unit in units:
            result.validate_unit(unit)
        expected = _digest({**result.instance_scope, **result.output_clock_identity, 'version': result.version, 'duration_ms': result.duration_ms,
            'sources': result.source_hashes, 'units': [unit.id for unit in units]})
        if expected != result.digest or not units or not units[-1].master or any(unit.master for unit in units[:-1]):
            raise ValueError('音频组装清单摘要或统一master归属无效')
        return result


def audio_input_batches(inputs, max_input_count):
    """Each audible clip occupies one slot, in track and clip order."""
    for start in range(0, len(inputs), max_input_count):
        yield inputs[start:start + max_input_count]


def plan_audio_assembly(timeline: AudioTimeline, duration_ms: int, *, workspace_id: str, task_id: str, producer_job_id: str,
                        source_hashes: dict[str, str], max_input_count: int,
                        normalize_voice_sources: bool = False, output_sample_count: int | None = None) -> AudioAssemblyManifest:
    if type(duration_ms) is not int or duration_ms <= 0 or type(max_input_count) is not int or max_input_count <= 0:
        raise ValueError('音频归约需要正整数时长与有限输入槽位')
    if output_sample_count is not None and (type(output_sample_count) is not int or output_sample_count <= 0):
        raise ValueError('音频组装需要明确的正整数输出样本数')
    version = AUDIO_ASSEMBLY_VERSION if output_sample_count is None else AUDIO_ASSEMBLY_SAMPLE_CLOCK_VERSION
    output_clock = {} if output_sample_count is None else {'output_sample_count': output_sample_count}
    if not all(isinstance(value, str) and value for value in (workspace_id, task_id, producer_job_id)):
        raise ValueError('组装实例缺少原工作区、任务或生产作业')
    snapshot = AudioTimeline.model_validate(timeline.model_dump())
    active = [(track, clip) for track in snapshot.tracks if not track.muted
        for clip in track.clips if not clip.muted]
    has_sidechain = (any(track.role in {'narration', 'original'} for track, _ in active)
        and any(track.duck_under_voice for track, _ in active))
    # Sidechain compression needs the complete voice bus in one bounded mix.
    # Without an active voice bus, ducked music remains a linear input.
    if has_sidechain and len(active) > max_input_count:
        raise ValueError('侧链闪避需要完整人声状态；有效输入超过单个混音单元预算，不能拆分归约')
    if any(clip.timeline_start_ms + clip.duration_ms > duration_ms for _, clip in active):
        raise ValueError('归约音轨超出已批准时间线')
    references = {clip.source_ref for _, clip in active}
    if references != source_hashes.keys() or any(not isinstance(value, str) or len(value) != 64
            or any(char not in '0123456789abcdef' for char in value) for value in source_hashes.values()):
        raise ValueError('归约清单需要每个有效原始来源的真实SHA256')
    recipe_digest = _digest({**output_clock, 'graph': snapshot.model_dump(), 'sources': sorted(source_hashes.items()),
        'duration_ms': duration_ms, 'normalize_voice_sources': normalize_voice_sources,
        'max_input_count': max_input_count, 'version': version})
    instance_scope = {'workspace_id': workspace_id, 'task_id': task_id, 'producer_job_id': producer_job_id,
        'recipe_digest': recipe_digest}
    units = []

    def add(graph, dependencies=(), *, master=False, normalize=False):
        refs = tuple(dict.fromkeys(clip.source_ref for track in graph.tracks for clip in track.clips))
        graph_json = _json(graph.model_dump())
        identity = {**instance_scope, **output_clock, 'version': version, 'duration_ms': duration_ms,
            'graph': graph_json, 'sources': {ref: source_hashes[ref] for ref in refs if ref in source_hashes},
            'dependencies': dependencies, 'master': master, 'normalize_voice_sources': normalize}
        unit = AudioAssemblyUnit(_digest(identity), graph_json, refs, tuple(dependencies), master, normalize)
        units.append(unit)
        return unit

    def graph_for(items):
        selected = {}
        for track, clip in items:
            selected.setdefault(track.id, (track, []))[1].append(clip)
        return AudioTimeline(tracks=[track.model_copy(update={'clips': clips}) for track, clips in selected.values()])

    leaves = [add(graph_for(batch), master=has_sidechain, normalize=normalize_voice_sources)
              for batch in audio_input_batches(active, max_input_count)]
    if not active:
        leaves.append(add(graph_for([]), normalize=normalize_voice_sources))
    if len(leaves) > 1 and max_input_count < 2:
        raise ValueError('多个混音片段的归约至少需要两个输入槽位')

    def intermediate_graph(inputs):
        from app.audio_timeline import TimelineAudioClip, TimelineAudioTrack
        return AudioTimeline(tracks=[TimelineAudioTrack(id='assembly', name='线性浮点中间轨', role='original',
            clips=[TimelineAudioClip(id=unit.id, name='浮点归约片段', source_ref=unit.output_ref(task_id),
                source_start_ms=0, source_end_ms=duration_ms, timeline_start_ms=0) for unit in inputs])])

    level = leaves
    while len(level) > 1:
        level = [add(intermediate_graph(level[start:start + max_input_count]),
            [unit.id for unit in level[start:start + max_input_count]])
            for start in range(0, len(level), max_input_count)]
    # A complete sidechain uses the original mixer and master in a single pass.
    if not has_sidechain:
        add(intermediate_graph(level), [level[0].id], master=True)
    frozen_hashes = tuple(sorted(source_hashes.items()))
    digest = _digest({**instance_scope, **output_clock, 'version': version, 'duration_ms': duration_ms,
        'sources': frozen_hashes, 'units': [unit.id for unit in units]})
    return AudioAssemblyManifest(digest, duration_ms, frozen_hashes, tuple(units), workspace_id, task_id, producer_job_id,
        recipe_digest, version, output_sample_count)


PICTURE_ASSEMBLY_VERSION = 'hardcut-picture-windows/v1'
PICTURE_SEEK_RECIPE = 'seek-v1:'
LAYERED_PICTURE_VERSION = 'layered-picture-windows/v1'


def layered_recipe(clips, first, last, aspect_ratio):
    from app.canvas import canvas_size
    from app.media.video_track_picture import PictureSpan
    from app.montage import picture_span_recipe

    span = PictureSpan(clips[0], first, last, tuple(clips[1:]))
    inputs, graph = picture_span_recipe(base=span.clip, span=span, size=canvas_size(aspect_ratio),
                                       first_input=0, output='[composed]', direct=True)
    return {'inputs': inputs, 'graph': graph}


@dataclass(frozen=True)
class PictureAssemblyWindow:
    id: str
    clip_json: str
    source_identity_json: str
    aspect_ratio: str
    first_frame_in_clip: int
    last_frame_in_clip: int
    timeline_start_frame: int
    timeline_end_frame: int
    filter_recipe: str

    @property
    def frame_count(self):
        return self.last_frame_in_clip - self.first_frame_in_clip

    @property
    def layered(self):
        return self.filter_recipe.startswith(LAYERED_PICTURE_VERSION + ':')

    @property
    def clips(self):
        from app.montage import MontageClip
        data = json.loads(self.clip_json)
        return tuple(MontageClip(**item) if item is not None else None
                     for item in (data if self.layered else [data]))

    @property
    def clip(self):
        clip, = self.clips
        return clip

    @property
    def composition(self):
        return json.loads(self.filter_recipe.removeprefix(LAYERED_PICTURE_VERSION + ':'))

    def validate(self):
        from dataclasses import asdict
        identity = asdict(self)
        identity.pop('id')
        version = LAYERED_PICTURE_VERSION if self.layered else PICTURE_ASSEMBLY_VERSION
        if (_digest({'version': version, **identity}) != self.id
                or type(self.first_frame_in_clip) is not int or type(self.last_frame_in_clip) is not int
                or self.first_frame_in_clip < 0 or self.frame_count <= 0
                or self.timeline_end_frame - self.timeline_start_frame != self.frame_count):
            raise ValueError('画面窗口时钟或封存摘要无效')

    @property
    def seek_to_window(self):
        return self.filter_recipe.startswith(PICTURE_SEEK_RECIPE)

    @property
    def source_filter_recipe(self):
        return self.filter_recipe.removeprefix(PICTURE_SEEK_RECIPE)

    def input_clip(self):
        clip = self.clip
        if clip is None or not self.seek_to_window:
            return clip
        from app.media.video_track_picture import PictureSpan
        from app.montage import _seek_visible_clip

        return _seek_visible_clip(clip, PictureSpan(clip, self.timeline_start_frame, self.timeline_end_frame), 0)


def iter_picture_windows(plan, *, source_identities: dict[str, object], max_frames_per_unit: int,
                         seek_to_window: bool = False):
    """Partition the existing output frame clock; never restart a cut's fade clock."""
    from dataclasses import asdict
    from app.canvas import canvas_size
    from app.montage import omit_default_composition
    from app.media.video_track_picture import black_picture_input, picture_frame, render_picture_spans
    from app.visual_effects import clip_playback_rate, clip_video_filters
    if type(max_frames_per_unit) is not int or max_frames_per_unit <= 0:
        raise ValueError('画面窗口需要实际有限的输出帧上界')
    if not plan.clips:
        raise ValueError('画面组装缺少已确认镜头')
    spans = render_picture_spans(plan)
    expected = 0
    width, height = canvas_size(plan.aspect_ratio)
    for span in spans:
        clip = span.clip
        if span.start != expected or span.end <= span.start or (clip is not None and clip.needs_confirmation):
            raise ValueError('硬切画面必须已确认且帧区间连续、无洞无重叠')
        expected = span.end
        if span.overlays:
            clips = (clip, *span.overlays)
            media = [item for item in clips if item is not None]
            if any(item.needs_confirmation or item.transition_in_seconds or item.source_start_seconds < 0
                   or item.source_path not in source_identities for item in media):
                raise ValueError('叠层镜头缺少已确认的素材或含有叠化，请检查后再试。')
            limit = max(1, int(max_frames_per_unit / max(1, *(clip_playback_rate(item) for item in media))))
            encoded = _json([asdict(item) if item else None for item in clips])
            identities = _json([source_identities[item.source_path] if item else
                                {'generated_input': black_picture_input((width, height))} for item in clips])
            for first in range(span.start, span.end, limit):
                last = min(span.end, first + limit)
                recipe = layered_recipe(clips, first, last, plan.aspect_ratio)
                data = dict(clip_json=encoded, source_identity_json=identities, aspect_ratio=plan.aspect_ratio,
                            first_frame_in_clip=0, last_frame_in_clip=last-first,
                            timeline_start_frame=first, timeline_end_frame=last,
                            filter_recipe=LAYERED_PICTURE_VERSION + ':' + _json(recipe))
                yield PictureAssemblyWindow(_digest({'version': LAYERED_PICTURE_VERSION, **data}), **data)
            continue
        if clip is None:
            recipe, identity = 'null', {'generated_input': black_picture_input((width, height))}
        else:
            if clip.transition_in_seconds:
                raise ValueError('非硬切转场需要相邻片段状态，不能静默改为独立窗口')
            if clip.source_path not in source_identities:
                raise ValueError('画面窗口缺少原来源身份事实')
            if not 0 <= clip.source_start_seconds < clip.source_end_seconds:
                raise ValueError('画面窗口原来源区间无效')
            recipe = clip_video_filters(clip, width=width, height=height, select_before_framing=True)
            identity = source_identities[clip.source_path]
        clip_json = _json(omit_default_composition(asdict(clip)) if clip is not None else None)
        limit = max_frames_per_unit
        if seek_to_window and clip is not None:
            limit = max(1, int(limit / max(1, clip_playback_rate(clip))))
        for first in range(span.start, span.end, limit):
            last = min(span.end, first + limit)
            offset = first - span.start + span.offset if clip is not None else 0
            data = {'clip_json': clip_json, 'source_identity_json': _json(identity),
                'aspect_ratio': plan.aspect_ratio, 'first_frame_in_clip': offset, 'last_frame_in_clip': offset + last - first,
                'timeline_start_frame': first, 'timeline_end_frame': last,
                'filter_recipe': PICTURE_SEEK_RECIPE + recipe if seek_to_window else recipe}
            yield PictureAssemblyWindow(_digest({'version': PICTURE_ASSEMBLY_VERSION, **data}), **data)
    if expected != picture_frame(plan.duration_seconds):
        raise ValueError('画面窗口未覆盖完整目标帧时钟')
